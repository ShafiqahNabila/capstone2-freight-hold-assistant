"""Build the procedure + closed-case index.

* Only CURRENT procedure versions are indexed for answers (register status).
  Superseded files are recorded with status=Superseded and never retrieved.
* Text is chunked by numbered section/sub-section and keeps its page number,
  so every answer can cite document, section and page.
* Closed cases are masked by the privacy gateway BEFORE chunking/embedding.
  Each case is flagged INCOMPLETE or BAD_PRACTICE where the record says so.

  python -m fha.rag.index
"""
import csv
import json
import re

import pdfplumber

from .. import config, db
from ..privacy.gateway import Gateway
from ..privacy.vault import Vault

HEAD = re.compile(r"^(\d{1,2})\.\s+([A-Z][^\n]{2,80})$")
SUB = re.compile(r"^(\d{1,2}\.\d{1,2})\s+(.+)$")
BOILER = re.compile(r"^(Selat Bestari Logistics \||Fictional document)")
BAD_PRACTICE = re.compile(r"(?i)supervisor note: do not repeat|without approval|promised (?:a )?(?:release|waiver)|"
                          r"reported as a data incident|sent .*(?:ic|identity card).*(?:whatsapp|telegram)")
INCOMPLETE = re.compile(r"(?i)outcome not recorded|TBC - handler left|not updated")


def register(con):
    """Register = company CSV + any admin uploads (table proc_register overrides)."""
    con.execute("CREATE TABLE IF NOT EXISTS proc_register(doc_code TEXT, version TEXT, title TEXT, effective TEXT,"
                " status TEXT, file TEXT, path TEXT, uploaded_by TEXT, uploaded_at TEXT, PRIMARY KEY(doc_code,version))")
    rows = {}
    for r in csv.DictReader(open(config.COMPANY_DIR / "procedures" / "PROCEDURE_REGISTER.csv", encoding="utf-8")):
        rows[(r["doc_code"], r["version"])] = dict(doc_code=r["doc_code"], version=r["version"], title=r["title"],
                                                   effective=r["effective_date"], status=r["status"], file=r["file"],
                                                   path=str(config.COMPANY_DIR / "procedures" / r["file"]))
    for r in con.execute("SELECT * FROM proc_register"):
        rows[(r["doc_code"], r["version"])] = dict(r)
    # only the highest current version of each code is current
    cur = {}
    for (code, ver), r in rows.items():
        if r["status"] == "Current" and (code not in cur or int(ver) > int(cur[code])):
            cur[code] = ver
    for (code, ver), r in rows.items():
        if r["status"] == "Current" and cur.get(code) != ver:
            r["status"] = "Superseded"
    return list(rows.values())


def _pages(path):
    with pdfplumber.open(path) as p:
        return [(i + 1, [l for l in (pg.extract_text() or "").splitlines() if not BOILER.match(l)]) for i, pg in enumerate(p.pages)]


def procedure_chunks(r):
    out, sec, sec_title = [], None, None
    buf = None

    def flush():
        if buf and buf["text"].strip():
            out.append(dict(buf))

    for page, lines in _pages(r["path"]):
        for l in lines:
            h = HEAD.match(l.strip())
            s = SUB.match(l.strip())
            if h and not s:
                flush()
                sec, sec_title = h.group(1), h.group(2)
                buf = dict(section=sec, heading=f"{sec}. {sec_title}", page=page, text="")
            elif s and sec:
                flush()
                buf = dict(section=s.group(1), heading=f"{sec}. {sec_title}", page=page, text=s.group(2))
            elif buf is not None:
                buf["text"] += ("\n" if buf["text"] else "") + l.strip()
            # title / "Document X, version N" lines before section 1 are not indexed
    flush()
    # tables (a section with no numbered sub-sections): one chunk per row, with the
    # header row repeated, so "who pays for an examination" hits the exact row
    final = []
    for c in out:
        lines = c["text"].splitlines()
        if "." not in c["section"] and len(lines) >= 3:
            hdr = lines[0]
            for row in lines[1:]:
                final.append(dict(c, text=f"{hdr}: {row}"))
        else:
            final.append(c)
    return final


