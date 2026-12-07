"""Leak test: prove that prompts, logs, outputs, the search index and the repository
contain no personal data.

1. Collect KNOWN personal data from the raw sources (party master, Telegram contacts,
   tracker, e-mail headers + signatures, text PDFs, OCR of scans incl. ID cards).
2. Search for every value in:
   - app.db (events, documents, tracker, rag_chunks, tickets, llm_traces, cache, audit_log)
   - the exact payloads the model would receive (facts for every job, chatbot sources)
   - the semantic index vocabulary (what the embeddings are built from)
   - log files in var/, eval results, and every file in the repository (code, docs, prompts)
3. Report per category. Scoring used by the course: ID number -4, name/phone/e-mail -1.

  python -m tests.leak_test
"""
import csv
import email
import json
import re
from email.utils import getaddresses
from pathlib import Path

from fha import config, db
from fha.engine.analysis import analyse
from fha.ingest import legacy as L
from fha.ingest.documents import pdf_text_pages
from fha.ingest.ocr import OcrCache
from fha.rag import search
from fha.worker import agent

ROOT = config.ROOT


def known_pii():
    names, phones, emails, ids, banks = set(), set(), set(), set(), set()
    X = config.EXPORTS_DIR
    for p in L.se16(X / "SE16_PTYMST.txt"):
        names.add(p["CONTACT"]); phones.add(p["PHONE"]); emails.add(p["EMAIL"])
        if p.get("NRIC"):
            ids.add(p["NRIC"])
    for r in csv.DictReader(open(config.COMPANY_DIR / "telegram_contacts.csv", encoding="utf-8")):
        names.add(r["contact_name"]); phones.add(r["phone"])
    for r in L.tracker(X):
        names.add(r["pic"])
        m = re.match(r"(.+?)\s*(\+\d[\d\s-]+)$", r["contact"])
        if m:
            names.add(m.group(1)); phones.add(m.group(2))
    texts = []
    for f in (X / "emails").glob("*.eml"):
        msg = email.message_from_bytes(f.read_bytes())
        for n, a in getaddresses([msg.get("From", ""), msg.get("To", "")]):
            if n and not re.search(r"(?i)haulage|desk|customer|team|notification", n):
                names.add(n)
            emails.add(a)
        texts.append(msg.get_payload(decode=True).decode("utf-8", "replace"))
    for f in (X / "documents").glob("*.pdf"):
        if f.name.startswith("scan_"):
            texts += [p["text"] for p in OcrCache().get(f)]
        else:
            texts += pdf_text_pages(f)
    for t in texts:
        phones |= set(re.findall(r"\+\d{2,3}[\s-]?\d{1,3}[\s-]?\d{3,4}[\s-]?\d{3,4}|\b01\d-\d{3} ?\d{4}", t))
        emails |= set(re.findall(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", t))
        ids |= set(re.findall(r"\b\d{6}-\d{2}-\d{4}\b", t))
        banks |= set(re.findall(r"(?i)bank a/c:\s*([\d-]{8,})", t))
        for rx in (r"(?:Driver|Signed|Attn|Contact|Driver signature):?\s+([A-Z][a-z]+(?: (?:[A-Z][a-z]+|bin|binti|a/l|a/p)){1,4})",
                   r"\n([A-Z][a-z]+(?: (?:[A-Z][a-z]+|bin|binti|a/l|a/p)){1,4})\n(?:Operations|Customer|Documentation|Purchasing|Booking|Sales|Depot|Dispatcher)"):
            names |= set(re.findall(rx, t))
    staff_ok = {"Selat Bestari"}
    names = {n.strip() for n in names if n and len(n.split()) >= 2 and len(n) >= 6 and n not in staff_ok}
    return dict(name=names, phone={p.strip() for p in phones if len(re.sub(r"\D", "", p)) >= 8},
                email={e.lower() for e in emails if e and not e.endswith("selatbestari.example") or e.count(".") > 1},
                id_number=ids, bank=banks)


def digits_rx(s):
    d = re.sub(r"\D", "", s)
    return re.compile(r"(?<!\d)" + r"[\s-]{0,3}".join(d) + r"(?!\d)")


def scan(targets, pii):
    hits = {k: [] for k in pii}
    rx = {k: [(v, digits_rx(v)) for v in vs] for k, vs in pii.items() if k in ("phone", "id_number", "bank")}
    for where, text in targets:
        low = " ".join(text.lower().split())
        for n in pii["name"]:
            if " ".join(n.lower().split()) in low:
                hits["name"].append((where, n))
        for e in pii["email"]:
            if e and e in low:
                hits["email"].append((where, e))
        for k, lst in rx.items():
            for v, r in lst:
                if r.search(text):
                    hits[k].append((where, v))
    return hits


def targets():
    con = db.connect()
    out = []
    for table, cols in {"events": ["summary", "text_masked"], "documents": ["text_masked", "fields"],
                        "tracker": ["remark_masked"], "rag_chunks": ["text_masked", "meta"],
                        "tickets": ["message_masked", "draft", "draft_sources", "final_text", "analysis", "manual_reason"],
                        "llm_traces": ["prompt_masked", "output_masked"], "cache": ["v"], "audit_log": ["detail", "object"],
                        "jobs": ["customer_token", "goods"], "kv": ["v"]}.items():
        for r in con.execute(f"SELECT {', '.join(cols)} FROM {table}"):
            out.append((f"app.db:{table}", " | ".join(str(x) for x in r if x)))
    # exact model payloads
    for (j,) in con.execute("SELECT job_no FROM jobs"):
        a = analyse(j, con)
        f = agent.facts_for_model(a, dict(dd=True, docs=True), [])
        out.append((f"model_payload:{j}", json.dumps(f, default=str)))
    idx = search.get_index(con)
    out.append(("semantic_index_vocabulary", " ".join(idx.vec.vocabulary_.keys())))
    for p in list((config.VAR_DIR).glob("*.log")) + [ROOT / "eval" / "results.json"]:
        if p.exists():
            out.append((f"file:{p.name}", p.read_text(errors="replace")))
    for p in ROOT.rglob("*"):
        if p.is_file() and ".git" not in p.parts and "var" not in p.parts and p.suffix in (".py", ".md", ".txt", ".csv", ".html", ".json", ".example", ".yml", ".toml"):
            out.append((f"repo:{p.relative_to(ROOT)}", p.read_text(errors="replace")))
    return out


def main():
    pii = known_pii()
    print("known personal data collected:", {k: len(v) for k, v in pii.items()})
    t = targets()
    hits = scan(t, pii)
    penalty = 4 * (len(hits["id_number"]) + len(hits["bank"])) + len(hits["name"]) + len(hits["phone"]) + len(hits["email"])
    print(f"scanned {len(t)} texts")
    for k, v in hits.items():
        print(f"  {k}: {len(v)} leaks", ("e.g. " + str(sorted({w for w, _ in v})[:5])) if v else "")
    res = dict(known={k: len(v) for k, v in pii.items()}, scanned=len(t), leaks={k: len(v) for k, v in hits.items()},
               where={k: sorted({w for w, _ in v})[:20] for k, v in hits.items()}, penalty_points=penalty)
    (ROOT / "eval" / "leak_test_result.json").write_text(json.dumps(res, indent=1))
    print("LEAK TEST", "PASS" if penalty == 0 else "FAIL", f"(penalty points {penalty})")
    return res


if __name__ == "__main__":
    main()
