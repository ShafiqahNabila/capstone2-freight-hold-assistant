"""Ticket life cycle, shared by the web app and the background workers.

New -> (agent) -> Pending review | Manual reply needed -> Approved -> Sent | Rejected -> Closed

Guarantees
* Intake is idempotent: telegram update_id is a PRIMARY KEY, inserted in the same
  transaction as the ticket, so a message is never lost or turned into two tickets.
* Nothing reaches the outbox without approve() by a human with review rights.
* outbox.ticket_id is UNIQUE: a ticket can be sent at most once.
* Reminder state (reminder_sent_at) lives in the database, so it survives restarts
  and is sent once per ticket.
"""
import difflib
import json
import re
import smtplib
import time
from email.message import EmailMessage

import requests
from cryptography.fernet import Fernet

from .. import config, db
from ..privacy.gateway import Gateway, residual_pii
from ..privacy.vault import Vault

_gw = None


def gateway():
    global _gw
    if _gw is None:
        from ..ingest.legacy import se16
        con = db.connect()
        loc = {r["party_id"] for r in con.execute("SELECT party_id FROM parties WHERE ptype='LOCAL'")}
        names = {p["PARTYID"]: p["NAME"] for p in se16(config.EXPORTS_DIR / "SE16_PTYMST.txt") if p["PARTYID"] in loc}
        _gw = Gateway(Vault(), customers=names)
    return _gw


def _fernet():
    return Fernet(config.VAULT_KEY.encode())


def ensure_schema(con):
    cols = {r[1] for r in con.execute("PRAGMA table_info(tickets)")}
    if "message_enc" not in cols:
        con.execute("ALTER TABLE tickets ADD COLUMN message_enc BLOB")


# ---------------- intake ----------------
def intake_update(con, update: dict):
    """Store one Telegram update as a ticket exactly once. Returns ticket id or None."""
    msg = update.get("message") or update.get("edited_message") or {}
    text = msg.get("text") or ""
    chat_id = str((msg.get("chat") or {}).get("id", ""))
    uid = int(update["update_id"])
    with db.tx(con):
        if con.execute("SELECT 1 FROM telegram_updates WHERE update_id=?", (uid,)).fetchone():
            return None
        masked = gateway().mask(text).text
        link = con.execute("SELECT party_id FROM telegram_links WHERE chat_id=? AND verified=1", (chat_id,)).fetchone()
        now = db.now_iso()
        cur = con.execute("INSERT INTO tickets(chat_id,party_id,message_masked,message_enc,status,created_at,updated_at) "
                          "VALUES(?,?,?,?,?,?,?)", (chat_id, link["party_id"] if link else None, masked,
                                                    _fernet().encrypt(text.encode()), "New", now, now))
        tid = cur.lastrowid
        con.execute("INSERT INTO telegram_updates VALUES(?,?,?,?)", (uid, chat_id, now, tid))
        db.audit(con, "telegram", "ticket.created", f"ticket:{tid}", {"update_id": uid})
    return tid


def raw_message(row):
    try:
        return _fernet().decrypt(row["message_enc"]).decode()
    except Exception:
        return row["message_masked"]


# ---------------- processing (agent) ----------------
def claim_next(con, worker: str):
    """Lease one New ticket (or one whose lease expired) to this worker."""
    with db.tx(con):
        row = con.execute("SELECT id FROM tickets WHERE status='New' AND (lease_until IS NULL OR lease_until < ?) "
                          "ORDER BY id LIMIT 1", (db.now_iso(),)).fetchone()
        if not row:
            return None
        lease = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(time.time() + 120))
        con.execute("UPDATE tickets SET lease_until=?, attempts=attempts+1 WHERE id=?", (lease, row["id"]))
    return con.execute("SELECT * FROM tickets WHERE id=?", (row["id"],)).fetchone()


