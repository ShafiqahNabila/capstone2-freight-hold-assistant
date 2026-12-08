"""AI-harness checks against the fake model in tests/mock_services:
good output accepted & traced; hallucinating output rejected by the guard and replaced
by the template; slow / down model -> timeout -> template; privacy block before any call.

  python -m tests.test_harness
"""
import os
import time

os.environ.update(LLM_PROVIDER="openai_compatible", LLM_BASE_URL="http://127.0.0.1:8099/v1", LLM_API_KEY="test",
                  LLM_TIMEOUT_S="3", LLM_MAX_RETRIES="1")
import requests  # noqa: E402

from fha import db  # noqa: E402
from fha.llm import client  # noqa: E402
from fha.privacy.gateway import PrivacyViolation  # noqa: E402
from fha.worker import agent  # noqa: E402

R = []


def check(n, c, d=""):
    R.append(c)
    print(("PASS " if c else "FAIL ") + n + ("" if c else f" [{d}]"))


def mode(m):
    requests.post("http://127.0.0.1:8099/llm_mode", json={"mode": m})
    client._breaker.update(fails=0, open_until=0)


def run(msg="IM260097 is stuck. What do we need to do now?", chat="700100740"):
    con = db.connect()
    con.execute("DELETE FROM cache")
    return agent.process(0, msg, chat, con)


def main():
    con = db.connect()
    mode("ok")
    r = run()
    t = con.execute("SELECT * FROM llm_traces WHERE trace_id=?", (r["trace_id"],)).fetchone()
    check("good model output accepted", r["status"] == "Pending review" and "template" not in (r["prompt_version"] or ""), r.get("prompt_version"))
    check("trace stored with prompt version and tokens", t and t["prompt_version"].startswith("draft_reply_v1#") and t["tokens_in"] > 0)
    mode("bad")
    r = run()
    check("hallucinated / promising output rejected -> template", "template" in r["prompt_version"] and "9,999" not in r["draft"])
    mode("down")
    t0 = time.time()
    r = run()
    check("model down -> template draft, still useful", r["status"] == "Pending review" and "template" in r["prompt_version"])
    check("fallback is quick", time.time() - t0 < 15, time.time() - t0)
    mode("slow")
    t0 = time.time()
    r = run()
    check("slow model -> timeout -> template", "template" in r["prompt_version"] and time.time() - t0 < 20, time.time() - t0)
    mode("strict")
    client._compat["reasoning_params"] = False
    r = run()
    check("reasoning model (rejects max_tokens/temperature) -> adapts, model draft used",
          r["status"] == "Pending review" and "template" not in (r["prompt_version"] or ""), r.get("prompt_version"))
    mode("ok")
    try:
        client.chat_json("sys", "call me on +60 19-876 5432", "test", "t1")
        check("privacy block before model call", False)
    except PrivacyViolation:
        check("privacy block before model call", True)
    blocked = con.execute("SELECT COUNT(*) FROM llm_traces WHERE status='blocked_privacy'").fetchone()[0]
    check("blocked call is traced without the data", blocked >= 1 and not con.execute(
        "SELECT 1 FROM llm_traces WHERE status='blocked_privacy' AND (output_masked LIKE '%876 5432%' OR prompt_masked LIKE '%876 5432%')").fetchone())
    r1 = run()
    r2 = agent.process(0, "IM260097 is stuck. What do we need to do now?", "700100740", con)
    t2 = con.execute("SELECT status FROM llm_traces WHERE trace_id=?", (r2["trace_id"],)).fetchone()
    check("repeated question served from cache", t2 and t2["status"] == "cache_hit")
    print(f"\n{sum(R)}/{len(R)} harness checks passed")


if __name__ == "__main__":
    main()
