"""Token vault: the ONLY place real personal data is kept after ingestion.

* Values are encrypted with Fernet (AES-128-CBC + HMAC) using VAULT_KEY.
* Tokens are stable pseudonyms: TYPE_ + HMAC(salt, value)[:8], so the same
  person gets the same token in every email/document and the model can still
  reason ("the same contact sent both emails") without seeing who it is.
* Identity numbers (NRIC/MyKad), bank accounts and vehicle plates are NOT
  stored here at all: they are removed, because no use case needs them.
* Re-identification is a staff-only function (see fha.web) and is audit-logged.
"""
import hashlib
import hmac
import sqlite3

from cryptography.fernet import Fernet

from .. import config


class Vault:
    def __init__(self, path=None, key=None, salt=None):
        key = key or config.VAULT_KEY
        salt = salt or config.TOKEN_SALT
        if not key or not salt:
            raise RuntimeError("VAULT_KEY and TOKEN_SALT must be set (run scripts/make_keys.py)")
        self.f = Fernet(key.encode())
        self.salt = salt.encode()
        self.con = sqlite3.connect(str(path or config.VAULT_DB), timeout=30, isolation_level=None)
        self.con.execute("PRAGMA journal_mode=WAL")
        self.con.execute("CREATE TABLE IF NOT EXISTS tokens(token TEXT PRIMARY KEY, kind TEXT, enc BLOB)")
        self.con.execute("CREATE TABLE IF NOT EXISTS lexicon(kind TEXT, enc BLOB, h TEXT PRIMARY KEY)")
        self._cache = {}

    # -- pseudonyms --
    def token_for(self, kind: str, value: str) -> str:
        norm = " ".join(value.split()).lower()
        h = hmac.new(self.salt, f"{kind}|{norm}".encode(), hashlib.sha256).hexdigest()[:8]
        tok = f"[{kind}_{h}]"
        if tok not in self._cache:
            self.con.execute("INSERT OR IGNORE INTO tokens(token,kind,enc) VALUES(?,?,?)",
                             (tok, kind, self.f.encrypt(" ".join(value.split()).encode())))
            self._cache[tok] = True
        return tok

    def reveal(self, token: str):
        row = self.con.execute("SELECT enc FROM tokens WHERE token=?", (token,)).fetchone()
        return self.f.decrypt(row[0]).decode() if row else None

    def token_count(self) -> int:
        return self.con.execute("SELECT COUNT(*) FROM tokens").fetchone()[0]

    # -- name lexicon (itself personal data, so encrypted) --
    def add_lexicon(self, kind: str, value: str):
        value = " ".join(value.split())
        if not value:
            return
        h = hashlib.sha256(f"{kind}|{value.lower()}".encode()).hexdigest()
        self.con.execute("INSERT OR IGNORE INTO lexicon(kind,enc,h) VALUES(?,?,?)",
                         (kind, self.f.encrypt(value.encode()), h))

    def lexicon(self):
        return [(k, self.f.decrypt(e).decode()) for k, e in self.con.execute("SELECT kind,enc FROM lexicon")]