def _assign(con, job_no):
    """Round-robin over active operations executives (least pending first)."""
    r = con.execute("SELECT u.username FROM users u LEFT JOIN tickets t ON t.assigned_to=u.username AND "
                    "t.status='Pending review' WHERE u.role='ops' AND u.active=1 GROUP BY u.username "
                    "ORDER BY COUNT(t.id), u.username LIMIT 1").fetchone()
    return r["username"] if r else None


def process_ticket(con, t):
    from . import agent
    msg = raw_message(t)
    rate_hit = con.execute("SELECT COUNT(*) FROM tickets WHERE chat_id=? AND created_at > ? AND id < ?",
                           (t["chat_id"], time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(time.time() - 60)), t["id"])).fetchone()[0]
    try:
        if rate_hit >= config.CUSTOMER_MSG_PER_MIN:
            res = dict(status="Manual reply needed", manual_reason="Rate limit: many messages from this chat in one minute.",
                       draft=None, sources=[], analysis=None, intent=None, job_no=None, prompt_version=None, trace_id=None, refs=None)
        else:
            # the agent sees the raw text only to find references; everything it stores or sends on is masked
            res = agent.process(t["id"], msg, t["chat_id"], con)
    except Exception as e:  # never lose the ticket: hand it to a person
        res = dict(status="Manual reply needed", manual_reason=f"Automatic processing failed ({type(e).__name__}).",
                   draft=None, sources=[], analysis=None, intent=None, job_no=None, prompt_version=None, trace_id=None, refs=None)
    a = res.get("analysis")
    slim = None
    if a:
        slim = dict(primary_cause=a["primary_cause"], other_causes=a["other_causes"], notes=a["notes"],
                    timeline=a["timeline"], dd=a["dd"], job=a["job"], evidence=a["evidence"], documents=a["documents"])
    now = db.now_iso()
    with db.tx(con):
        con.execute("UPDATE tickets SET status=?, manual_reason=?, draft=?, draft_sources=?, analysis=?, intent=?, job_no=?, "
                    "refs=?, prompt_version=?, trace_id=?, assigned_to=coalesce(assigned_to,?), pending_since=?, "
                    "updated_at=?, lease_until=NULL WHERE id=? AND status='New'",
                    (res["status"], res["manual_reason"], res["draft"], json.dumps(res["sources"], default=str),
                     json.dumps(slim, default=str) if slim else None, json.dumps(res["intent"]), res["job_no"],
                     json.dumps(res.get("refs")), res["prompt_version"], res["trace_id"], _assign(con, res["job_no"]),
                     now, now, t["id"]))
        db.audit(con, "agent", "ticket.processed", f"ticket:{t['id']}",
                 {"status": res["status"], "reason": res["manual_reason"], "prompt_version": res["prompt_version"],
                  "trace": res["trace_id"]})


# ---------------- human decisions ----------------
TOKEN_RX = re.compile(r"\[([A-Z]+)_([A-Za-z0-9]+)\]")


class ApprovalError(Exception):
    pass


def finalise_text(con, t, text):
    """Before sending: the only placeholder allowed is the sender's own customer token,
    which is turned back into the company name. Anything else blocks the send."""
    def rep(m):
        if m.group(1) == "CUSTOMER" and m.group(2) == t["party_id"]:
            from ..ingest.legacy import se16
            for p in se16(config.EXPORTS_DIR / "SE16_PTYMST.txt"):
                if p["PARTYID"] == t["party_id"]:
                    return p["NAME"]
        raise ApprovalError(f"reply still contains a privacy placeholder {m.group(0)}; edit it out")
    text = TOKEN_RX.sub(rep, text)
    if residual_pii(text):
        raise ApprovalError("reply contains a phone number, e-mail or identity number; remove it")
    return text


