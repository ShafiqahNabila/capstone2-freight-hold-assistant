"""Create a local .env with fresh secrets (run once). Never commit .env."""
import secrets
from pathlib import Path
from cryptography.fernet import Fernet

root = Path(__file__).resolve().parent.parent
env = root / ".env"
if env.exists():
    raise SystemExit(".env already exists - not overwriting")
text = (root / ".env.example").read_text()
text = text.replace("VAULT_KEY=", "VAULT_KEY=" + Fernet.generate_key().decode(), 1)
text = text.replace("TOKEN_SALT=", "TOKEN_SALT=" + secrets.token_hex(16), 1)
text = text.replace("FLASK_SECRET_KEY=", "FLASK_SECRET_KEY=" + secrets.token_hex(32), 1)
env.write_text(text)
print("wrote", env)
