"""Staff web app.

  python -m fha.web.app     (http://127.0.0.1:5000)

Authority is checked on the SERVER for every route with @need(permission);
hiding a button is only cosmetics. Roles:
  ops        operations executive: own + unassigned tickets, evidence, approve/edit/reject, chatbot
  supervisor everything ops can + all tickets, overdue, reassign, who approved what, dashboard
  admin      users, Telegram chat links, procedure documents, audit log. Cannot see or approve replies.
"""
import functools
import json
import re
import secrets
import time
from pathlib import Path

from flask import Flask, abort, g, jsonify, redirect, render_template, request, send_file, session, url_for
from werkzeug.security import check_password_hash, generate_password_hash
from werkzeug.utils import secure_filename

from .. import chatbot, config, db
from ..engine.analysis import analyse, resolve_job
from ..privacy.vault import Vault
from ..worker import tickets as T

PERMS = {
    "ops": {"tickets.view", "tickets.review", "evidence.view", "chat", "shipment.lookup", "reveal"},
    "supervisor": {"tickets.view", "tickets.view_all", "tickets.review", "tickets.reassign", "approvals.view",
                   "evidence.view", "chat", "shipment.lookup", "reveal", "dashboard"},
    "admin": {"users.manage", "links.manage", "procedures.manage", "audit.view"},
}

app = Flask(__name__, template_folder="templates", static_folder="static")
if not config.SECRET_KEY:
    raise SystemExit("FLASK_SECRET_KEY missing: run scripts/make_keys.py")
app.config.update(SECRET_KEY=config.SECRET_KEY, SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax",
                  PERMANENT_SESSION_LIFETIME=8 * 3600, MAX_CONTENT_LENGTH=10 * 1024 * 1024)
_failed = {}


def con():
    if "con" not in g:
        g.con = db.connect()
    return g.con


@app.teardown_appcontext
def _close(_):
    c = g.pop("con", None)
    if c:
        c.close()


@app.after_request
def headers(resp):
    resp.headers["X-Frame-Options"] = "SAMEORIGIN"
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Referrer-Policy"] = "no-referrer"
    resp.headers["Content-Security-Policy"] = "default-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; frame-ancestors 'self'"
    resp.headers["Cache-Control"] = "no-store"
    return resp


def user():
    u = session.get("u")
    if not u:
        return None
    row = con().execute("SELECT * FROM users WHERE username=? AND active=1", (u,)).fetchone()
    return row


def can(perm):
    u = user()
    return bool(u and perm in PERMS.get(u["role"], set()))


def need(perm):
    def deco(f):
        @functools.wraps(f)
        def w(*a, **k):
            u = user()
            if not u:
                return redirect(url_for("login", next=request.path))
            if perm not in PERMS.get(u["role"], set()):
                db.audit(con(), u["username"], "access.denied", request.path, {"perm": perm})
                abort(403)
            if request.method == "POST":
                tok = request.form.get("csrf") or request.headers.get("X-CSRF")
                if not tok or not secrets.compare_digest(tok, session.get("csrf", "")):
                    abort(400, "CSRF token missing or wrong")
            g.user = u
            return f(*a, **k)
        return w
    return deco


@app.context_processor
def ctx():
    u = user()
    pending = 0
    if u and "tickets.review" in PERMS.get(u["role"], set()):
        pending = _pending_count(u)
    return dict(me=u, can=can, csrf=session.get("csrf", ""), pending_count=pending, cfg=config)


def _visible(u):
    if "tickets.view_all" in PERMS[u["role"]]:
        return "1=1", ()
    return "(assigned_to=? OR assigned_to IS NULL)", (u["username"],)


def _pending_count(u):
    w, a = _visible(u)
    return con().execute(f"SELECT COUNT(*) FROM tickets WHERE status='Pending review' AND {w}", a).fetchone()[0]


# ---------------- auth ----------------
@app.route("/login", methods=["GET", "POST"])
def login():
    err = None
    if request.method == "POST":
        un = request.form.get("username", "").strip().lower()
        f = _failed.get(un, [0, 0])
        if f[0] >= 5 and time.time() - f[1] < 300:
            err = "Too many attempts. Wait 5 minutes."
        else:
            row = con().execute("SELECT * FROM users WHERE username=? AND active=1", (un,)).fetchone()
            if row and check_password_hash(row["pw_hash"], request.form.get("password", "")):
                session.clear()
                session["u"], session["csrf"] = un, secrets.token_hex(16)
                session.permanent = True
                _failed.pop(un, None)
                db.audit(con(), un, "login.ok")
                nxt = request.args.get("next", "/")
                return redirect(nxt if nxt.startswith("/") and not nxt.startswith("//") else "/")
            _failed[un] = [f[0] + 1, time.time()]
            db.audit(con(), un or "?", "login.failed")
            err = "Wrong username or password."
    return render_template("login.html", err=err)


