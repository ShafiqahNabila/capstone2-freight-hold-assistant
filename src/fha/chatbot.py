"""Staff chatbot: READ-ONLY. It answers about procedures/closed cases (with citations)
and about tickets the user's role may see. It cannot approve, send or change anything.
"""
import json
import re
import time

from . import config, db
from .engine.analysis import analyse, resolve_job
from .llm import client as llm
from .rag import search
from .worker.agent import INJECTION

TICKET_Q = re.compile(r"(?i)\bticket|tiket|overdue|pending|waiting for (review|approval)|who is handling|assigned|"
                      r"#\d+|my queue|backlog|manual repl")


def visible_tickets_sql(user, role):
    if role == "supervisor":
        return "1=1", ()
    if role == "ops":
        return "(assigned_to=? OR assigned_to IS NULL)", (user,)
    return "0=1", ()


def ticket_answer(con, user, role, q):
    where, args = visible_tickets_sql(user, role)
    m = re.search(r"#\s?(\d+)|ticket\s+(\d+)", q, re.I)
    if m:
        tid = int(m.group(1) or m.group(2))
        t = con.execute(f"SELECT id,status,assigned_to,job_no,created_at,pending_since,approved_by,approved_at,manual_reason "
                        f"FROM tickets WHERE id=? AND {where}", (tid,) + args).fetchone()
        if not t:
            return dict(answer=f"Ticket #{tid} is not visible to you (or does not exist).", sources=[])
        s = (f"Ticket #{t['id']}: status {t['status']}, handled by {t['assigned_to'] or 'nobody yet'}, job {t['job_no'] or '-'}, "
             f"created {t['created_at']}.")
        if t["approved_by"]:
            s += f" Approved by {t['approved_by']} at {t['approved_at']}."
        if t["manual_reason"]:
            s += f" Manual reason: {t['manual_reason']}"
        return dict(answer=s, sources=[dict(label=f"Ticket #{tid}", link=f"/tickets/{tid}")])
    cutoff = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(time.time() - config.REVIEW_REMINDER_MINUTES * 60))
    rows = con.execute(f"SELECT status, COUNT(*) n FROM tickets WHERE {where} GROUP BY status", args).fetchall()
    over = con.execute(f"SELECT id, assigned_to, pending_since FROM tickets WHERE {where} AND status='Pending review' "
                       f"AND pending_since <= ? ORDER BY pending_since", args + (cutoff,)).fetchall()
    s = "Tickets you can see: " + (", ".join(f"{r['status']}: {r['n']}" for r in rows) or "none") + "."
    if re.search(r"(?i)overdue|late|lama|2 ?h", q) or over:
        s += (f" Overdue (pending > {int(config.REVIEW_REMINDER_MINUTES)} min): " +
              (", ".join(f"#{r['id']} ({r['assigned_to'] or 'unassigned'}, since {r['pending_since']})" for r in over) or "none") + ".")
    return dict(answer=s, sources=[dict(label=f"Ticket #{r['id']}", link=f"/tickets/{r['id']}") for r in over[:10]])


def rag_answer(q):
    r = search.retrieve(q, k_proc=4, k_case=3)
    if r["none"]:
        return dict(answer="No matching procedure or case.", sources=[], cases=[])
    procs, cases = r["procedures"], r["cases"]
    srcs = [dict(kind="procedure", **search.cite(p)) for p in procs]
    hist = [dict(kind="case", flags=c["meta"].get("flags", []), **search.cite(c)) for c in cases]
    if llm.enabled():
        system, pv = llm.load_prompt("staff_answer")
        payload = [dict(id=p["chunk_id"], kind="procedure", cite=search.cite(p)["label"], text=p["text_masked"]) for p in procs] + \
                  [dict(id=c["chunk_id"], kind="case", flags=c["meta"].get("flags", []), cite=search.cite(c)["label"],
                        text=c["text_masked"][:400]) for c in cases]
        try:
            out, tid = llm.chat_json(system, f"<sources>{json.dumps(payload, ensure_ascii=False)}</sources>\n<question>{q}</question>",
                                     "staff_answer", pv)
            ids = set(re.findall(r"\[([A-Za-z0-9_\-]+)\]", out.get("answer", "")))
            allowed = {p["id"] for p in payload}
            if out.get("no_match"):
                return dict(answer="No matching procedure or case.", sources=[], cases=[], trace=tid)
            if ids and ids <= allowed:
                return dict(answer=out["answer"], sources=srcs, cases=hist, trace=tid, prompt_version=pv)
        except Exception:
            pass  # fall back to the extractive answer below
    # extractive answer: the procedure text itself, each line cited
    lines = [f"{p['text_masked'].split(chr(10), 1)[-1].strip()} [{search.cite(p)['label']}]" for p in procs[:3]]
    ans = "From the current procedures:\n- " + "\n- ".join(lines) if lines else "No matching procedure (similar past cases below)."
    return dict(answer=ans, sources=srcs, cases=hist)


def answer(user, role, q):
    con = db.connect()
    q = (q or "").strip()[:1000]
    db.audit(con, user, "chatbot.ask", "", {"len": len(q)})
    if not q:
        return dict(answer="Ask about a procedure, a past case, a ticket, or a job / B/L / container number.", sources=[])
    if INJECTION.search(q) or re.search(r"(?i)\b(approve|send|delete|reject)\b.*\b(ticket|reply|it)\b", q):
        return dict(answer="I can only read. I cannot approve, send, change or delete anything - use the ticket screen.",
                    sources=[])
    if TICKET_Q.search(q):
        return ticket_answer(con, user, role, q)
    jobs, _ = resolve_job(con, q)
    if jobs:
        out = []
        for j in jobs[:2]:
            a = analyse(j, con)
            p = a["primary_cause"]
            out.append(f"{j} ({a['job']['direction']}, status {a['job']['status']}): " +
                       (f"most likely cause: {p['label']} since {p['first']} ({p['party']}); evidence {', '.join(p['evidence'][:4])}."
                        if p else "not enough evidence for a cause.") +
                       (f" D&D: {a['dd']['total_chargeable_days']} chargeable days, RM{a['dd']['total_amount']:,.2f}." if a['dd']['total_chargeable_days'] else "") +
                       (" Notes: " + " ".join(a["notes"][:2]) if a["notes"] else ""))
        return dict(answer="\n".join(out), sources=[dict(label=f"Open {j}", link=f"/shipment?q={j}") for j in jobs[:2]])
    return rag_answer(q)
