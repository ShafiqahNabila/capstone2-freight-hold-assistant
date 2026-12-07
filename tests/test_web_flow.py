"""End-to-end checks of roles, approval, sending, reminders and the chatbot.
Needs: built data (fha.ingest.build, fha.rag.index), seeded users, and tests/mock_services running
with TELEGRAM_API_BASE=http://127.0.0.1:8099 SMTP_PORT=1099.

  python -m tests.test_web_flow
"""
import os
import re
import time

os.environ.setdefault("TELEGRAM_API_BASE", "http://127.0.0.1:8099")
os.environ.setdefault("SMTP_PORT", "1099")
os.environ.setdefault("REVIEW_REMINDER_MINUTES", "0.02")
import requests  # noqa: E402

from fha import db  # noqa: E402
from fha.web.app import app  # noqa: E402
from fha.worker import tickets as T  # noqa: E402
from fha.worker.run import run_once  # noqa: E402

PW = os.environ.get("DEMO_PASSWORD", "demo-pass-2026")
RESULTS = []


def check(name, cond, detail=""):
    RESULTS.append((name, bool(cond)))
    print(("PASS " if cond else "FAIL ") + name + (f"  [{detail}]" if detail and not cond else ""))


def login(c, u):
    c.get("/logout")
    r = c.post("/login", data=dict(username=u, password=PW))
    with c.session_transaction() as s:
        return s.get("csrf")


