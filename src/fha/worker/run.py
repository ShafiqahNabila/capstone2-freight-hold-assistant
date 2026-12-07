"""Background workers (run in a separate process from the web app):

  python -m fha.worker.run            # Telegram poller + 2 agent workers + sender + reminders
  python -m fha.worker.run --once     # one pass of everything (tests, demo)

Each loop survives errors (logged to the audit log) and keeps its state in the
database, so a restart loses nothing.
"""
import socket
import sys
import threading
import time

from .. import db
from . import tickets as T

STOP = threading.Event()


def _loop(name, fn, pause):
    con = db.connect()
    while not STOP.is_set():
        try:
            busy = fn(con)
        except Exception as e:  # keep running; record the error
            busy = 0
            try:
                db.audit(con, name, "worker.error", "", {"error": f"{type(e).__name__}: {str(e)[:200]}"})
            except Exception:
                pass
            time.sleep(5)
        if not busy:
            time.sleep(pause)


def agent_step(con):
    t = T.claim_next(con, socket.gethostname())
    if not t:
        return 0
    if t["attempts"] > 3:
        with db.tx(con):
            con.execute("UPDATE tickets SET status='Manual reply needed', manual_reason='Processing failed 3 times', "
                        "lease_until=NULL WHERE id=?", (t["id"],))
        return 1
    T.process_ticket(con, t)
    return 1


def run_once():
    con = db.init(db.connect())
    T.ensure_schema(con)
    out = {}
    try:
        out["received"] = T.poll_once(con)
    except Exception as e:
        out["poll_error"] = str(e)[:100]
    n = 0
    while agent_step(con):
        n += 1
    out["processed"] = n
    try:
        out["sent"] = T.send_outbox_once(con)
    except Exception as e:
        out["send_error"] = str(e)[:100]
    out["reminders"] = T.send_reminders_once(con)
    return out


def main():
    con = db.init(db.connect())
    T.ensure_schema(con)
    if "--once" in sys.argv:
        print(run_once())
        return
    loops = [("telegram", T.poll_once, 1), ("agent-1", agent_step, 1), ("agent-2", agent_step, 1),
             ("sender", T.send_outbox_once, 2), ("reminder", T.send_reminders_once, 20)]
    ths = [threading.Thread(target=_loop, args=l, daemon=True, name=l[0]) for l in loops]
    for t in ths:
        t.start()
    print("workers running:", ", ".join(l[0] for l in loops))
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        STOP.set()


if __name__ == "__main__":
    main()