@app.route("/logout")
def logout():
    u = session.get("u")
    session.clear()
    if u:
        db.audit(con(), u, "logout")
    return redirect("/login")


@app.route("/")
def home():
    u = user()
    if not u:
        return redirect("/login")
    if u["role"] == "admin":
        return redirect("/admin/users")
    return redirect("/tickets?status=Pending+review")


# ---------------- tickets ----------------
@app.route("/api/pending")
@need("tickets.view")
def api_pending():
    return jsonify(pending=_pending_count(g.user))


@app.route("/tickets")
@need("tickets.view")
def tickets():
    w, a = _visible(g.user)
    st = request.args.get("status")
    q = f"SELECT * FROM tickets WHERE {w}" + (" AND status=?" if st else "") + " ORDER BY id DESC LIMIT 300"
    rows = con().execute(q, a + ((st,) if st else ())).fetchall()
    cutoff = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(time.time() - config.REVIEW_REMINDER_MINUTES * 60))
    return render_template("tickets.html", rows=rows, status=st, cutoff=cutoff,
                           statuses=["New", "Pending review", "Manual reply needed", "Approved", "Sent", "Rejected", "Closed"])


def _ticket_or_404(tid):
    w, a = _visible(g.user)
    t = con().execute(f"SELECT * FROM tickets WHERE id=? AND {w}", (tid,) + a).fetchone()
    if not t:
        abort(404)
    return t


@app.route("/tickets/<int:tid>")
@need("tickets.view")
def ticket(tid):
    t = _ticket_or_404(tid)
    db.audit(con(), g.user["username"], "ticket.view", f"ticket:{tid}")
    an = json.loads(t["analysis"]) if t["analysis"] else None
    srcs = json.loads(t["draft_sources"] or "[]")
    ops = [r["username"] for r in con().execute("SELECT username FROM users WHERE role='ops' AND active=1")]
    hist = con().execute("SELECT * FROM audit_log WHERE object=? ORDER BY id", (f"ticket:{tid}",)).fetchall()
    trace = con().execute("SELECT trace_id,prompt_version,model,tokens_in,tokens_out,latency_ms,status FROM llm_traces WHERE trace_id=?",
                          (t["trace_id"],)).fetchone() if t["trace_id"] else None
    return render_template("ticket.html", t=t, raw=T.raw_message(t), an=an, srcs=srcs, ops=ops, hist=hist, trace=trace,
                           err=request.args.get("err"))


@app.route("/tickets/<int:tid>/approve", methods=["POST"])
@need("tickets.review")
def ticket_approve(tid):
    t = _ticket_or_404(tid)
    if g.user["role"] == "ops" and t["assigned_to"] not in (None, g.user["username"]):
        abort(403)
    try:
        T.approve(con(), tid, g.user["username"], request.form.get("final_text", ""))
    except T.ApprovalError as e:
        return redirect(url_for("ticket", tid=tid, err=str(e)))
    return redirect(url_for("ticket", tid=tid))


@app.route("/tickets/<int:tid>/reject", methods=["POST"])
@need("tickets.review")
def ticket_reject(tid):
    _ticket_or_404(tid)
    try:
        T.reject(con(), tid, g.user["username"], request.form.get("reason", "") or "no reason given")
    except T.ApprovalError as e:
        return redirect(url_for("ticket", tid=tid, err=str(e)))
    return redirect(url_for("ticket", tid=tid))


@app.route("/tickets/<int:tid>/reassign", methods=["POST"])
@need("tickets.reassign")
def ticket_reassign(tid):
    _ticket_or_404(tid)
    try:
        T.reassign(con(), tid, g.user["username"], request.form.get("to", ""))
    except T.ApprovalError as e:
        return redirect(url_for("ticket", tid=tid, err=str(e)))
    return redirect(url_for("ticket", tid=tid))


@app.route("/tickets/<int:tid>/close", methods=["POST"])
@need("tickets.review")
def ticket_close(tid):
    _ticket_or_404(tid)
    T.close(con(), tid, g.user["username"])
    return redirect(url_for("ticket", tid=tid))