def approve(con, ticket_id, user, final_text):
    t = con.execute("SELECT * FROM tickets WHERE id=?", (ticket_id,)).fetchone()
    if not t:
        raise ApprovalError("no such ticket")
    if t["status"] not in ("Pending review", "Manual reply needed"):
        raise ApprovalError(f"ticket is {t['status']}")
    if not final_text or not final_text.strip():
        raise ApprovalError("empty reply")
    # identity is re-checked at send time: shipment details only to the linked owner
    link = con.execute("SELECT party_id FROM telegram_links WHERE chat_id=? AND verified=1", (t["chat_id"],)).fetchone()
    if t["job_no"]:
        owner = con.execute("SELECT party_id FROM jobs WHERE job_no=?", (t["job_no"],)).fetchone()
        if not link or not owner or owner["party_id"] != link["party_id"]:
            raise ApprovalError("chat is not linked to the customer that owns this shipment")
    elif not link and re.search(r"\b(?:IM|EX)26\d{4}\b|\b[A-Z]{4}\d{7,8}\b", final_text):
        raise ApprovalError("unlinked sender: reply must not contain shipment references")
    text = finalise_text(con, t, final_text)
    diff = "\n".join(difflib.unified_diff((t["draft"] or "").splitlines(), final_text.splitlines(), "draft", "final", lineterm=""))
    now = db.now_iso()
    with db.tx(con):
        n = con.execute("UPDATE tickets SET status='Approved', final_text=?, approved_by=?, approved_at=?, edit_diff=?, "
                        "updated_at=? WHERE id=? AND status IN ('Pending review','Manual reply needed')",
                        (gateway().mask(final_text).text, user, now, diff, now, ticket_id)).rowcount
        if n != 1:
            raise ApprovalError("ticket changed meanwhile")
        con.execute("INSERT INTO outbox(ticket_id,chat_id,text,status,created_at) VALUES(?,?,?,?,?)",
                    (ticket_id, t["chat_id"], _fernet().encrypt(text.encode()).decode(), "queued", now))
        db.audit(con, user, "ticket.approved", f"ticket:{ticket_id}", {"edited": bool(diff), "diff_lines": diff.count("\n")})


def reject(con, ticket_id, user, reason):
    with db.tx(con):
        n = con.execute("UPDATE tickets SET status='Rejected', manual_reason=coalesce(manual_reason,'')||' | rejected: '||?, "
                        "updated_at=? WHERE id=? AND status IN ('Pending review','Manual reply needed')",
                        (reason[:300], db.now_iso(), ticket_id)).rowcount
        if n != 1:
            raise ApprovalError("ticket cannot be rejected in its current state")
        db.audit(con, user, "ticket.rejected", f"ticket:{ticket_id}", {"reason": reason[:300]})


def reassign(con, ticket_id, user, to_user):
    with db.tx(con):
        if not con.execute("SELECT 1 FROM users WHERE username=? AND role='ops' AND active=1", (to_user,)).fetchone():
            raise ApprovalError("can only assign to an active operations executive")
        con.execute("UPDATE tickets SET assigned_to=?, updated_at=? WHERE id=?", (to_user, db.now_iso(), ticket_id))
        db.audit(con, user, "ticket.reassigned", f"ticket:{ticket_id}", {"to": to_user})


def close(con, ticket_id, user):
    with db.tx(con):
        con.execute("UPDATE tickets SET status='Closed', updated_at=? WHERE id=? AND status IN ('Sent','Rejected')",
                    (db.now_iso(), ticket_id))
        db.audit(con, user, "ticket.closed", f"ticket:{ticket_id}")


# ---------------- Telegram ----------------
def tg(method, **params):
    url = f"{config.TELEGRAM_API_BASE.rstrip('/')}/bot{config.TELEGRAM_BOT_TOKEN}/{method}"
    r = requests.post(url, json=params, timeout=config.TELEGRAM_POLL_TIMEOUT_S + 10)
    r.raise_for_status()
    data = r.json()
    if not data.get("ok"):
        raise RuntimeError(f"telegram {method} failed: {data.get('description')}")
    return data["result"]


def _offset_key():
    """One read position per API base: the simulator and real Telegram number their
    updates very differently, so switching between them must not reuse the other's offset."""
    return "tg_offset:" + config.TELEGRAM_API_BASE.rstrip("/")


