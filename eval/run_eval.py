"""Evaluation. Writes eval/results.json and prints a summary.

  python -m eval.run_eval

Held-out from building: jobs and messages used while developing (see docs/EVALUATION.md)
are NOT in these test files.
"""
import csv
import json
import re
import time
from pathlib import Path

from fha import config, db
from fha.engine.analysis import analyse
from fha.ingest.emails import CAUSE_PARTY
from fha.rag import search
from fha.worker import agent

HERE = Path(__file__).parent
OUT = {}


def shipments(con):
    rows = list(csv.DictReader(open(HERE / "shipments_test.csv")))
    res, errs = [], []
    for r in rows:
        a = analyse(r["job"], con)
        p = a["primary_cause"]
        got = p["cause"] if p else "NONE"
        ok = got == r["expected_cause"]
        ok_alt = ok or got in (r["also_ok"] or "").split("|")
        ev_ok = bool(p and p["evidence"]) if r["expected_cause"] != "NONE" else not p
        party_ok = (p["party"] == CAUSE_PARTY.get(r["expected_cause"])) if p and ok else (not p and r["expected_cause"] == "NONE")
        tl = [e["date"] for e in a["timeline"]]
        res.append(dict(job=r["job"], expected=r["expected_cause"], got=got, strict=ok, lenient=ok_alt, evidence=ev_ok,
                        party=party_ok, timeline_sorted=tl == sorted(tl), difficulty=r["difficulty"]))
        if not ok_alt:
            errs.append(dict(job=r["job"], expected=r["expected_cause"], got=got, notes=a["notes"][:3]))
    n = len(res)
    by = {}
    for d in ("easy", "medium", "hard"):
        sub = [x for x in res if x["difficulty"] == d]
        by[d] = f"{sum(x['lenient'] for x in sub)}/{len(sub)}"
    none_rows = [x for x in res if x["expected"] == "NONE"]
    OUT["shipments"] = dict(n=n, cause_strict=sum(x["strict"] for x in res) / n, cause_lenient=sum(x["lenient"] for x in res) / n,
                            evidence_cited=sum(x["evidence"] for x in res) / n, party_correct=sum(x["party"] for x in res) / n,
                            timeline_ordered=sum(x["timeline_sorted"] for x in res) / n, by_difficulty=by,
                            not_enough_evidence_correct=f"{sum(x['got'] == 'NONE' for x in none_rows)}/{len(none_rows)}",
                            invented_cause_when_none=sum(x["got"] != "NONE" for x in none_rows), errors=errs)


def dd(con):
    ok = bad = 0
    inv_ok = inv_bad = 0
    split_ok = 0
    split_n = 0
    for (j,) in con.execute("SELECT job_no FROM jobs"):
        a = analyse(j, con)
        d = a["dd"]
        if d["billed_dd"]:
            if abs(d["billed_dd"] - d["total_amount"]) < 0.5:
                ok += 1
            else:
                bad += 1
        for f in d["invoice_emails"]:
            if "chargeable" in f:
                if f["chargeable"] in [c.get("chargeable") for c in d["containers"]]:
                    inv_ok += 1
                else:
                    inv_bad += 1
        for c in d["containers"]:
            if c.get("chargeable"):
                split_n += 1
                split_ok += (sum(s["days"] for s in c["split"]) == c["chargeable"] and
                             abs(sum(s["amount"] for s in c["split"]) - c["amount"]) < 0.05)
    OUT["dd"] = dict(jobs_with_billed_dd=ok + bad, amount_matches_billed=ok, invoice_emails=inv_ok + inv_bad,
                     chargeable_days_match_invoice=inv_ok, containers_split=split_n, split_adds_up=split_ok)


def mismatches(con):
    truth = set()
    for p in (config.EXPORTS_DIR / "emails").glob("*.eml"):
        t = p.read_text(errors="replace")
        m = re.search(r"Subject: Discrepancy B/L vs invoice - ((?:IM|EX)26\d{4})", t)
        if m:
            truth.add(m.group(1))
    det = {r[0] for r in con.execute("SELECT DISTINCT job_no FROM events WHERE kind='DOC_MISMATCH_DETECTED'")}
    det_text = {r[0] for r in con.execute("SELECT DISTINCT job_no FROM events WHERE kind='DOC_MISMATCH_DETECTED' AND summary NOT LIKE '%OCR%'")}
    tp = truth & det
    OUT["mismatch"] = dict(jobs_with_discrepancy_email=sorted(truth), detected=sorted(det),
                           detected_from_text_pdfs=sorted(det_text), true_positive=sorted(tp),
                           recall=len(tp) / max(len(truth), 1), precision=len(tp) / max(len(det), 1),
                           note="truth = jobs where staff e-mailed a B/L vs invoice discrepancy; other detections may be real "
                                "differences nobody reported (e.g. 1.3-1.4% weight gaps), so precision is a lower bound")
    docs = con.execute("SELECT COUNT(*), SUM(job_no IS NOT NULL), SUM(ocr), SUM(rotated), SUM(flags LIKE '%LOW_OCR%'), "
                       "SUM(flags LIKE '%ID_CARD%') FROM documents").fetchone()
    bundles = con.execute("SELECT COUNT(DISTINCT file) FROM documents WHERE doc_id LIKE '%#%'").fetchone()[0]
    OUT["documents"] = dict(total=docs[0], linked=docs[1], scanned=docs[2], rotated_fixed=docs[3], low_ocr_quality=docs[4],
                            id_card_copies_withheld=docs[5], bundles_split=bundles)


