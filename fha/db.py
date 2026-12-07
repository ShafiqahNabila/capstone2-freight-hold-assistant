"""SQLite storage. app.db holds only MASKED data plus the workflow tables.

WAL mode + short transactions let the web app, the Telegram poller and the
worker run as separate processes on the same file.
"""
import json
import sqlite3
import time
from contextlib import contextmanager

from . import config

SCHEMA = """
-- ---------- shipment data (masked, built by fha.ingest.build) ----------
CREATE TABLE IF NOT EXISTS jobs(
  job_no TEXT PRIMARY KEY, direction TEXT, customer_token TEXT, party_id TEXT,
  bl_no TEXT, vessel TEXT, voyage TEXT, eta TEXT, status TEXT, carrier TEXT, terminal TEXT,
  hs_code TEXT, goods TEXT);
CREATE TABLE IF NOT EXISTS containers(
  cntr TEXT PRIMARY KEY, job_no TEXT, size TEXT, type TEXT,
  disch TEXT, gate_out TEXT, gate_in TEXT, empty_rtn TEXT, raw TEXT);
CREATE TABLE IF NOT EXISTS charges(
  job_no TEXT, ln INTEGER, code TEXT, descr TEXT, amount REAL, invoice TEXT, posted TEXT);
CREATE TABLE IF NOT EXISTS customs(
  job_no TEXT PRIMARY KEY, form_type TEXT, form_no TEXT, submit_dt TEXT, status TEXT,
  appr_dt TEXT, hs_code TEXT, cif_myr REAL, duty_myr REAL);
CREATE TABLE IF NOT EXISTS permits(
  job_no TEXT, permit_type TEXT, permit_no TEXT, appl_dt TEXT, appr_dt TEXT, status TEXT);
CREATE TABLE IF NOT EXISTS events(
  id INTEGER PRIMARY KEY, job_no TEXT, ts TEXT, source_type TEXT, source_ref TEXT,
  kind TEXT, cause TEXT, party TEXT, summary TEXT, text_masked TEXT,
  link_method TEXT, conflict TEXT, start_dt TEXT, end_dt TEXT);
CREATE INDEX IF NOT EXISTS ix_events_job ON events(job_no);
CREATE TABLE IF NOT EXISTS documents(
  doc_id TEXT PRIMARY KEY, file TEXT, pages TEXT, doc_type TEXT, job_no TEXT,
  link_method TEXT, fields TEXT, text_masked TEXT, flags TEXT, ocr INTEGER, rotated INTEGER);
CREATE TABLE IF NOT EXISTS tracker(
  job_no TEXT, sheet TEXT, row INTEGER, status TEXT, remark_masked TEXT, eta TEXT);

-- ---------- RAG ----------
CREATE TABLE IF NOT EXISTS rag_chunks(
  chunk_id TEXT PRIMARY KEY, kind TEXT, doc_code TEXT, version TEXT, title TEXT,
  section TEXT, page INTEGER, file TEXT, text_masked TEXT, meta TEXT);

-- ---------- workflow ----------
CREATE TABLE IF NOT EXISTS users(
  username TEXT PRIMARY KEY, display TEXT, role TEXT, pw_hash TEXT, email TEXT, active INTEGER DEFAULT 1);
CREATE TABLE IF NOT EXISTS telegram_links(
  chat_id TEXT PRIMARY KEY, party_id TEXT, linked_by TEXT, linked_at TEXT, verified INTEGER DEFAULT 1);
CREATE TABLE IF NOT EXISTS telegram_updates(
  update_id INTEGER PRIMARY KEY, chat_id TEXT, received_at TEXT, ticket_id INTEGER);
CREATE TABLE IF NOT EXISTS kv(k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS tickets(
  id INTEGER PRIMARY KEY, chat_id TEXT, party_id TEXT, message_masked TEXT,
  status TEXT, assigned_to TEXT, created_at TEXT, updated_at TEXT,
  intent TEXT, refs TEXT, job_no TEXT, manual_reason TEXT,
  draft TEXT, draft_sources TEXT, final_text TEXT, analysis TEXT,
  approved_by TEXT, approved_at TEXT, edit_diff TEXT, sent_at TEXT,
  pending_since TEXT, reminder_sent_at TEXT, prompt_version TEXT, trace_id TEXT,
  attempts INTEGER DEFAULT 0, lease_until TEXT);
CREATE INDEX IF NOT EXISTS ix_tickets_status ON tickets(status);
CREATE TABLE IF NOT EXISTS outbox(
  id INTEGER PRIMARY KEY, ticket_id INTEGER UNIQUE, chat_id TEXT, text TEXT,
  status TEXT, attempts INTEGER DEFAULT 0, created_at TEXT, sent_at TEXT, error TEXT);
CREATE TABLE IF NOT EXISTS audit_log(
  id INTEGER PRIMARY KEY, ts TEXT, actor TEXT, action TEXT, object TEXT, detail TEXT);
CREATE TABLE IF NOT EXISTS llm_traces(
  trace_id TEXT PRIMARY KEY, ts TEXT, purpose TEXT, prompt_version TEXT, model TEXT,
  prompt_masked TEXT, output_masked TEXT, tokens_in INTEGER, tokens_out INTEGER,
  latency_ms INTEGER, status TEXT, cost_usd REAL);
CREATE TABLE IF NOT EXISTS cache(k TEXT PRIMARY KEY, v TEXT, created_at TEXT);
"""


def now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def connect(path=None) -> sqlite3.Connection:
    con = sqlite3.connect(str(path or config.APP_DB), timeout=30, isolation_level=None)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA busy_timeout=30000")
    return con


@contextmanager
def tx(con: sqlite3.Connection):
    """Short IMMEDIATE transaction: takes the write lock up front, so two
    workers cannot both claim the same ticket."""
    con.execute("BEGIN IMMEDIATE")
    try:
        yield con
        con.execute("COMMIT")
    except Exception:
        con.execute("ROLLBACK")
        raise


def init(con=None):
    con = con or connect()
    con.executescript(SCHEMA)
    return con


def audit(con, actor: str, action: str, obj: str = "", detail=None):
    con.execute("INSERT INTO audit_log(ts,actor,action,object,detail) VALUES(?,?,?,?,?)",
                (now_iso(), actor, action, obj, json.dumps(detail or {}, ensure_ascii=False)))
