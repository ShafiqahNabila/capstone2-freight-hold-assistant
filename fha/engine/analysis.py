"""Shipment analysis: most likely cause, timeline, evidence, D&D split.

All of this is deterministic code over the masked store. The model (if any)
only rewrites the result into a customer reply; it never decides the cause
or does arithmetic.
"""
import datetime as dt
import json
import re

from .. import config, db
from ..ingest.emails import CAUSE_LABEL, CAUSE_PARTY, SOP_FOR_CAUSE
from ..ingest.legacy import norm_cntr
from . import dd

CUSTOMS_CAUSES = {"HS_QUERY", "VALUATION_QUERY", "CUSTOMS_EXAM", "DUTY_UNPAID", "DOC_MISMATCH", "K2_QUERY"}
PERMIT_CAUSES = {"IMPORT_PERMIT", "EXPORT_PERMIT"}
DATE_IN_BODY = {"CONSIGNEE_NOT_READY", "HAULIER_SHORTAGE", "EMPTY_SHORTAGE", "ROLLED"}
WEIGHT = {"email": 3, "document": 3, "tracker": 1, "SE16": 3}
INFERRED_LINKS = ("terminal+date (advisory)",)  # advisory linked by terminal and date only: weaker
VAGUE = re.compile(r"(?i)pls chase|status\?|on hold|^hold$|check w/|closed - pending|^delay")

REF_JOB = re.compile(r"\b(?:IM|EX)\s?26\d{4}\b", re.I)
REF_BL = re.compile(r"\b(?:PLCN|ORCH|TJMR|MRDN)\s?\d{8}\b", re.I)
REF_CNTR = re.compile(r"\b[A-Za-z]{4}[\s\-]?\d{6}[\s\-]?\d\b")


def find_refs(text: str):
    t = text or ""
    return dict(jobs=sorted({j.upper().replace(" ", "") for j in REF_JOB.findall(t)}),
                bls=sorted({b.upper().replace(" ", "") for b in REF_BL.findall(t)}),
                cntrs=sorted({norm_cntr(c) for c in REF_CNTR.findall(t)}))


def resolve_job(con, text):
    """Map any job / B/L / container reference in free text to job numbers."""
    r = find_refs(text)
    jobs = set()
    for j in r["jobs"]:
        if con.execute("SELECT 1 FROM jobs WHERE job_no=?", (j,)).fetchone():
            jobs.add(j)
    for b in r["bls"]:
        row = con.execute("SELECT job_no FROM jobs WHERE bl_no=?", (b,)).fetchone()
        if row:
            jobs.add(row[0])
    for c in r["cntrs"]:
        row = con.execute("SELECT job_no FROM containers WHERE cntr=?", (c,)).fetchone()
        if row:
            jobs.add(row[0])
    return sorted(jobs), r


def _date(s):
    return dt.date.fromisoformat(s[:10]) if s else None


