"""Create demo staff accounts (fictional people). Passwords come from DEMO_PASSWORD in .env,
or are generated and printed once. Never commit passwords.

  python -m scripts.seed_users
"""
import os
import secrets
from werkzeug.security import generate_password_hash
from fha import db

USERS = [("ops.aina", "Aina (Ops)", "ops", "ops.aina@selatbestari.example"),
         ("ops.ben", "Ben (Ops)", "ops", "ops.ben@selatbestari.example"),
         ("sup.chandra", "Chandra (Supervisor)", "supervisor", "sup.chandra@selatbestari.example"),
         ("admin.dev", "Dev (Admin)", "admin", "admin.dev@selatbestari.example")]

if __name__ == "__main__":
    con = db.init(db.connect())
    pw = os.environ.get("DEMO_PASSWORD") or secrets.token_urlsafe(9)
    for u, d, r, e in USERS:
        con.execute("INSERT OR REPLACE INTO users(username,display,role,pw_hash,email,active) VALUES(?,?,?,?,?,1)",
                    (u, d, r, generate_password_hash(pw), e))
    print("users:", ", ".join(u for u, *_ in USERS), "| password:", "(from DEMO_PASSWORD)" if os.environ.get("DEMO_PASSWORD") else pw)
