"""Central settings. Everything comes from environment variables or a local .env file.

No secret has a default value in code. Copy .env.example to .env and fill it in.
"""
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]   # repository root (src/fha/config.py -> ../..)


def _load_dotenv(path: Path) -> None:
    """Tiny .env loader (no extra dependency). Existing env vars win."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


_load_dotenv(ROOT / ".env")


def env(name: str, default: str = "") -> str:
    return os.environ.get(name, default)


# --- data locations (project data is never inside the repository) ---
DATA_DIR = Path(env("DATA_DIR", str(ROOT.parent / "Capstone2_student")))
EXPORTS_DIR = DATA_DIR / "exports"
COMPANY_DIR = DATA_DIR / "company_files"
VAR_DIR = Path(env("VAR_DIR", str(ROOT / "var")))          # git-ignored
VAR_DIR.mkdir(parents=True, exist_ok=True)
APP_DB = VAR_DIR / "app.db"          # masked operational data, tickets, audit
VAULT_DB = VAR_DIR / "vault.db"      # encrypted real values (staff-only re-identification)

# --- scenario ---
TODAY = env("SCENARIO_TODAY", "2026-11-20")

# --- model (OpenAI-compatible API: OpenAI, Gemini's OpenAI endpoint, or local Ollama) ---
LLM_PROVIDER = env("LLM_PROVIDER", "none")      # none | openai_compatible
LLM_BASE_URL = env("LLM_BASE_URL", "https://api.openai.com/v1")
LLM_API_KEY = env("LLM_API_KEY")
LLM_MODEL = env("LLM_MODEL", "gpt-4.1-mini")
LLM_TIMEOUT_S = float(env("LLM_TIMEOUT_S", "20"))
LLM_MAX_RETRIES = int(env("LLM_MAX_RETRIES", "2"))
LLM_PRICE_IN_PER_M = float(env("LLM_PRICE_IN_PER_M", "0.40"))    # USD per 1M input tokens
LLM_PRICE_OUT_PER_M = float(env("LLM_PRICE_OUT_PER_M", "1.60"))  # USD per 1M output tokens
LLM_MAX_CALLS_PER_MIN = int(env("LLM_MAX_CALLS_PER_MIN", "30"))
EMBED_PROVIDER = env("EMBED_PROVIDER", "local")  # local (LSA) | openai_compatible
EMBED_MODEL = env("EMBED_MODEL", "text-embedding-3-small")

# --- privacy ---
VAULT_KEY = env("VAULT_KEY")         # Fernet key; generate with scripts/make_keys.py
TOKEN_SALT = env("TOKEN_SALT")       # HMAC salt for stable pseudonym tokens

# --- Telegram (same code for real Telegram and the simulator) ---
TELEGRAM_API_BASE = env("TELEGRAM_API_BASE", "http://127.0.0.1:8082")
TELEGRAM_BOT_TOKEN = env("TELEGRAM_BOT_TOKEN")
TELEGRAM_POLL_TIMEOUT_S = int(env("TELEGRAM_POLL_TIMEOUT_S", "10"))

# --- email reminders ---
SMTP_HOST = env("SMTP_HOST", "127.0.0.1")
SMTP_PORT = int(env("SMTP_PORT", "1026"))
SMTP_FROM = env("SMTP_FROM", "hold-assistant@selatbestari.example")
REVIEW_REMINDER_MINUTES = float(env("REVIEW_REMINDER_MINUTES", "120"))
APP_BASE_URL = env("APP_BASE_URL", "http://127.0.0.1:5000")

# --- web ---
SECRET_KEY = env("FLASK_SECRET_KEY")
CUSTOMER_MSG_PER_MIN = int(env("CUSTOMER_MSG_PER_MIN", "6"))