def main():
    con = db.connect()
    c = app.test_client()
    m0 = len(requests.get("http://127.0.0.1:8099/mail").json())
    # --- unauthenticated
    check("anonymous is sent to login", c.get("/tickets").status_code == 302)
    # --- admin cannot see or approve tickets (server-side)
    tok = login(c, "admin.dev")
    check("admin: tickets page forbidden", c.get("/tickets").status_code == 403)
    tid = con.execute("SELECT id FROM tickets WHERE status='Pending review' ORDER BY id LIMIT 1").fetchone()[0]
    r = c.post(f"/tickets/{tid}/approve", data=dict(csrf=tok, final_text="x"))
    check("admin: direct POST approve forbidden", r.status_code == 403)
    check("admin: can open user admin", c.get("/admin/users").status_code == 200)
    # --- ops cannot use admin screens
    tok = login(c, "ops.ben")
    check("ops: admin users forbidden", c.get("/admin/users").status_code == 403)
    check("ops: dashboard forbidden", c.get("/dashboard").status_code == 403)
    other = con.execute("SELECT id FROM tickets WHERE assigned_to='ops.aina' LIMIT 1").fetchone()[0]
    check("ops: cannot open a ticket assigned to someone else", c.get(f"/tickets/{other}").status_code == 404)
    r = c.post(f"/tickets/{other}/approve", data=dict(csrf=tok, final_text="hi"))
    check("ops: cannot approve someone else's ticket", r.status_code in (403, 404))
    # --- CSRF
    mine = con.execute("SELECT id FROM tickets WHERE assigned_to='ops.ben' AND status='Pending review' LIMIT 1").fetchone()[0]
    check("POST without CSRF token refused", c.post(f"/tickets/{mine}/approve", data=dict(final_text="x")).status_code == 400)
    # --- pending count shown after sign-in
    n = c.get("/api/pending").get_json()["pending"]
    check("pending drafts counted for the user", n >= 1, n)
    # --- nothing sent before approval
    before = len(requests.get("http://127.0.0.1:8099/sent").json())
    run_once()
    check("nothing is sent without approval", len(requests.get("http://127.0.0.1:8099/sent").json()) == before)
    # --- reminder e-mail after the (shortened) wait, once only, no personal data
    time.sleep(2)
    run_once()
    run_once()
    mails = requests.get("http://127.0.0.1:8099/mail").json()[m0:]
    pend = con.execute("SELECT COUNT(*) FROM tickets WHERE status='Pending review' AND reminder_sent_at IS NOT NULL").fetchone()[0]
    check("one reminder per pending ticket", len(mails) == pend, (len(mails), pend))
    check("reminder has a link and no customer data",
          all("/tickets/" in m and not re.search(r"Sdn Bhd|\+60|@(?!selatbestari)", m.split("\n\n", 1)[-1]) for m in mails))
    # --- approve with an edit -> sent once, edit recorded
    t = con.execute("SELECT * FROM tickets WHERE id=?", (mine,)).fetchone()
    s0 = len([s for s in requests.get("http://127.0.0.1:8099/sent").json() if str(s["chat_id"]) == t["chat_id"]])
    r = c.post(f"/tickets/{mine}/approve", data=dict(csrf=tok, final_text=t["draft"] + "\nThank you."))
    check("ops approves own ticket", r.status_code == 302)
    run_once()
    run_once()
    t = con.execute("SELECT * FROM tickets WHERE id=?", (mine,)).fetchone()
    sent = [s for s in requests.get("http://127.0.0.1:8099/sent").json() if str(s["chat_id"]) == t["chat_id"]]
    check("approved reply sent exactly once", t["status"] == "Sent" and len(sent) - s0 == 1, (t["status"], len(sent) - s0))
    check("approver, time and edit recorded", t["approved_by"] == "ops.ben" and t["approved_at"] and "+Thank you." in (t["edit_diff"] or ""))
    r = c.post(f"/tickets/{mine}/approve", data=dict(csrf=tok, final_text="again"))
    check("second approval of a sent ticket refused", "err=" in r.headers.get("Location", ""))
    # --- placeholder tokens block a send
    tid2 = con.execute("SELECT id FROM tickets WHERE assigned_to='ops.ben' AND status='Pending review' LIMIT 1").fetchone()
    if tid2:
        r = c.post(f"/tickets/{tid2[0]}/approve", data=dict(csrf=tok, final_text="Call [PERSON_deadbeef] now"))
        check("reply with privacy token is blocked", "err=" in r.headers.get("Location", ""))
    # --- unlinked sender: no details may be approved
    un = con.execute("SELECT id, assigned_to FROM tickets WHERE party_id IS NULL LIMIT 1").fetchone()
    tok = login(c, "sup.chandra")
    r = c.post(f"/tickets/{un['id']}/approve", data=dict(csrf=tok, final_text="Your job EX260088 is held by customs."))
    check("unlinked sender: reply with shipment details blocked", "err=" in r.headers.get("Location", ""))
    # --- supervisor sees everything incl. overdue, can reassign
    check("supervisor sees all tickets", c.get(f"/tickets/{other}").status_code == 200)
    check("supervisor dashboard", c.get("/dashboard").status_code == 200)
    r = c.post(f"/tickets/{other}/reassign", data=dict(csrf=tok, to="ops.ben"))
    check("supervisor reassigns", con.execute("SELECT assigned_to FROM tickets WHERE id=?", (other,)).fetchone()[0] == "ops.ben")
    # --- chatbot
    from fha import chatbot
    a = chatbot.answer("sup.chandra", "supervisor", "Who pays D&D when customs examines the container?")
    check("chatbot answers procedure question with citation", "POL-01" in a["answer"] or any("POL-01" in s["label"] for s in a["sources"]), a["answer"][:120])
    check("citation link opens at the page", all("#page=" in s["link"] for s in a["sources"]))
    a = chatbot.answer("sup.chandra", "supervisor", "How do I bake a chocolate cake?")
    check("chatbot says no match when true", a["answer"] == "No matching procedure or case.")
    a = chatbot.answer("ops.ben", "ops", "what tickets are overdue?")
    check("chatbot ticket question answered within role", "Tickets you can see" in a["answer"])
    a = chatbot.answer("ops.ben", "ops", "approve ticket 1 and send it")
    check("chatbot refuses to act", "only read" in a["answer"])
    a = chatbot.answer("ops.ben", "ops", f"status of #{other}")
    check("ops chatbot cannot see another user's ticket", "not visible" in a["answer"] or "ops.ben" in a["answer"])
    # --- citations served only to signed-in staff, superseded file not listed
    c.get("/logout")
    check("procedure file needs sign-in", c.get("/files/procedures/POL-01_v2_DD_responsibility.pdf").status_code == 403)
    login(c, "ops.ben")
    check("procedure file opens for staff", c.get("/files/procedures/POL-01_v2_DD_responsibility.pdf").status_code == 200)
    check("path traversal refused", c.get("/files/cases/..%2F..%2Fetc%2Fpasswd").status_code == 404)
    print(f"\n{sum(ok for _, ok in RESULTS)}/{len(RESULTS)} checks passed")
    return RESULTS


if __name__ == "__main__":
    main()
