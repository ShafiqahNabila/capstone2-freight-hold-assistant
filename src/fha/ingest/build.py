"""Build the masked operational store (app.db) from the raw exports.

  python -m fha.ingest.build

Raw zone  : the course folder (exports/, company_files/) + encrypted OCR cache. Local only.
Vault     : var/vault.db, encrypted real values behind tokens.
Masked zone: var/app.db. Everything in it went through the privacy gateway.
"""
import csv
import json
import re
from collections import defaultdict

from .. import config, db
from ..privacy.gateway import Gateway
from ..privacy.vault import Vault
from . import documents as D
from . import emails as E
from . import legacy as L
from .ocr import OcrCache

# Tracker remarks: short mixed English/Malay notes -> cause codes
REMARK_RULES = [
    ("VALUATION_QUERY", r"value low|valuation|customs asking proof"),
    ("HS_QUERY", r"k1 query \(hs\)|hs code|tariff code|classification"),
    ("CUSTOMS_EXAM", r"exam|periksa|inspection"),
    ("DUTY_UNPAID", r"duty|cukai"),
    ("IMPORT_PERMIT", r"permit|lesen import|agency want|\boga\b|approval pending|kelulusan"),
    ("EXPORT_PERMIT", r"lesen eksport|export licen"),
    ("DOC_MISMATCH", r"amend|mismatch|discrepan|tak sama"),
    ("DO_HOLD_FREIGHT", r"freight unpaid|obl|original b/l|d/o hold"),
    ("CONSIGNEE_NOT_READY", r"gudang|warehouse full|cnee not ready"),
    ("HAULIER_SHORTAGE", r"trailer|haulier|lori"),
    ("PORT_CONGESTION", r"congest|sesak"),
    ("VGM_MISSING", r"vgm"),
    ("K2_QUERY", r"k2 query"),
    ("ROLLED", r"roll"),
    ("EMPTY_SHORTAGE", r"no empty|empty short"),
    ("MISSED_CUTOFF_DOCS", r"cut-?off|late doc"),
]


def classify_remark(r: str):
    low = (r or "").lower()
    for code, rx in REMARK_RULES:
        if re.search(rx, low):
            return code
    return None


def _first(s):
    w = re.findall(r"[A-Za-z]{3,}", s or "")
    return w[0].lower() if w else None


def _by_parties(d, J, locals_):
    """Fallback link for scanned invoices/packing lists without B/L or containers:
    the (customer, overseas counterparty) pair from the shipment advice e-mail,
    picking the job whose ETA is closest after the document date."""
    f = d["fields"]
    a, b = _first(f.get("consignee")), _first(f.get("seller") or f.get("shipper"))
    local_first = {_first(n) for n in locals_.values()}
    local, other = (a, b) if a in local_first else (b, a) if b in local_first else (None, a or b)
    if not (local or other):
        return None
    dm = re.search(r"(\d{2})/(\d{2})/(2026)", d["masked"])
    ddate = f"{dm.group(3)}-{dm.group(2)}-{dm.group(1)}" if dm else None
    if not local and not ddate:
        return None
    c = [jn for jn, j in J.items()
         if (not local or _first(locals_.get(j["party_id"], "")) == local)
         and (not other or _first(j.get("counterparty")) == other)]
    if not c:
        return None
    if ddate:
        after = [jn for jn in c if (J[jn]["eta"] or "") >= ddate]
        c = sorted(after or c, key=lambda jn: J[jn]["eta"] or "")
    return c[0] if (len(c) == 1 or ddate) else None


