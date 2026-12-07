"""Parse .eml files and classify them into shipment events with rules.

Rules (not the model) do the classification: the patterns are few, fixed and
auditable, and this keeps raw e-mails away from any model.
"""
import email
import re
from email.utils import parsedate_to_datetime, getaddresses

from .legacy import find_cntrs, iso_check_ok

JOB_RX = re.compile(r"\b(?:IM|EX)26\d{4}\b", re.I)
BL_RX = re.compile(r"\b(?:PLCN|ORCH|TJMR|MRDN)\d{8}\b")
VV_RX = re.compile(r"\b((?:PELICAN|ORCHID|TANJUNG|MERIDIAN)\s+[A-Z]+)\s+V?\.?(\d{2}[NSEW])\b")
DATE_RX = re.compile(r"\b(\d{1,2})/(\d{1,2})(?:/(\d{4}))?\b")

# (cause code, regex on subject+body). First match wins, order matters.
CAUSE_RULES = [
    ("VALUATION_QUERY", r"valuation|declared cif value is lower|reference price"),
    ("HS_QUERY", r"hs classification|tariff classification|customs query hs|k1 query \(hs\)"),
    ("CUSTOMS_EXAM", r"physical examination|customs examination|selected for (?:physical )?exam"),
    ("DUTY_UNPAID", r"duty and sst payable|duty payment required|release only after payment"),
    ("IMPORT_PERMIT", r"permit not approved|permit .*has not been approved|agency requested additional|waiting permit"),
    ("DOC_MISMATCH", r"do not match the invoice / packing list|discrepancy b/l|amend(?:ed)? b/l|b/l details do not match"),
    ("DO_HOLD_FREIGHT", r"freight .*unpaid|remains unpaid|original b/l has not been surrendered|not surrendered"),
    ("CONSIGNEE_NOT_READY", r"warehouse (?:is )?full|gudang penuh|hold the container, we will inform|not ready to receive"),
    ("HAULIER_SHORTAGE", r"no trailer|trailer not available|haulier .*unavailable|no prime mover"),
    ("PORT_CONGESTION", r"yard congestion|yard utilisation|gate-out appointments|berthing .*delay"),
    ("VESSEL_DELAY", r"vessel delay notice|is delayed due to|revised eta"),
    ("K2_QUERY", r"k2 (?:export declaration )?quer|k2 query"),
    ("EXPORT_PERMIT", r"export (?:licence|permit).*(?:pending|still pending)|export permit pending|lesen eksport"),
    ("VGM_MISSING", r"\bvgm\b"),
    ("ROLLED", r"roll notice|rolled to the next sailing|space constraint"),
    ("EMPTY_SHORTAGE", r"no empty .*available|empty release|empty shortage"),
    ("MISSED_CUTOFF_DOCS", r"documents received after the cut-off|missed cut-off|still do not have the final invoice"),
]
INFO_RULES = [
    ("DD_INVOICE", r"^d&d invoice|please find d&d invoice"),
    ("DD_QUESTION", r"d&d charges .*please explain|caj demurrage"),
    ("RELEASED", r"^released - d/o ready|d/o (?:is )?released|ready for collection"),
    ("CUTOFF_MISSED_NOTICE", r"did not make cut-off"),
    ("FREE_TIME_WARNING", r"free time warning|free time ends"),
    ("PRE_ALERT", r"^pre-alert"),
    ("SHIPMENT_ADVICE", r"^shipment advice"),
    ("DO_STATUS", r"^d/o status"),
    ("CUSTOMER_CHASER", r"where is my container|update please|status\?|boleh update|any update"),
    ("CUTOFF_REMINDER", r"^cut-off"),
]
NOISE_RULES = r"lunch on friday|holiday schedule|quotation request|system maintenance|tariff update effective"

# Who is responsible, per POL-01 v2 section 3 (current version)
CAUSE_PARTY = {
    "HS_QUERY": "Consignee", "VALUATION_QUERY": "Consignee", "IMPORT_PERMIT": "Consignee", "DUTY_UNPAID": "Consignee",
    "CUSTOMS_EXAM": "Consignee (waiver may be requested)",
    "DOC_MISMATCH": "Shipper (billed to consignee, recoverable from shipper)",
    "DO_HOLD_FREIGHT": "Shipper (billed to consignee, recoverable from shipper)",
    "PORT_CONGESTION": "Carrier/terminal (claimable)", "VESSEL_DELAY": "Carrier (no D&D: free time starts at discharge)",
    "CONSIGNEE_NOT_READY": "Consignee", "HAULIER_SHORTAGE": "Company (company-booked haulier, supervisor approval)",
    "K2_QUERY": "Shipper (exporter)", "EXPORT_PERMIT": "Shipper (exporter)", "VGM_MISSING": "Shipper (exporter)",
    "MISSED_CUTOFF_DOCS": "Shipper (exporter)", "ROLLED": "Carrier (claimable)", "EMPTY_SHORTAGE": "Carrier (claimable)",
}
CAUSE_LABEL = {
    "HS_QUERY": "Customs query on HS classification", "VALUATION_QUERY": "Customs query on declared value",
    "CUSTOMS_EXAM": "Customs physical examination", "DUTY_UNPAID": "Import duty / SST not yet paid",
    "IMPORT_PERMIT": "Import permit / agency approval pending", "DOC_MISMATCH": "Document mismatch (B/L vs invoice/packing list)",
    "DO_HOLD_FREIGHT": "Delivery order on hold: freight unpaid / original B/L not surrendered",
    "PORT_CONGESTION": "Port / yard congestion", "VESSEL_DELAY": "Vessel delay",
    "CONSIGNEE_NOT_READY": "Consignee not ready to receive", "HAULIER_SHORTAGE": "Haulier / trailer shortage",
    "K2_QUERY": "Customs query on K2 export declaration", "EXPORT_PERMIT": "Export permit / licence pending",
    "VGM_MISSING": "VGM (verified gross mass) missing", "MISSED_CUTOFF_DOCS": "Missed cut-off: late shipping documents",
    "ROLLED": "Cargo rolled by carrier", "EMPTY_SHORTAGE": "Empty container shortage",
}
SOP_FOR_CAUSE = {
    "HS_QUERY": "SOP-IMP-01", "VALUATION_QUERY": "SOP-IMP-02", "CUSTOMS_EXAM": "SOP-IMP-03", "IMPORT_PERMIT": "SOP-IMP-04",
    "DUTY_UNPAID": "SOP-IMP-05", "DO_HOLD_FREIGHT": "SOP-IMP-06", "DOC_MISMATCH": "SOP-IMP-07",
    "VESSEL_DELAY": "SOP-IMP-08", "PORT_CONGESTION": "SOP-IMP-08", "CONSIGNEE_NOT_READY": "SOP-IMP-09",
    "HAULIER_SHORTAGE": "SOP-IMP-09", "MISSED_CUTOFF_DOCS": "SOP-EXP-01", "VGM_MISSING": "SOP-EXP-01",
    "K2_QUERY": "SOP-EXP-02", "EXPORT_PERMIT": "SOP-EXP-02", "ROLLED": "SOP-EXP-03", "EMPTY_SHORTAGE": "SOP-EXP-03",
}


