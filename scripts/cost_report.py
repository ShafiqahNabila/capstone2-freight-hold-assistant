"""Measured cost from llm_traces (run after a demo with a real model key).

  python -m scripts.cost_report
"""
from fha import config, db

con = db.connect()
rows = con.execute("SELECT purpose, status, COUNT(*) n, AVG(tokens_in) ti, AVG(tokens_out) tout, SUM(cost_usd) c, "
                   "AVG(latency_ms) ms FROM llm_traces GROUP BY purpose, status").fetchall()
print(f"model {config.LLM_MODEL}  price in/out per 1M: ${config.LLM_PRICE_IN_PER_M} / ${config.LLM_PRICE_OUT_PER_M}")
for r in rows:
    per = (r["c"] or 0) / r["n"] if r["n"] else 0
    print(f"{r['purpose']:<14} {r['status']:<16} calls={r['n']:<4} avg_in={r['ti'] or 0:.0f} avg_out={r['tout'] or 0:.0f} "
          f"cost/call=${per:.6f} total=${r['c'] or 0:.4f} avg_latency={r['ms'] or 0:.0f}ms")