def analyse(job_no: str, con=None):
    con = con or db.connect()
    job = con.execute("SELECT * FROM jobs WHERE job_no=?", (job_no,)).fetchone()
    if not job:
        return None
    job = dict(job)
    today = config.TODAY
    cntrs = [dict(r) for r in con.execute("SELECT * FROM containers WHERE job_no=? ORDER BY cntr", (job_no,))]
    cus = con.execute("SELECT * FROM customs WHERE job_no=?", (job_no,)).fetchone()
    cus = dict(cus) if cus else None
    prms = [dict(r) for r in con.execute("SELECT * FROM permits WHERE job_no=?", (job_no,))]
    charges = [dict(r) for r in con.execute("SELECT * FROM charges WHERE job_no=? ORDER BY ln", (job_no,))]
    evs = [dict(r) for r in con.execute("SELECT * FROM events WHERE job_no=? ORDER BY coalesce(ts,'9999'), id", (job_no,))]
    docs = [dict(r) for r in con.execute("SELECT doc_id,file,pages,doc_type,link_method,flags,ocr,rotated FROM documents WHERE job_no=?", (job_no,))]

    # ---------- evidence list with stable ids ----------
    evidence = []

    def add_ev(kind, ref, text, date=None, extra=None):
        eid = f"E{len(evidence) + 1}"
        evidence.append(dict(id=eid, kind=kind, ref=ref, text=text, date=date, **(extra or {})))
        return eid

    for e in evs:
        e["eid"] = add_ev(e["source_type"], e["source_ref"], e["summary"], (e["ts"] or "")[:10] or None,
                          dict(cause=e["cause"], conflict=e["conflict"], link=e["link_method"],
                               excerpt=(e["text_masked"] or "")[:400]))
    if cus:
        cus["eid"] = add_ev("SE16_CUSREF", f"SE16_CUSREF.txt job {job_no}",
                            f"{cus['form_type']} {cus['form_no']} submitted {cus['submit_dt']}, status {cus['status']}"
                            + (f", approved {cus['appr_dt']}" if cus["appr_dt"] else ", not approved yet"))
    for p in prms:
        p["eid"] = add_ev("SE16_PRMMST", f"SE16_PRMMST.txt job {job_no}",
                          f"{p['permit_type']} applied {p['appl_dt']}, status {p['status']}"
                          + (f", approved {p['appr_dt']}" if p["appr_dt"] else ", not approved yet"))
    cntr_eid = add_ev("LEGACY_CONTAINER_LIST", f"LEGACY_CONTAINER_LIST.csv job {job_no}",
                      "; ".join(f"{c['cntr']} {c['size']}' disch={c['disch'] or '-'} gate_out={c['gate_out'] or '-'} "
                                f"gate_in={c['gate_in'] or '-'} empty_rtn={c['empty_rtn'] or '-'}" for c in cntrs))
    job_eid = add_ev("LEGACY_JOB_LIST", f"LEGACY_JOB_LIST.txt job {job_no}",
                     f"status {job['status']}, vessel {job['vessel']}, ETA/ETD {job['eta']}")

    released = sorted((e["ts"] or "")[:10] for e in evs if e["kind"] == "RELEASED" and e["ts"])

    # ---------- causes ----------
    by_cause = {}
    pre_notes = []
    for e in evs:
        c = e["cause"]
        if not c:
            continue
        b = by_cause.setdefault(c, dict(cause=c, label=CAUSE_LABEL.get(c, c), party=CAUSE_PARTY.get(c, "?"),
                                        score=0, sources=set(), evidence=[], first=None, dates=[], facts={}))
        b["score"] += 2 if e["link_method"] in INFERRED_LINKS else WEIGHT.get(e["source_type"], 1)
        b["sources"].add(e["source_type"])
        b["evidence"].append(e["eid"])
        d = (e["ts"] or "")[:10] or None
        if d and (not b["first"] or d < b["first"]):
            b["first"] = d
        try:
            x = json.loads(e["end_dt"] or "{}")
            b["dates"] += x.get("dates", [])
            b["facts"].update({k: v for k, v in (x.get("facts") or {}).items() if v})
        except ValueError:
            pass
    # structured field: a permit still pending in SE16_PRMMST is direct evidence of a permit hold
    pc = "IMPORT_PERMIT" if job["direction"] == "IMPORT" else "EXPORT_PERMIT"
    for p in prms:
        if p["status"] == "PND" and job["status"] != "CLS":
            b = by_cause.setdefault(pc, dict(cause=pc, label=CAUSE_LABEL[pc], party=CAUSE_PARTY[pc], score=0,
                                             sources=set(), evidence=[], first=None, dates=[], facts={}))
            b["score"] += WEIGHT["SE16"]
            b["sources"].add("SE16 field")
            b["evidence"].append(p["eid"])
            if p["appl_dt"] and (not b["first"] or p["appl_dt"] < b["first"]):
                b["first"] = p["appl_dt"]
    # contradictions between the tracker and structured data
    hs_need = {}
    try:
        import csv
        for r in csv.DictReader(open(config.EXPORTS_DIR / "REF_hs_codes_and_permits.csv", encoding="utf-8")):
            hs_need[r["hs_code"]] = r["permit_or_approval_needed"]
    except OSError:
        pass
    trk_permit = [e for e in evs if e["source_type"] == "tracker" and e["cause"] == pc]
    first_disch = min([c["disch"] for c in cntrs if c["disch"]] or [None]) if cntrs else None
    for e in trk_permit:
        hs = (cus or {}).get("hs_code") or job.get("hs_code")
        if hs and hs in hs_need and not hs_need[hs]:
            pre_notes.append(f"Conflicting evidence: the ops tracker says a permit is pending ({e['source_ref']}), but HS "
                             f"{hs} needs no permit (REF_hs_codes_and_permits.csv). Treat the remark as unreliable.")
            by_cause.get(pc, {}).update(score=0) if by_cause.get(pc, {}).get("sources") == {"tracker"} else None
        for p in prms:
            if p["status"] == "APR" and p["appr_dt"] and (not first_disch or p["appr_dt"] <= first_disch):
                pre_notes.append(f"Conflicting evidence: the ops tracker says approval is pending ({e['source_ref']}), but "
                                 f"SE16_PRMMST shows the {p['permit_type']} approved on {p['appr_dt']}"
                                 + (f", before discharge ({first_disch})." if first_disch else "."))
                if by_cause.get(pc, {}).get("sources") == {"tracker"}:
                    by_cause[pc]["score"] = 0
    if cus and cus["status"] == "SUB" and job["status"] != "CLS":
        pre_notes.append(f"{cus['form_type']} submitted on {cus['submit_dt'] or '?'} and not yet approved by Customs (SE16_CUSREF).")
    mism = [e for e in evs if e["kind"] == "DOC_MISMATCH_DETECTED"]
    if mism:
        if "DOC_MISMATCH" in by_cause:
            by_cause["DOC_MISMATCH"]["score"] += 1
            by_cause["DOC_MISMATCH"]["evidence"] += [e["eid"] for e in mism]
            by_cause["DOC_MISMATCH"]["sources"].add("document")

    def hold_end(c, b):
        s = b["first"]
        if not s:
            return None
        if c in CUSTOMS_CAUSES and cus and cus["appr_dt"] and cus["appr_dt"] >= s:
            return cus["appr_dt"]
        if c in PERMIT_CAUSES:
            ap = [p["appr_dt"] for p in prms if p["appr_dt"] and p["appr_dt"] >= s]
            if ap:
                return min(ap)
            if cus and cus["appr_dt"] and cus["appr_dt"] >= s:
                return cus["appr_dt"]
        if c in DATE_IN_BODY:
            ds = sorted(d for d in b["dates"] if d >= s)
            if ds:
                return ds[-1]
        if c == "PORT_CONGESTION" and b["facts"].get("delay_days"):
            return (_date(s) + dt.timedelta(days=b["facts"]["delay_days"])).isoformat()
        if c in ("DO_HOLD_FREIGHT", "DOC_MISMATCH") or c in CUSTOMS_CAUSES:
            r = [d for d in released if d >= s]
            if r:
                return r[0]
        if c in ("VGM_MISSING", "MISSED_CUTOFF_DOCS"):
            gi = [x["gate_in"] for x in cntrs if x["gate_in"] and x["gate_in"] >= s]
            if gi:
                return min(gi)
        return None  # still open

    for c, b in by_cause.items():
        b["end"] = hold_end(c, b)
        b["resolved"] = bool(b["end"]) and b["end"] <= today
        b["open"] = not b["resolved"] and job["status"] in ("HLD", "OPN", "BKD", "QRY")
        b["sop"] = SOP_FOR_CAUSE.get(c)
        b["strength"] = "strong" if b["sources"] & {"email", "document"} else "weak (tracker remark only)"

    by_cause = {k: b for k, b in by_cause.items() if b["score"] > 0}
    ranked = sorted(by_cause.values(), key=lambda b: (b["open"], b["score"] >= 3, b["first"] or "", b["score"]), reverse=True)
    primary = ranked[0] if ranked and ranked[0]["score"] >= 3 else None
    notes = list(pre_notes)
    strong = [b for b in ranked if b["score"] >= 3]
    weak_only = [b for b in ranked if b["score"] < 3]
    for b in weak_only:
        if "tracker" not in b["sources"]:
            notes.append(f"Possible contributing factor: '{b['label']}' (terminal advisory matched by terminal and date only, "
                         f"not addressed to this shipment).")
            continue
        if strong:
            notes.append(f"Conflicting evidence: the ops tracker suggests '{b['label']}', but no e-mail or document "
                         f"supports it; the e-mails point to '{strong[0]['label']}'.")
        else:
            notes.append(f"Only an ops tracker remark suggests '{b['label']}'. Not confirmed by any e-mail or document.")
    for e in evs:
        if e["conflict"]:
            notes.append(f"Reference conflict in {e['source_ref']}: {e['conflict']}.")
    if mism and "DOC_MISMATCH" not in by_cause:
        notes.append("Document check found differences between documents (see evidence), but no e-mail says "
                     "this held the shipment.")
    vague = [e for e in evs if e["source_type"] == "tracker" and not e["cause"]]
    if not ranked:
        if vague:
            notes.append("Not enough evidence: the tracker has only a vague remark ("
                         + "; ".join(e["summary"].replace("Tracker remark: ", "") for e in vague) + ").")
        else:
            notes.append("Not enough evidence: no e-mail, remark or document explains a hold.")
    if primary is None and ranked:
        notes.append("Not enough evidence to name a cause with confidence (tracker remark only).")

    # ---------- D&D ----------
    holds = [dict(cause=b["cause"], label=b["label"], party=b["party"], start=b["first"],
                  end=b["end"] or today, evidence=b["evidence"], no_dd=b["cause"] == "VESSEL_DELAY")
             for b in ranked if b["score"] >= 3 and b["first"]]
    dd_rows, total_charge, total_days = [], 0.0, 0
    split = {}
    for c in cntrs:
        r = dd.container_dd(job["direction"], job["carrier"], c, today)
        r["split"] = dd.attribute(r, holds)
        dd_rows.append(r)
        total_charge += r.get("amount", 0)
        total_days += r.get("chargeable", 0)
        for s in r["split"]:
            k = (s["cause"], s["label"], s["party"])
            x = split.setdefault(k, dict(cause=s["cause"], label=s["label"], party=s["party"], days=0, amount=0.0, evidence=s["evidence"]))
            x["days"] += s["days"]
            x["amount"] = round(x["amount"] + s["amount"], 2)
    # closed / resolved shipments: the most likely cause is the one behind most chargeable days
    if primary and not primary["open"] and split:
        days_by = {}
        for x in split.values():
            days_by[x["cause"]] = days_by.get(x["cause"], 0) + x["days"]
        best = max((b for b in ranked if b["score"] >= 3), key=lambda b: (days_by.get(b["cause"], 0), b["score"]))
        if days_by.get(best["cause"], 0) > days_by.get(primary["cause"], 0):
            primary = best
    billed = [c for c in charges if c["code"] in ("DEM", "DET", "STO", "CRD")]
    billed_total = round(sum(c["amount"] for c in billed if c["code"] in ("DEM", "DET")), 2)
    credits = round(sum(c["amount"] for c in billed if c["code"] == "CRD"), 2)
    storage = round(sum(c["amount"] for c in billed if c["code"] == "STO"), 2)
    inv_emails = []
    for e in evs:
        if e["kind"] == "DD_INVOICE":
            try:
                f = json.loads(e["end_dt"] or "{}").get("facts") or {}
            except ValueError:
                f = {}
            if f:
                inv_emails.append(dict(eid=e["eid"], **f))
    dd_check = None
    if billed_total and abs(billed_total - total_charge) > 0.5 and not any(r.get("running") for r in dd_rows):
        dd_check = f"Billed D&D (RM{billed_total:,.2f}) differs from the tariff calculation (RM{total_charge:,.2f}): check the invoice."
    free_time = []
    if job["direction"] == "IMPORT":
        for c in cntrs:
            if c["disch"] and not c["empty_rtn"]:
                end = _date(c["disch"]) + dt.timedelta(days=dd.load_tariff()[job["carrier"]]["imp_free"])
                free_time.append(dict(cntr=c["cntr"], free_until=end.isoformat(),
                                      days_left=(end - _date(today)).days))

    # ---------- timeline ----------
    tl = []
    if cus:
        tl.append((cus["submit_dt"], f"{cus['form_type']} declaration submitted", cus["eid"]))
        if cus["appr_dt"]:
            tl.append((cus["appr_dt"], f"{cus['form_type']} approved / released by Customs", cus["eid"]))
    for p in prms:
        tl.append((p["appl_dt"], f"{p['permit_type']} applied", p["eid"]))
        if p["appr_dt"]:
            tl.append((p["appr_dt"], f"{p['permit_type']} approved", p["eid"]))
    for c in cntrs:
        for k, lab in (("disch", "discharged"), ("gate_out", "gate-out"), ("gate_in", "gate-in"), ("empty_rtn", "empty returned")):
            if c[k]:
                tl.append((c[k], f"{c['cntr']} {lab}", cntr_eid))
    for e in evs:
        if e["ts"] and e["kind"] not in ("OTHER",):
            tl.append((e["ts"][:10], e["summary"] + (" [reference conflict - probably another shipment]" if e["conflict"] else ""), e["eid"]))
    tl = [dict(date=d, event=t, evidence=eid) for d, t, eid in sorted(tl, key=lambda x: x[0])]

    def clean(b):
        b = dict(b)
        b["sources"] = sorted(b["sources"])
        b.pop("dates", None)
        return b

    return dict(
        job=dict(job_no=job_no, direction=job["direction"], customer=job["customer_token"], party_id=job["party_id"],
                 bl_no=job["bl_no"], vessel=job["vessel"], voyage=job["voyage"], eta=job["eta"], status=job["status"],
                 carrier=job["carrier"], terminal=job["terminal"], goods=job["goods"],
                 containers=[c["cntr"] for c in cntrs]),
        primary_cause=clean(primary) if primary else None,
        other_causes=[clean(b) for b in ranked if b is not primary],
        notes=notes, timeline=tl, evidence=evidence,
        dd=dict(containers=dd_rows, total_chargeable_days=total_days, total_amount=round(total_charge, 2),
                split=list(split.values()), billed_dd=billed_total, billed_credits=credits, billed_storage=storage,
                invoice_emails=inv_emails, check=dd_check, free_time=free_time),
        documents=docs, today=today)
