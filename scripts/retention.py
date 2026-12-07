"""Retention and deletion (see docs/PRIVACY_DESIGN_NOTE.md section 8).

  python -m scripts.retention                 # apply the retention schedule
  python -m scripts.retention --erase TOKEN   # data-subject erasure: remove one vault value

Schedule (assumptions, to be confirmed by the DPO):
  * model traces (masked prompts/outputs) ........ 30 days
  * response cache ................................ 7 days
  * closed/rejected tickets: raw message ......... 90 days (masked ticket kept 2 years for audit)
  * outbox payloads after sending ................ 7 days
  * audit log ..................................... 2 years
"""
import sys
import time

from fha import db
from fha.privacy.vault import Vault


def ago(days):
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(time.time() - days * 86400))


def apply():
    con = db.connect()
    n = {}
    n["traces"] = con.execute("DELETE FROM llm_traces WHERE ts < ?", (ago(30),)).rowcount
    n["cache"] = con.execute("DELETE FROM cache WHERE created_at < ?", (ago(7),)).rowcount
    n["raw_messages"] = con.execute("UPDATE tickets SET message_enc=NULL WHERE status IN ('Closed','Rejected','Sent') "
                                    "AND updated_at < ?", (ago(90),)).rowcount
    n["outbox"] = con.execute("UPDATE outbox SET text='[purged]' WHERE status='sent' AND sent_at < ?", (ago(7),)).rowcount
    n["tickets"] = con.execute("DELETE FROM tickets WHERE updated_at < ?", (ago(730),)).rowcount
    n["audit"] = con.execute("DELETE FROM audit_log WHERE ts < ?", (ago(730),)).rowcount
    db.audit(con, "retention", "retention.applied", "", n)
    print(n)


def erase(token):
    v = Vault()
    v.con.execute("DELETE FROM tokens WHERE token=?", (token,))
    db.audit(db.connect(), "dpo", "pii.erased", token)
    print("erased", token, "- masked records keep the token, which can no longer be re-identified")


if __name__ == "__main__":
    if "--erase" in sys.argv:
        erase(sys.argv[sys.argv.index("--erase") + 1])
    else:
        apply()