def main(verbose=True):
    con = db.init(db.connect())
    for t in ("jobs", "containers", "charges", "customs", "permits", "events", "documents", "tracker"):
        con.execute(f"DELETE FROM {t}")
    vault = Vault()
    X = config.EXPORTS_DIR

    # ---------------- 1. raw reads ----------------
    jobs = L.jobs(X)
    cntrs = L.containers(X)
    chg = L.charges(X)
    pty = L.se16(X / "SE16_PTYMST.txt")
    cus = L.se16(X / "SE16_CUSREF.txt")
    prm = L.se16(X / "SE16_PRMMST.txt")
    trk = L.tracker(X)
    mails = [E.parse(p) for p in sorted((X / "emails").glob("*.eml"))]
    tg = list(csv.DictReader(open(config.COMPANY_DIR / "telegram_contacts.csv", encoding="utf-8")))

    # ---------------- 2. lexicon of personal names (encrypted) ----------------
    for p in pty:
        vault.add_lexicon("person", p.get("CONTACT", ""))
    for r in tg:
        vault.add_lexicon("person", r["contact_name"])
    for r in trk:
        vault.add_lexicon("person", r["pic"])
        vault.add_lexicon("person", re.sub(r"\+?\d[\d\s-]{7,}", "", r["contact"]).strip())
    for m in mails:
        for name, _ in [(m["from_name"], m["from_addr"])] + m["to"]:
            if name and not re.search(r"(?i)haulage|desk|customer|team|notification", name):
                vault.add_lexicon("person", name)
    locals_ = {p["PARTYID"]: p["NAME"] for p in pty if p.get("PTYPE") == "LOCAL"}
    gw = Gateway(vault, customers=locals_)
    M = lambda s: gw.mask(s).text

    customer_domains = {p["EMAIL"].split("@")[-1].lower() for p in pty if p.get("PTYPE") == "LOCAL" and "@" in p.get("EMAIL", "")}
    supplier_domains = {p["EMAIL"].split("@")[-1].lower() for p in pty if p.get("PTYPE") != "LOCAL" and "@" in p.get("EMAIL", "")}

    # ---------------- 3. structured tables ----------------
    job_by_bl, job_by_cntr = {}, {}
    J = {}
    for j in jobs:
        pid = gw.company_from_prefix(j["customer_trunc"])
        J[j["job_no"]] = dict(j, party_id=pid, voyage=None, terminal=None, goods=None)
        job_by_bl[j["bl_no"]] = j["job_no"]
    for c in cntrs:
        if c["cntr"]:
            job_by_cntr[c["cntr"]] = c["job_no"]
    for c in cus:
        if c["JOBNO"] in J:
            J[c["JOBNO"]]["hs_code"] = c["HSCODE"]

    # ---------------- 4. e-mails -> linked, masked events ----------------
    events = []
    unlinked = 0

    def link(text, subject):
        r = E.refs_in(subject + "\n" + text)
        via_c = {job_by_cntr[c] for c in r["cntrs"] if c in job_by_cntr}
        via_b = {job_by_bl[b] for b in r["bls"] if b in job_by_bl}
        via_j = {j for j in r["jobs"] if j in J}
        strong = via_c | via_b
        conflict = None
        if strong:
            jobs_ = strong
            method = "container" if via_c else "bl"
            if via_j and not via_j <= strong:
                conflict = f"job number in text ({', '.join(sorted(via_j))}) does not match {method} ({', '.join(sorted(strong))}); linked by {method}"
        elif via_j:
            jobs_, method = via_j, "job_no"
            vs = {v for v, _ in r["vv"]} | set(re.findall(r"Vessel ([A-Z]+ [A-Z]+)", text))
            other = [v for v in vs if all(J[x]["vessel"] != v for x in via_j)]
            if other:
                conflict = (f"e-mail names vessel {', '.join(other)} but job {', '.join(sorted(via_j))} is on "
                            f"{', '.join(sorted({J[x]['vessel'] for x in via_j}))}: reference may be wrong")
        else:
            jobs_, method = set(), None
            for v, n in r["vv"]:
                for jn, j in J.items():
                    if j["vessel"] == v and j.get("voyage") == n and j["party_id"] and \
                            locals_.get(j["party_id"], "#").lower()[:12] in subject.lower():
                        jobs_.add(jn)
                        method = "vessel_voyage+customer"
        return jobs_, method, conflict, r

    advisories = []
    for m in mails:
        kind, cause = E.classify(m["subject"], m["body"])
        if kind == "NOISE":
            continue
        role = E.sender_role(m["from_addr"], customer_domains, supplier_domains)
        jobs_, method, conflict, r = link(m["body"], m["subject"])
        if cause in ("PORT_CONGESTION", "VESSEL_DELAY") and not jobs_:
            advisories.append((m, cause, r))
            continue
        if not jobs_:
            unlinked += 1
            continue
        dates = E.dates_in(m["body"], int(m["date"][:4]))
        facts = E.dd_invoice_facts(m["body"]) if (kind, cause) == ("INFO", None) or "D&D invoice" in m["subject"] else {}
        for jn in jobs_:
            j = J[jn]
            # enrich voyage/terminal/goods from shipment advice & pre-alerts
            mv = re.search(r"Vessel ([A-Z]+ [A-Z]+) V?\.?(\d{2}[NSEW])", m["body"])
            if mv and mv.group(1) == j["vessel"] and not j["voyage"]:
                j["voyage"] = mv.group(2)
            mt = re.search(r"\((Westports[^)]*\)|Northport[^)]*\))", m["body"])
            if mt and not j["terminal"]:
                j["terminal"] = "WPT" if "Westports" in mt.group(1) else "NPT"
            mcp = re.search(r"(?:Shipper|Buyer): ([^.]+(?:\.,? Ltd)?)\.", m["body"])
            if mcp and method != "job_no":
                j.setdefault("counterparty", mcp.group(1).strip())
            mg = re.search(r"(?:import|export) shipment: ([^,]+),", m["body"])
            if mg and not j["goods"] and method != "job_no":
                j["goods"] = mg.group(1)
            events.append(dict(job_no=jn, ts=m["ts"], source_type="email", source_ref=m["file"],
                               kind=(cause or (kind if kind != "INFO" else None) or "OTHER") if kind != "INFO" else cause or "INFO",
                               cause=cause if kind == "CAUSE" else None, party=E.CAUSE_PARTY.get(cause),
                               summary=f"[{role}] " + M(m["subject"]), text_masked=M(m["body"])[:1500],
                               link_method=method, conflict=conflict,
                               start_dt=m["date"], end_dt=json.dumps({"dates": dates, "facts": facts, "role": role})))
            if kind == "INFO":
                events[-1]["kind"] = E.classify(m["subject"], m["body"])[1] or "INFO"

    # advisories (vessel delay by vessel+voyage, congestion by terminal and date)
    for m, cause, r in advisories:
        role = E.sender_role(m["from_addr"], customer_domains, supplier_domains)
        for jn, j in J.items():
            hit = None
            if cause == "VESSEL_DELAY":
                for v, n in r["vv"]:
                    if j["vessel"] == v and j["voyage"] == n:
                        hit = "vessel_voyage"
            else:
                term = "NPT" if "northport" in (m["subject"] + m["body"]).lower() else "WPT"
                disch = [c["disch"] for c in cntrs if c["job_no"] == jn and c["disch"]]
                gout = [c["gate_out"] for c in cntrs if c["job_no"] == jn and c["gate_out"]]
                if j["direction"] == "IMPORT" and j["terminal"] == term and disch and min(disch) <= m["date"] and \
                        (not gout or max(gout) > m["date"]):
                    hit = "terminal+date (advisory)"
            if hit:
                nd = re.search(r"up to (\d+) days", m["body"])
                events.append(dict(job_no=jn, ts=m["ts"], source_type="email", source_ref=m["file"], kind=cause,
                                   cause=cause, party=E.CAUSE_PARTY[cause], summary=f"[{role}] " + M(m["subject"]),
                                   text_masked=M(m["body"])[:1500], link_method=hit, conflict=None, start_dt=m["date"],
                                   end_dt=json.dumps({"dates": E.dates_in(m["body"], 2026), "facts": {"delay_days": int(nd.group(1)) if nd else None}, "role": role})))

    # ---------------- 5. tracker remarks ----------------
    for r in trk:
        if r["job_no"] not in J:
            continue
        rem = M(r["remark"])
        con.execute("INSERT INTO tracker VALUES(?,?,?,?,?,?)", (r["job_no"], r["sheet"], r["row"], r["status"], rem, r["eta"]))
        cause = classify_remark(r["remark"])
        if J[r["job_no"]]["direction"] == "EXPORT":
            cause = {"IMPORT_PERMIT": "EXPORT_PERMIT", "HS_QUERY": "K2_QUERY", "VALUATION_QUERY": "K2_QUERY"}.get(cause, cause)
        if r["remark"]:
            events.append(dict(job_no=r["job_no"], ts=None, source_type="tracker", source_ref=f"Ops_Tracker.xlsx!{r['sheet']} row {r['row']}",
                               kind=cause or "REMARK", cause=cause, party=E.CAUSE_PARTY.get(cause), summary=f"Tracker remark: {rem}",
                               text_masked=f"status={r['status']}; remark={rem}", link_method="job_no", conflict=None,
                               start_dt=None, end_dt=None))

    # ---------------- 6. SE16 customs/permit records ----------------
    for c in cus:
        con.execute("INSERT OR REPLACE INTO customs VALUES(?,?,?,?,?,?,?,?,?)",
                    (c["JOBNO"], c["FORMTYPE"], c["FORMNO"], c["SUBMITDT"], c["CUSSTATUS"], c.get("APPRDT") or None,
                     c["HSCODE"], float(c["CIFMYR"] or 0), float(c["DUTYMYR"] or 0)))
    for p in prm:
        con.execute("INSERT INTO permits VALUES(?,?,?,?,?,?)", (p["JOBNO"], p["PRMTYPE"], p["PRMNO"], p["APPLDT"], p.get("APPRDT") or None, p["STATUS"]))

    # ---------------- 7. documents ----------------
    permit_job = {p["PRMNO"]: p["JOBNO"] for p in prm}
    ocr = OcrCache()
    doc_rows = []
    for pdf in sorted((X / "documents").glob("*.pdf")):
        is_scan = pdf.name.startswith("scan_")
        if is_scan:
            pages = ocr.get(pdf)
            ptexts = [(p["page"], p["text"]) for p in pages]
            rot = {p["page"]: p["rotate"] for p in pages}
        else:
            ptexts = list(enumerate(D.pdf_text_pages(pdf), start=1))
            rot = {}
        for i, (dtype, pnos, text) in enumerate(D.split_bundle(ptexts)):
            did = pdf.stem + (f"#{i + 1}" if len(ptexts) > 1 else "")
            flags = []
            if dtype == "ID_CARD":
                flags.append("ID_CARD_COPY")
                fields, masked = {}, "[ID card copy - content withheld by privacy gateway]"
            else:
                fields = D.extract(dtype, text)
                masked = M(text)
                if re.search(r"(?i)sign(ed|ature)", text):
                    flags.append("SIGNATURE")
                if re.search(r"(?i)pls call|please call|\bcall\b.*\d{3}", text):
                    flags.append("HANDWRITTEN_NOTE")
            # link: B/L > containers > job ref in text/filename > invoice no (via packing list, 2nd pass)
            job, how = None, None
            if fields.get("bl_no") in job_by_bl:
                job, how = job_by_bl[fields["bl_no"]], "bl"
            elif any(c in job_by_cntr for c in fields.get("containers", [])):
                job, how = next(job_by_cntr[c] for c in fields["containers"] if c in job_by_cntr), "container"
            elif fields.get("job_ref") in J:
                job, how = fields["job_ref"], "job_ref"
            else:
                mf = re.search(r"(IM|EX)26\d{4}", pdf.name)
                if mf and mf.group(0) in J:
                    job, how = mf.group(0), "filename"
            if is_scan:
                q = [p for p in pages if p["page"] in pnos]
                if q and min(p["mean_conf"] for p in q) < 55 or len(text.split()) < 15:
                    flags.append("LOW_OCR_QUALITY")
            if not job and fields.get("permit_no") in permit_job:
                job, how = permit_job[fields["permit_no"]], "permit_no"
            if dtype == "INV" and not fields.get("inv_no"):
                mi = re.search(r"([SE]I-26-\d{4})", pdf.name)
                if mi:
                    fields["inv_no"] = mi.group(1)
            doc_rows.append(dict(doc_id=did, file=pdf.name, pages=pnos, doc_type=dtype, job_no=job, how=how,
                                 fields=fields, masked=masked, flags=flags, ocr=int(is_scan),
                                 rotated=int(any(rot.get(p, 0) for p in pnos))))
    inv_to_job = {d["fields"].get("inv_no"): d["job_no"] for d in doc_rows if d["job_no"] and d["fields"].get("inv_no")}
    for d in doc_rows:
        if not d["job_no"] and d["fields"].get("inv_no") in inv_to_job:
            d["job_no"], d["how"] = inv_to_job[d["fields"]["inv_no"]], "invoice_no via packing list"
        if not d["job_no"] and d["doc_type"] in ("INV", "PL", "BL", "DO") and "LOW_OCR_QUALITY" not in d["flags"]:
            cand = _by_parties(d, J, locals_)
            if cand:
                d["job_no"], d["how"] = cand, "seller+buyer names (shipment advice), nearest ETA - check"
        mf = {k: (gw.mask(v, mask_customers=False).text if isinstance(v, str) else v) for k, v in d["fields"].items()}
        con.execute("INSERT INTO documents VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                    (d["doc_id"], d["file"], json.dumps(d["pages"]), d["doc_type"], d["job_no"], d["how"],
                     json.dumps(mf), d["masked"][:4000], json.dumps(d["flags"]), d["ocr"], d["rotated"]))
        if d["doc_type"] == "DO_HOLD_NOTICE" and d["job_no"]:
            events.append(dict(job_no=d["job_no"], ts=None, source_type="document", source_ref=d["doc_id"],
                               kind="DO_HOLD_FREIGHT", cause="DO_HOLD_FREIGHT", party=E.CAUSE_PARTY["DO_HOLD_FREIGHT"],
                               summary="D/O release hold notice: " + M(d["fields"].get("reason", "")), text_masked=d["masked"][:800],
                               link_method=d["how"], conflict=None, start_dt=None, end_dt=None))
        if d["doc_type"] == "BL" and d["job_no"]:
            vv = re.search(r"V\.(\d{2}[NSEW])", d["masked"])
            if vv and not J[d["job_no"]]["voyage"]:
                J[d["job_no"]]["voyage"] = vv.group(1)

    # mismatch detection per job (strongest copy of each document type)
    by_job = defaultdict(list)
    for d in doc_rows:
        if d["job_no"] and d["doc_type"] in ("BL", "INV", "PL", "K1", "K2"):
            by_job[d["job_no"]].append((d["doc_id"], d["doc_type"], d["fields"]))
    for jn, lst in by_job.items():
        # prefer text PDFs over scans for the same type (scans can be OCR-noisy)
        best = {}
        lowq = {d["doc_id"] for d in doc_rows if "LOW_OCR_QUALITY" in d["flags"]}
        for did, t, f in sorted(lst, key=lambda x: x[0].startswith("scan")):
            if did in lowq:
                continue
            best.setdefault(t, (did, t, f))
        for fnd in D.compare(list(best.values()), J[jn]["direction"]):
            groups = {}
            for v in fnd["values"]:
                groups.setdefault(gw.mask(str(v["value"]), mask_customers=False).text, []).append(v["type"])
            names = {"BL": "B/L", "INV": "invoice", "PL": "packing list", "K1": "K1", "K2": "K2"}
            vals = "; ".join(f"{', '.join(names.get(t, t) for t in ts)}: {val}" for val, ts in groups.items())
            label = {"gross_weight_kg": "gross weight (kg)", "packages": "number of packages"}.get(fnd["field"], fnd["field"].replace("_", " "))
            events.append(dict(job_no=jn, ts=None, source_type="document", source_ref=",".join(v["doc"] for v in fnd["values"]),
                               kind="DOC_MISMATCH_DETECTED", cause=None, party=None,
                               summary=f"Document check: {label} differs - {vals}" + (" [from OCR - verify on the scan]" if fnd.get("ocr") else ""),
                               text_masked=json.dumps(fnd, default=str)[:800], link_method="documents", conflict=None,
                               start_dt=None, end_dt=None))

    # ---------------- 8. write jobs, containers, charges, events ----------------
    for jn, j in J.items():
        con.execute("INSERT INTO jobs VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (jn, j["direction"], gw.customer_token(j["party_id"]) if j["party_id"] else "[CUSTOMER_UNKNOWN]",
                     j["party_id"], j["bl_no"], j["vessel"], j["voyage"], j["eta"], j["status"], j["carrier"],
                     j["terminal"], j.get("hs_code"), j["goods"]))
    for c in cntrs:
        con.execute("INSERT OR REPLACE INTO containers VALUES(?,?,?,?,?,?,?,?,?)",
                    (c["cntr"], c["job_no"], c["size"], c["type"], c["disch"], c["gate_out"], c["gate_in"], c["empty_rtn"], c["raw"]))
    for c in chg:
        con.execute("INSERT INTO charges VALUES(?,?,?,?,?,?,?)", (c["job_no"], c["ln"], c["code"], c["descr"], c["amount"], c["invoice"], c["posted"]))
    for e in events:
        con.execute("INSERT INTO events(job_no,ts,source_type,source_ref,kind,cause,party,summary,text_masked,link_method,conflict,start_dt,end_dt)"
                    " VALUES(:job_no,:ts,:source_type,:source_ref,:kind,:cause,:party,:summary,:text_masked,:link_method,:conflict,:start_dt,:end_dt)", e)
    # telegram links from the company file are only PROPOSALS: an admin confirms them in the UI
    con.execute("CREATE TABLE IF NOT EXISTS telegram_link_proposals(chat_id TEXT PRIMARY KEY, party_id TEXT)")
    for r in tg:
        con.execute("INSERT OR REPLACE INTO telegram_link_proposals VALUES(?,?)", (r["chat_id"], r["party_id"]))
    con.execute("CREATE TABLE IF NOT EXISTS parties(party_id TEXT PRIMARY KEY, ptype TEXT, country TEXT, name_token TEXT)")
    for p in pty:
        con.execute("INSERT OR REPLACE INTO parties VALUES(?,?,?,?)",
                    (p["PARTYID"], p["PTYPE"], p["COUNTRY"], vault.token_for("COMPANY", p["NAME"])))
    stats = dict(jobs=len(J), containers=len(cntrs), charges=len(chg), emails=len(mails), events=len(events),
                 unlinked_emails=unlinked, documents=len(doc_rows),
                 linked_documents=sum(1 for d in doc_rows if d["job_no"]), vault_tokens=vault.token_count())
    con.execute("INSERT OR REPLACE INTO kv VALUES('build_stats',?)", (json.dumps(stats),))
    if verbose:
        print(json.dumps(stats, indent=1))
    return stats


if __name__ == "__main__":
    main()