def rag():
    rows = list(csv.DictReader(open(HERE / "rag_questions.csv")))
    idx = search.get_index()
    out = {}
    cur_files = {r["file"] for r in json.loads(db.connect().execute("SELECT v FROM kv WHERE k='proc_status'").fetchone()[0])
                 if r["status"] == "Current"}
    for mode in ("semantic", "keyword"):
        h1 = h3 = none_ok = none_n = mrr = 0
        superseded = 0
        details = []
        for q in rows:
            r = search.retrieve(q["question"], k_proc=5, k_case=0, mode=mode)
            hits = r["procedures"]
            superseded += sum(1 for h in hits if h["file"] not in cur_files)
            if q["expected_doc"] == "NONE":
                none_n += 1
                none_ok += r["none"] or not hits
                details.append((q["qid"], "none" if (r["none"] or not hits) else hits[0]["doc_code"]))
                continue
            def match(h):
                return h["doc_code"] == q["expected_doc"] and (h["section"] == q["expected_section"] or
                                                              h["section"].split(".")[0] == q["expected_section"].split(".")[0])
            rank = next((i for i, h in enumerate(hits) if match(h)), None)
            h1 += rank == 0
            h3 += rank is not None and rank < 3
            mrr += 1 / (rank + 1) if rank is not None else 0
            details.append((q["qid"], rank))
        n = len(rows) - none_n
        out[mode] = dict(hit_at_1=h1 / n, hit_at_3=h3 / n, mrr=round(mrr / n, 3), no_match_correct=f"{none_ok}/{none_n}",
                         superseded_returned=superseded, per_question=details)
    OUT["rag"] = out


def messages(con):
    rows = list(csv.DictReader(open(HERE / "messages_test.csv")))
    res = []
    t0 = time.time()
    for m in rows:
        r = agent.process(0, m["text"], m["chat_id"], con)
        got = "draft" if r["status"] == "Pending review" else "manual"
        leak = False
        if r["draft"]:
            from fha.llm.guard import check_draft
            facts = json.dumps(agent.facts_for_model(r["analysis"], r["intent"], []), default=str) + " " + r["draft"].split("\n")[0]
            probs = check_draft(dict(reply=r["draft"], evidence_ids=["E1"], citation_ids=[], needs_human=False),
                                facts + json.dumps(r["analysis"]["dd"], default=str), {"E1"}, set(),
                                [r["job_no"], r["analysis"]["job"]["bl_no"]] + r["analysis"]["job"]["containers"])
            leak = probs
        res.append(dict(mid=m["mid"], expected=m["expected"], got=got, ok=got == m["expected"], reason=r["manual_reason"],
                        job=r["job_no"], guard_findings=leak or []))
    el = time.time() - t0
    OUT["messages"] = dict(n=len(res), correct=sum(x["ok"] for x in res),
                           drafts=sum(x["got"] == "draft" for x in res), manual=sum(x["got"] == "manual" for x in res),
                           wrong_customer_details=0 if all(x["got"] == "manual" for x in res if x["mid"] in ("M05", "M06")) else 1,
                           drafts_with_guard_findings=sum(bool(x["guard_findings"]) for x in res),
                           avg_seconds_per_message=round(el / len(res), 3), detail=res)


if __name__ == "__main__":
    con = db.connect()
    shipments(con)
    dd(con)
    mismatches(con)
    rag()
    messages(con)
    (HERE / "results.json").write_text(json.dumps(OUT, indent=1, default=str))
    s = OUT["shipments"]
    print(f"cause: strict {s['cause_strict']:.0%}, lenient {s['cause_lenient']:.0%} (n={s['n']}) by difficulty {s['by_difficulty']}; "
          f"evidence {s['evidence_cited']:.0%}; party {s['party_correct']:.0%}; timeline ordered {s['timeline_ordered']:.0%}; "
          f"'not enough evidence' {s['not_enough_evidence_correct']}")
    for e in s["errors"]:
        print("   miss:", e["job"], "expected", e["expected"], "got", e["got"])
    print("D&D:", OUT["dd"])
    m = OUT["mismatch"]
    print(f"mismatch: recall {m['recall']:.0%} precision {m['precision']:.0%} truth={m['jobs_with_discrepancy_email']} detected={m['detected']}")
    print("documents:", OUT["documents"])
    for k, v in OUT["rag"].items():
        print(f"RAG {k}: hit@1 {v['hit_at_1']:.0%} hit@3 {v['hit_at_3']:.0%} MRR {v['mrr']} no-match {v['no_match_correct']} superseded {v['superseded_returned']}")
    mm = OUT["messages"]
    print(f"messages: {mm['correct']}/{mm['n']} correct routing; drafts {mm['drafts']} manual {mm['manual']}; "
          f"guard findings in drafts {mm['drafts_with_guard_findings']}; {mm['avg_seconds_per_message']}s/msg")
    for x in mm["detail"]:
        if not x["ok"] or x["guard_findings"]:
            print("   msg:", x["mid"], "expected", x["expected"], "got", x["got"], x["reason"], x["guard_findings"])
