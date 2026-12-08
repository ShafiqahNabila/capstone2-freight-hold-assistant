"""Stand-in for the course Telegram simulator + SMTP test mailbox, for automated tests
on machines without Docker. Same Bot API shape: /bot<token>/getUpdates, /sendMessage.

  python -m tests.mock_services        (Telegram on 127.0.0.1:8099, SMTP on 127.0.0.1:1099)
  POST /inject {"chat_id":..,"text":..}   -> queues a customer message
  GET  /sent  /mail                        -> what the bot sent / which e-mails arrived
"""
import json
import socket
import threading
import time

from flask import Flask, jsonify, request

app = Flask(__name__)
UPDATES, SENT, MAIL = [], [], []
LOCK = threading.Lock()
NEXT = [1000]


@app.post("/inject")
def inject():
    d = request.get_json()
    with LOCK:
        NEXT[0] += 1
        UPDATES.append({"update_id": NEXT[0], "message": {"message_id": NEXT[0], "date": int(time.time()),
                        "chat": {"id": int(d["chat_id"]), "type": "private"}, "text": d["text"]}})
    return jsonify(ok=True, update_id=NEXT[0])


@app.route("/bot<token>/getMe", methods=["GET", "POST"])
def get_me(token):
    return jsonify(ok=True, result={"id": 1, "is_bot": True, "username": "mock_bot"})


@app.route("/bot<token>/getUpdates", methods=["GET", "POST"])
def get_updates(token):
    d = request.get_json(silent=True) or request.args
    off = int(d.get("offset", 0) or 0)
    with LOCK:
        UPDATES[:] = [u for u in UPDATES if u["update_id"] >= off]  # Telegram semantics: offset confirms
        res = list(UPDATES[:100])
    return jsonify(ok=True, result=res)


@app.route("/bot<token>/sendMessage", methods=["POST"])
def send_message(token):
    d = request.get_json()
    with LOCK:
        SENT.append(d)
    return jsonify(ok=True, result={"message_id": len(SENT), "chat": {"id": d["chat_id"]}, "text": d["text"]})


LLM = {"mode": "ok", "calls": 0}


@app.post("/llm_mode")
def llm_mode():
    LLM["mode"] = request.get_json()["mode"]
    return jsonify(LLM)


@app.post("/v1/chat/completions")
def chat_completions():
    """Fake OpenAI-compatible model. modes: ok | bad (hallucinates) | slow | down."""
    import re as _re
    LLM["calls"] += 1
    d = request.get_json()
    user = d["messages"][-1]["content"]
    prompt_tokens = sum(len(m["content"]) for m in d["messages"]) // 4
    if LLM["mode"] == "strict" and ("max_tokens" in d or "temperature" in d):
        return jsonify(error={"message": "Unsupported parameter: 'max_tokens' is not supported with this model. "
                                         "Use 'max_completion_tokens' instead."}), 400
    if LLM["mode"] == "down":
        return jsonify(error="unavailable"), 503
    if LLM["mode"] == "slow":
        time.sleep(30)
    if "<facts>" in user:
        facts = json.loads(user.split("<facts>", 1)[1].split("</facts>", 1)[0])
        ev = [e["id"] for e in facts.get("evidence", [])][:2]
        cit = [p["id"] for p in facts.get("procedures", [])][:1]
        pc = facts.get("primary_cause") or {}
        if LLM["mode"] == "bad":
            out = dict(reply="Your container will be released tomorrow and we will waive the RM 9,999 charge.",
                       evidence_ids=["E99"], citation_ids=["MADE-UP"], confidence="high", needs_human=False)
        else:
            out = dict(reply=f"Hello, shipment {facts['job']}: {pc.get('label', 'status under review')}. "
                             "We will update you when it is confirmed. - Selat Bestari Logistics Operations",
                       evidence_ids=ev, citation_ids=cit, confidence="medium", needs_human=not ev,
                       reason_if_needs_human="" if ev else "no evidence")
    else:
        ids = _re.findall(r'"id": "([^"]+)"', user)
        out = dict(answer=f"See the procedure [{ids[0]}]." if ids else "No matching procedure or case.",
                   used_ids=ids[:1], no_match=not ids)
    text = json.dumps(out)
    return jsonify(choices=[{"message": {"content": text}}],
                   usage={"prompt_tokens": prompt_tokens, "completion_tokens": len(text) // 4})


@app.get("/sent")
def sent():
    return jsonify(SENT)


@app.get("/mail")
def mail():
    return jsonify(MAIL)


def smtp_server(port=1099):
    """Minimal SMTP sink (enough for smtplib.send_message)."""
    s = socket.socket()
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind(("127.0.0.1", port))
    s.listen(5)
    while True:
        c, _ = s.accept()
        f = c.makefile("rwb")

        def w(x):
            f.write((x + "\r\n").encode())
            f.flush()
        w("220 mock")
        data, in_data = [], False
        while True:
            line = f.readline()
            if not line:
                break
            t = line.decode(errors="replace").rstrip("\r\n")
            if in_data:
                if t == ".":
                    in_data = False
                    with LOCK:
                        MAIL.append("\n".join(data))
                    data = []
                    w("250 queued")
                else:
                    data.append(t)
                continue
            cmd = t.upper()
            if cmd.startswith(("EHLO", "HELO")):
                w("250 mock")
            elif cmd.startswith("DATA"):
                in_data = True
                w("354 go")
            elif cmd.startswith("QUIT"):
                w("221 bye")
                break
            else:
                w("250 ok")
        c.close()


if __name__ == "__main__":
    threading.Thread(target=smtp_server, daemon=True).start()
    app.run(host="127.0.0.1", port=8099, threaded=True)