@app.route("/reveal", methods=["POST"])
@need("reveal")
def reveal():
    """Staff-only re-identification of a token. The model never calls this; every use is audited."""
    tok = request.form.get("token", "")
    if not re.fullmatch(r"\[[A-Z]+_[A-Za-z0-9]+\]", tok):
        abort(400)
    if tok.startswith("[CUSTOMER_"):
        pid = tok[10:-1]
        from ..ingest.legacy import se16
        val = next((p["NAME"] for p in se16(config.EXPORTS_DIR / "SE16_PTYMST.txt") if p["PARTYID"] == pid), None)
    else:
        val = Vault().reveal(tok)
    db.audit(con(), g.user["username"], "pii.reveal", tok, {"reason": request.form.get("reason", "")[:100]})
    return jsonify(token=tok, value=val or "(not found)")


# ---------------- shipment lookup ----------------
@app.route("/shipment")
@need("shipment.lookup")
def shipment():
    q = request.args.get("q", "").strip()
    a, jobs = None, []
    if q:
        jobs, _ = resolve_job(con(), q)
        if jobs:
            a = analyse(jobs[0], con())
            db.audit(con(), g.user["username"], "shipment.lookup", jobs[0])
    return render_template("shipment.html", q=q, a=a, jobs=jobs)


# ---------------- chatbot ----------------
@app.route("/chat", methods=["GET", "POST"])
@need("chat")
def chat():
    hist = session.get("chat", [])[-8:]
    if request.method == "POST":
        q = request.form.get("q", "")
        r = chatbot.answer(g.user["username"], g.user["role"], q)
        hist.append(dict(q=q, **r))
        session["chat"] = hist[-8:]
        return redirect("/chat")
    return render_template("chat.html", hist=hist)


# ---------------- supervisor ----------------
@app.route("/dashboard")
@need("dashboard")
def dashboard():
    c = con()
    by_status = c.execute("SELECT status, COUNT(*) n FROM tickets GROUP BY status").fetchall()
    resp = c.execute("SELECT approved_by, COUNT(*) n, AVG((julianday(approved_at)-julianday(created_at))*1440) mins "
                     "FROM tickets WHERE approved_at IS NOT NULL GROUP BY approved_by").fetchall()
    causes = {}
    for (an,) in c.execute("SELECT analysis FROM tickets WHERE analysis IS NOT NULL"):
        p = (json.loads(an) or {}).get("primary_cause")
        k = p["label"] if p else "No cause found"
        causes[k] = causes.get(k, 0) + 1
    manual = c.execute("SELECT manual_reason, COUNT(*) n FROM tickets WHERE status='Manual reply needed' GROUP BY 1").fetchall()
    approvals = c.execute("SELECT id, approved_by, approved_at, CASE WHEN edit_diff!='' THEN 'edited' ELSE 'as drafted' END e, status "
                          "FROM tickets WHERE approved_by IS NOT NULL ORDER BY approved_at DESC LIMIT 50").fetchall()
    return render_template("dashboard.html", by_status=by_status, resp=resp, causes=sorted(causes.items(), key=lambda x: -x[1]),
                           manual=manual, approvals=approvals)


# ---------------- admin ----------------
@app.route("/admin/users", methods=["GET", "POST"])
@need("users.manage")
def admin_users():
    err = None
    if request.method == "POST":
        un = re.sub(r"[^a-z0-9_.]", "", request.form.get("username", "").lower())
        role = request.form.get("role")
        if role not in PERMS or not un:
            err = "bad username or role"
        elif request.form.get("action") == "deactivate":
            con().execute("UPDATE users SET active=0 WHERE username=?", (un,))
            db.audit(con(), g.user["username"], "user.deactivated", un)
        else:
            pw = request.form.get("password", "")
            if len(pw) < 10:
                err = "password must have at least 10 characters"
            else:
                con().execute("INSERT OR REPLACE INTO users(username,display,role,pw_hash,email,active) VALUES(?,?,?,?,?,1)",
                              (un, request.form.get("display", un)[:60], role, generate_password_hash(pw),
                               request.form.get("email", "")[:120] or None))
                db.audit(con(), g.user["username"], "user.saved", un, {"role": role})
    rows = con().execute("SELECT username,display,role,email,active FROM users ORDER BY role,username").fetchall()
    return render_template("admin_users.html", rows=rows, err=err, roles=list(PERMS))