def poll_once(con):
    off = con.execute("SELECT v FROM kv WHERE k=?", (_offset_key(),)).fetchone()
    offset = int(off[0]) if off else 0
    ups = tg("getUpdates", offset=offset, timeout=config.TELEGRAM_POLL_TIMEOUT_S)
    n = 0
    for u in ups:
        if intake_update(con, u):
            n += 1
        con.execute("INSERT OR REPLACE INTO kv VALUES(?,?)", (_offset_key(), str(int(u["update_id"]) + 1)))
    return n


def send_outbox_once(con):
    """At-most-once delivery: a row is marked 'sending' before the call. If the process
    dies mid-send, the row stays 'sending' and is shown to a supervisor instead of being resent."""
    sent = 0
    for row in con.execute("SELECT * FROM outbox WHERE status='queued' ORDER BY id LIMIT 20").fetchall():
        with db.tx(con):
            if con.execute("UPDATE outbox SET status='sending', attempts=attempts+1 WHERE id=? AND status='queued'",
                           (row["id"],)).rowcount != 1:
                continue
        try:
            text = _fernet().decrypt(row["text"].encode()).decode()
            tg("sendMessage", chat_id=row["chat_id"], text=text)
            with db.tx(con):
                con.execute("UPDATE outbox SET status='sent', sent_at=? WHERE id=?", (db.now_iso(), row["id"]))
                con.execute("UPDATE tickets SET status='Sent', sent_at=?, updated_at=? WHERE id=?",
                            (db.now_iso(), db.now_iso(), row["ticket_id"]))
                db.audit(con, "sender", "ticket.sent", f"ticket:{row['ticket_id']}")
            sent += 1
        except Exception as e:
            with db.tx(con):  # the call failed before Telegram accepted it: safe to retry later
                con.execute("UPDATE outbox SET status=?, error=? WHERE id=?",
                            ("queued" if row["attempts"] < 5 else "failed", str(e)[:200], row["id"]))
    return sent


# ---------------- reminders ----------------
def due_reminders(con):
    cutoff = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(time.time() - config.REVIEW_REMINDER_MINUTES * 60))
    return con.execute("SELECT * FROM tickets WHERE status='Pending review' AND reminder_sent_at IS NULL "
                       "AND pending_since <= ?", (cutoff,)).fetchall()


def send_reminders_once(con):
    n = 0
    for t in due_reminders(con):
        with db.tx(con):  # claim first, so two workers never both send
            if con.execute("UPDATE tickets SET reminder_sent_at=? WHERE id=? AND reminder_sent_at IS NULL",
                           (db.now_iso(), t["id"])).rowcount != 1:
                continue
        to = [r["email"] for r in con.execute("SELECT email FROM users WHERE active=1 AND email IS NOT NULL AND "
                                              "(username=? OR role='supervisor')", (t["assigned_to"],))]
        msg = EmailMessage()
        msg["From"], msg["To"] = config.SMTP_FROM, ", ".join(to)
        msg["Subject"] = f"[Hold assistant] Ticket #{t['id']} has waited over {int(config.REVIEW_REMINDER_MINUTES)} min for review"
        # no customer data in the e-mail: only the ticket number and a link (login required)
        msg.set_content(f"Ticket #{t['id']} is waiting for review since {t['pending_since']}.\n"
                        f"Assigned to: {t['assigned_to'] or 'unassigned'}\n"
                        f"Open it here (sign-in required): {config.APP_BASE_URL}/tickets/{t['id']}\n")
        try:
            with smtplib.SMTP(config.SMTP_HOST, config.SMTP_PORT, timeout=10) as s:
                s.send_message(msg)
            db.audit(con, "reminder", "reminder.sent", f"ticket:{t['id']}", {"to": to})
            n += 1
        except Exception as e:
            con.execute("UPDATE tickets SET reminder_sent_at=NULL WHERE id=?", (t["id"],))  # retry next round
            db.audit(con, "reminder", "reminder.failed", f"ticket:{t['id']}", {"error": str(e)[:100]})
    return n