def sender_role(addr: str, customer_domains: set, supplier_domains: set) -> str:
    d = addr.split("@")[-1].lower()
    if "selatbestari" in d:
        return "internal"
    if "agency" in d:
        return "carrier"
    if "terminal" in d or "port" in d:
        return "terminal"
    if "depot" in d:
        return "depot"
    if d in customer_domains:
        return "customer"
    if d in supplier_domains:
        return "supplier"
    if "srirakyat" in d or "haul" in d or "transport" in d:
        return "haulier"
    return "other"


def parse(path):
    msg = email.message_from_bytes(path.read_bytes())
    body = msg.get_payload(decode=True)
    body = body.decode(msg.get_content_charset() or "utf-8", errors="replace") if body else ""
    date = parsedate_to_datetime(msg["Date"])
    frm = getaddresses([msg.get("From", "")])[0]
    to = getaddresses([msg.get("To", "")])
    # drop signature block (name/role/company/phones/e-mail): keep role + company only
    sig_role = sig_org = ""
    parts = re.split(r"\n\s*Best regards,\s*\n", body, maxsplit=1)
    main = parts[0]
    if len(parts) == 2:
        sig = [l.strip() for l in parts[1].splitlines() if l.strip()]
        sig_role = sig[1] if len(sig) > 1 else ""
        sig_org = sig[2] if len(sig) > 2 and not sig[2].startswith("Tel") else ""
    return dict(file=path.name, msgid=msg.get("Message-ID", ""), date=date.strftime("%Y-%m-%d"),
                ts=date.strftime("%Y-%m-%dT%H:%M"), subject=msg.get("Subject", ""), from_name=frm[0],
                from_addr=frm[1], to=[t for t in to], body=main.strip(), sig_role=sig_role, sig_org=sig_org)


def refs_in(text: str):
    cntrs = [c for c in find_cntrs(text) if iso_check_ok(c)]
    return dict(jobs=sorted({j.upper() for j in JOB_RX.findall(text)}), bls=sorted(set(BL_RX.findall(text))),
                cntrs=cntrs, vv=[(v.upper(), n.upper()) for v, n in VV_RX.findall(text.upper())])


def classify(subject: str, body: str):
    s = subject.lower()
    t = (subject + "\n" + body).lower()
    if re.search(NOISE_RULES, s):
        return "NOISE", None
    for code, rx in CAUSE_RULES:
        if re.search(rx, t):
            # a customer chasing about a cause is still only a chaser
            return "CAUSE", code
    for code, rx in INFO_RULES:
        if re.search(rx, t if code not in ("SHIPMENT_ADVICE", "PRE_ALERT", "RELEASED", "DD_INVOICE", "CUTOFF_REMINDER", "DO_STATUS") else s):
            return "INFO", code
    return "OTHER", None


def dates_in(body: str, year_default: int):
    out = []
    for d, m, y in DATE_RX.findall(body):
        try:
            out.append(f"{int(y or year_default):04d}-{int(m):02d}-{int(d):02d}")
        except ValueError:
            pass
    return out


def dd_invoice_facts(body: str):
    f = {}
    m = re.search(r"Discharge date (\d{2}/\d{2}/\d{4})", body)
    if m:
        f["disch"] = "-".join(reversed(m.group(1).split("/")))
    m = re.search(r"empty return (\d{2}/\d{2}/\d{4})", body)
    if m:
        f["empty_rtn"] = "-".join(reversed(m.group(1).split("/")))
    m = re.search(r"free time (\d+) days, (\d+) chargeable", body)
    if m:
        f["free_days"], f["chargeable"] = int(m.group(1)), int(m.group(2))
    m = re.search(r"Total RM ([\d,]+\.\d\d)", body)
    if m:
        f["total"] = float(m.group(1).replace(",", ""))
    return f