@app.route("/admin/links", methods=["GET", "POST"])
@need("links.manage")
def admin_links():
    err = None
    if request.method == "POST":
        chat_id = re.sub(r"[^0-9\-]", "", request.form.get("chat_id", ""))
        pid = request.form.get("party_id", "")
        if request.form.get("action") == "unlink":
            con().execute("DELETE FROM telegram_links WHERE chat_id=?", (chat_id,))
            db.audit(con(), g.user["username"], "chat.unlinked", chat_id)
        elif not con().execute("SELECT 1 FROM parties WHERE party_id=? AND ptype='LOCAL'", (pid,)).fetchone():
            err = "unknown customer"
        else:
            con().execute("INSERT OR REPLACE INTO telegram_links VALUES(?,?,?,?,1)", (chat_id, pid, g.user["username"], db.now_iso()))
            db.audit(con(), g.user["username"], "chat.linked", chat_id, {"party": pid,
                     "verification": request.form.get("verification", "")[:80]})
    links = con().execute("SELECT * FROM telegram_links ORDER BY linked_at DESC").fetchall()
    props = con().execute("SELECT p.* FROM telegram_link_proposals p LEFT JOIN telegram_links l USING(chat_id) "
                          "WHERE l.chat_id IS NULL").fetchall()
    parties = con().execute("SELECT party_id, name_token FROM parties WHERE ptype='LOCAL' ORDER BY party_id").fetchall()
    return render_template("admin_links.html", links=links, props=props, parties=parties, err=err)


@app.route("/admin/procedures", methods=["GET", "POST"])
@need("procedures.manage")
def admin_procedures():
    msg = None
    if request.method == "POST":
        f = request.files.get("file")
        code = re.sub(r"[^A-Z0-9\-]", "", request.form.get("doc_code", "").upper())
        ver = re.sub(r"\D", "", request.form.get("version", ""))
        title = request.form.get("title", "")[:120]
        head = f.stream.read(5) if f else b""
        if not (f and code and ver and f.filename.lower().endswith(".pdf") and head == b"%PDF-"):
            msg = "Upload refused: need code, version and a real PDF file."
        else:
            f.stream.seek(0)
            dest = config.VAR_DIR / "uploads" / "procedures"
            dest.mkdir(parents=True, exist_ok=True)
            name = secure_filename(f"{code}_v{ver}_{Path(f.filename).stem}.pdf")
            f.save(dest / name)
            c = con()
            from ..rag import index
            index.register(c)
            c.execute("INSERT OR REPLACE INTO proc_register VALUES(?,?,?,?,?,?,?,?,?)",
                      (code, ver, title, time.strftime("%d/%m/%Y"), "Current", name, str(dest / name), g.user["username"], db.now_iso()))
            index.build(verbose=False)
            db.audit(c, g.user["username"], "procedure.uploaded", f"{code} v{ver}", {"file": name})
            msg = f"{code} v{ver} is now current; older versions are superseded and removed from search."
    regs = json.loads((con().execute("SELECT v FROM kv WHERE k='proc_status'").fetchone() or ["[]"])[0])
    return render_template("admin_procs.html", regs=regs, msg=msg)


@app.route("/audit")
@need("audit.view")
def audit():
    rows = con().execute("SELECT * FROM audit_log ORDER BY id DESC LIMIT 500").fetchall()
    return render_template("audit.html", rows=rows)


# ---------------- files (citations open at the page) ----------------
@app.route("/files/procedures/<name>")
def file_proc(name):
    if not (can("chat") or can("procedures.manage")):
        abort(403)
    regs = json.loads((con().execute("SELECT v FROM kv WHERE k='proc_status'").fetchone() or ["[]"])[0])
    if name not in {r["file"] for r in regs}:
        abort(404)
    p = config.COMPANY_DIR / "procedures" / name
    if not p.exists():
        p = config.VAR_DIR / "uploads" / "procedures" / name
    return send_file(p, mimetype="application/pdf")


@app.route("/files/cases/<name>")
def file_case(name):
    if not can("evidence.view"):
        abort(403)
    if not re.fullmatch(r"CC-\d{4}-\d{3}\.pdf", name):
        abort(404)
    db.audit(con(), session.get("u"), "case.opened", name)
    return send_file(config.COMPANY_DIR / "closed_cases" / name, mimetype="application/pdf")


@app.errorhandler(403)
def e403(e):
    return render_template("error.html", code=403, msg="You are not allowed to do this."), 403


@app.errorhandler(404)
def e404(e):
    return render_template("error.html", code=404, msg="Not found."), 404


def main():
    db.init(db.connect())
    T.ensure_schema(db.connect())
    app.run(host="127.0.0.1", port=5000, debug=False, threaded=True)


if __name__ == "__main__":
    main()