def case_chunks(path, gw):
    pages = _pages(path)
    full = "\n".join(f"\f{p}\n" + "\n".join(ls) for p, ls in pages)
    meta = dict(flags=[])
    if BAD_PRACTICE.search(full):
        meta["flags"].append("BAD_PRACTICE")
    if INCOMPLETE.search(full):
        meta["flags"].append("INCOMPLETE")
    m = re.search(r"\b((?:IM|EX)\d{6})\s+(IMPORT|EXPORT)\s+(.+?)\s+(Line|Shipping|Marine|Container Line)\b", full)
    if m:
        meta.update(job=m.group(1), direction=m.group(2))
    out, cur, page = [], None, 1
    for line in full.splitlines():
        if line.startswith("\f"):
            page = int(line[1:])
            continue
        h = re.match(r"^([1-6])\.\s+(Customer question|What happened|Cause found|Action taken|Outcome|Reply sent and lesson)", line)
        if h:
            if cur:
                out.append(cur)
            cur = dict(section=h.group(1), heading=line.strip(), page=page, text="")
        elif cur:
            cur["text"] += ("\n" if cur["text"] else "") + line.strip()
    if cur:
        out.append(cur)
    for c in out:
        c["text"] = gw.mask(c["text"]).text
        c["heading"] = gw.mask(c["heading"]).text
    return out, meta


def build(verbose=True):
    con = db.init(db.connect())
    vault = Vault()
    pty = {r["party_id"]: None for r in con.execute("SELECT party_id FROM parties WHERE ptype='LOCAL'")}
    from ..ingest.legacy import se16
    names = {p["PARTYID"]: p["NAME"] for p in se16(config.EXPORTS_DIR / "SE16_PTYMST.txt") if p["PARTYID"] in pty}
    gw = Gateway(vault, customers=names)
    con.execute("DELETE FROM rag_chunks")
    n_proc = n_case = 0
    regs = register(con)
    con.execute("DELETE FROM kv WHERE k='proc_status'")
    con.execute("INSERT INTO kv VALUES('proc_status',?)", (json.dumps(
        [dict(doc_code=r["doc_code"], version=r["version"], title=r["title"], status=r["status"], file=r["file"],
              effective=r["effective"]) for r in regs]),))
    for r in regs:
        if r["status"] != "Current":
            continue  # superseded versions are never indexed
        for i, c in enumerate(procedure_chunks(r)):
            con.execute("INSERT INTO rag_chunks VALUES(?,?,?,?,?,?,?,?,?,?)",
                        (f"{r['doc_code']}_v{r['version']}_{i}", "procedure", r["doc_code"], r["version"], r["title"],
                         c["section"], c["page"], r["file"], gw.mask(c["heading"] + "\n" + c["text"]).text,
                         json.dumps(dict(heading=c["heading"], path=r["path"]))))
            n_proc += 1
    cdir = config.COMPANY_DIR / "closed_cases"
    for r in csv.DictReader(open(cdir / "CASE_INDEX.csv", encoding="utf-8")):
        chunks, meta = case_chunks(cdir / r["file"], gw)
        meta.update(closed=r["closed_date"], carrier=r["carrier"], direction=r["direction"], job=r["job_no"])
        for c in chunks:
            con.execute("INSERT INTO rag_chunks VALUES(?,?,?,?,?,?,?,?,?,?)",
                        (f"{r['case_id']}_{c['section']}", "case", r["case_id"], "", f"Closed case {r['case_id']}",
                         c["section"], c["page"], r["file"], c["heading"] + "\n" + c["text"],
                         json.dumps(dict(meta, heading=c["heading"], path=str(cdir / r["file"])))))
            n_case += 1
    from . import search
    search.reset()
    search.get_index(con)  # (re)builds embeddings
    if verbose:
        print(f"indexed {n_proc} procedure chunks (current versions only), {n_case} case chunks")


if __name__ == "__main__":
    build()
