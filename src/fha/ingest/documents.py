"""Read text PDFs and scanned PDFs, split bundles, classify, extract fields.

Text PDFs : pdftotext -layout (exact text, columns kept).
Scans     : local OCR (fha.ingest.ocr) -> layout text built from word positions.
Bundles   : every page is classified on its own; a new title starts a new
            document, a page without a title continues the previous one.
"""
import re
import subprocess

from .legacy import find_cntrs, iso_check_ok

TITLES = [  # (doc_type, pattern on the first lines; tolerant of OCR errors)
    ("ID_CARD", r"identity\s*card|mykad|kad\s*pengenalan"),
    ("DO_HOLD_NOTICE", r"release\s*hold\s*notice|d/?o\s*.{0,10}hold\s*notice"),
    ("NOTICE", r"\bnotice\b"),
    ("BL", r"bill\s*of\s*lad"),
    ("INV", r"commercial\s*inv"),
    ("PL", r"packing\s*l[il1]st"),
    ("K1", r"form\s*k\s*[1lI]\b|form\s*k[1lI]"),
    ("K2", r"form\s*k\s*2"),
    ("DO", r"delivery\s*order"),
    ("PERMIT", r"^\s*permit\b|\bpermit\s*/\s*application"),
]


def pdf_text_pages(path):
    try:
        out = subprocess.run(["pdftotext", "-layout", str(path), "-"], capture_output=True, text=True).stdout
        return [p for p in out.split("\f")][: max(1, out.count("\f"))]
    except FileNotFoundError:  # Poppler not on PATH (common on Windows): pdfplumber's layout mode
        import pdfplumber
        with pdfplumber.open(path) as pdf:
            return [pg.extract_text(layout=True) or "" for pg in pdf.pages]


def classify_page(text: str):
    head = "\n".join([l for l in text.splitlines() if l.strip()][:4]).lower()
    for t, rx in TITLES:
        if re.search(rx, head, re.M):
            return t
    # weaker evidence anywhere on the page
    low = text.lower()
    if re.search(r"\d{6}-\d{2}-\d{4}", text) and re.search(r"warganegara|identity|specimen", low):
        return "ID_CARD"
    return None


def split_bundle(pages):
    """pages: list of (page_no, text). Returns list of (doc_type, [page_no...], text)."""
    docs = []
    for pno, text in pages:
        t = classify_page(text)
        if t or not docs:
            docs.append([t or "UNKNOWN", [pno], text])
        else:
            docs[-1][1].append(pno)
            docs[-1][2] += "\n" + text
    return [tuple(d) for d in docs]


# ---------------- field extraction ----------------
def _segments(line):
    """(start_col, text) for each column segment separated by 2+ spaces."""
    return [(m.start(), m.group(0).strip()) for m in re.finditer(r"\S(?:.*?\S)?(?=\s{2,}|$)", line)]


def label_value(text, label_rx, max_lines=3):
    """Value under a column label (works on layout text of PDFs and OCR)."""
    lines = text.splitlines()
    for i, l in enumerate(lines):
        m = re.search(label_rx, l, re.I)
        if not m:
            continue
        col = m.start()
        vals = []
        for nl in lines[i + 1:i + 1 + max_lines]:
            if not nl.strip():
                continue
            segs = _segments(nl)
            if not segs:
                continue
            best = min(segs, key=lambda s: abs(s[0] - col))
            if abs(best[0] - col) <= 25:
                vals.append(best[1])
            break
        if vals:
            return vals[0]
    return None


ENTITY_SUFFIX = r"(?:Sdn\.?\s*Bhd\.?|Berhad|Enterprise|Bhd\.?)"


def local_company(s):
    if not s:
        return None
    m = re.search(r"((?:[A-Z][\w&'.\-]*\s+){1,5}" + ENTITY_SUFFIX + r")", s)
    return m.group(1).strip() if m else s.strip()


def norm_company(s):
    """Core name for comparison: punctuation, case and the legal suffix are
    cosmetic (SOP-IMP-07 v3 s.2.2) - 'Golden Anchor Sdn. Bhd.' == 'GOLDEN ANCHOR SDN BHD'."""
    s = (s or "").lower()
    s = re.sub(r"[^a-z0-9 ]", " ", s)
    s = re.sub(r"\b(sdn|bhd|berhad|sendirian)\b", " ", s)
    return " ".join(s.split())


def _num(s):
    if s is None:
        return None
    s = s.replace(",", "").replace(" ", "")
    s = s.replace("O", "0").replace("o", "0")
    try:
        return float(s)
    except ValueError:
        return None


def extract(doc_type, text):
    f = {}
    up = text
    f["containers"] = [c for c in find_cntrs(up) if iso_check_ok(c)]
    m = re.search(r"\b(PLCN|ORCH|TJMR|MRDN|PLLCN|0RCH)\s?(\d{8})\b", up)
    if m:
        f["bl_no"] = m.group(1).replace("PLLCN", "PLCN").replace("0RCH", "ORCH") + m.group(2)
    m = re.search(r"\b([IlE1][MX])\s?(26\d{4})\b", up)
    if m:
        f["job_ref"] = ("IM" if m.group(1)[1] == "M" else "EX") + m.group(2)
    m = re.search(r"\b([SE][IL1])-(26)-(\d{4})\b", up)
    if m:
        f["inv_no"] = f"{m.group(1)[0]}I-26-{m.group(3)}"
    if doc_type == "BL":
        f["consignee"] = local_company(label_value(text, r"CONSIGNEE"))
        f["shipper"] = local_company(label_value(text, r"SHIPPER"))
        m = re.search(r"(\d[\d,]*)\s+(CARTONS|PALLETS|PACKAGES|CTNS|PKGS|CASES|CYLINDERS|ROLLS|BAGS|UNITS)", up, re.I)
        if m:
            f["packages"] = _num(m.group(1))
        m = re.search(r"([\d,]+\.\d+)\s*KGS?", up, re.I)
        if m:
            f["gross_kg"] = _num(m.group(1))
    elif doc_type == "INV":
        f["consignee"] = local_company(label_value(text, r"BUYER")) if "BUYER" in up.upper() else None
        f["seller"] = local_company(label_value(text, r"SELLER"))
        qty, repaired, amt_sum = 0, 0, 0.0
        for l in text.splitlines():
            m = re.search(r"\s([\d,]{1,9})\s+(\d+\.\d{3})\s+([\d,]+\.\d\d)\b", l)
            if m:
                q, unit, amt = _num(m.group(1)) or 0, _num(m.group(2)), _num(m.group(3))
                # self-check: OCR often drops digits; quantity must equal amount / unit price
                if unit and amt and abs(q * unit - amt) > max(1.0, 0.01 * amt):
                    q, repaired = round(amt / unit), repaired + 1
                qty += q
                amt_sum += amt or 0
        f["quantity"] = qty or None
        if repaired:
            f["quantity_repaired_lines"] = repaired
        m = re.search(r"TOTAL[^:]*:\s*([A-Z]{3})\s*([\d,]+\.\d\d)", up)
        if m:
            f["currency"], f["total_value"] = m.group(1), _num(m.group(2))
        # if the item lines do not add up to the total, a line was not read: quantity unreliable
        if f.get("quantity") and (not f.get("total_value") or abs(amt_sum - f["total_value"]) > 0.01 * f["total_value"]):
            f["quantity_unreliable"] = True
            f["quantity"] = None
    elif doc_type == "PL":
        f["consignee"] = local_company(label_value(text, r"CONSIGNEE"))
        hdr = [l.strip() for l in text.splitlines() if l.strip()]
        f["shipper"] = local_company(hdr[1]) if len(hdr) > 1 else None
        m = re.search(r"TOTAL:?\s*([\d,]+)\s*cartons.*?Gross\s*([\d,]+\.\d)", up, re.I)
        if m:
            f["packages"], f["gross_kg"] = _num(m.group(1)), _num(m.group(2))
    elif doc_type in ("K1", "K2"):
        f["consignee"] = local_company(label_value(text, r"IMPORTER|EXPORTER"))
        m = re.search(r"^\s*(\d{8})\s+(.+?)\s+([\d,]+)\s*$", up, re.M)
        if m:
            f["hs_code"], f["description"], f["quantity"] = m.group(1), m.group(2).strip(), _num(m.group(3))
        m = re.search(r"(K[12]/26/PKL/\d{7})", up)
        if m:
            f["decl_no"] = m.group(1)
        m = re.search(r"STATUS:\s*([A-Z /]+)", up)
        if m:
            f["status"] = m.group(1).strip()
    elif doc_type == "PERMIT":
        m = re.search(r"(PRM\d{6})", up)
        if m:
            f["permit_no"] = m.group(1)
        m = re.search(r"Status:\s*([A-Z ]+)", up, re.I)
        if m:
            f["status"] = m.group(1).strip().upper()
        m = re.search(r"HS\s*(\d{8})", up)
        if m:
            f["hs_code"] = m.group(1)
    elif doc_type in ("DO", "DO_HOLD_NOTICE"):
        m = re.search(r"Reason:\s*(.+)", up)
        if m:
            f["reason"] = m.group(1).strip()
    return f


# which field holds OUR customer on each document
PARTY_FIELD = {"IMPORT": {"BL": "consignee", "INV": "consignee", "PL": "consignee", "K1": "consignee"},
               "EXPORT": {"BL": "shipper", "INV": "seller", "PL": "shipper", "K2": "consignee"}}


def compare(docs_fields, direction="IMPORT"):
    """Mismatch check per SOP-IMP-07 v3 s.2: customer name (consignee for imports,
    exporter for exports), gross weight (>1%), packages and quantity.
    docs_fields: list of (doc_id, doc_type, fields). Returns list of findings."""
    out = []
    by_type = {}
    for did, t, f in docs_fields:
        by_type.setdefault(t, []).append((did, f))
    def same(a, b):
        """Text PDFs: strict core-name compare. Scans: OCR adds junk words and drops
        others, so names agree if one set of significant words contains the other."""
        ka, kb = norm_company(a[2]), norm_company(b[2])
        if ka == kb:
            return True
        if a[0].startswith("scan") or b[0].startswith("scan"):
            ta = {w for w in ka.split() if len(w) >= 4}
            tb = {w for w in kb.split() if len(w) >= 4}
            return bool(ta and tb) and (ta <= tb or tb <= ta)
        return False

    pf = PARTY_FIELD[direction]
    names = [(did, t, f[pf[t]]) for did, t, f in docs_fields if t in pf and f.get(pf[t])]
    base = []  # groups of names that are "the same"
    for x in names:
        g = next((g for g in base if any(same(x, y) for y in g)), None)
        g.append(x) if g else base.append([x])
    if len(base) > 1:
        out.append(dict(field="consignee" if direction == "IMPORT" else "exporter", severity="mismatch",
                        values=[dict(doc=did, type=t, value=n) for did, t, n in names]))
    for fnd in out:
        fnd["ocr"] = any(v["doc"].startswith("scan") for v in fnd["values"])
    # weight: B/L gross vs packing list gross
    bl = [(d, f["gross_kg"]) for d, f in by_type.get("BL", []) if f.get("gross_kg")]
    pl = [(d, f["gross_kg"]) for d, f in by_type.get("PL", []) if f.get("gross_kg")]
    if bl and pl:
        a, b = bl[0][1], pl[0][1]
        diff = abs(a - b) / max(a, b)
        if diff > 0.01:
            out.append(dict(field="gross_weight_kg", severity="mismatch", diff_pct=round(diff * 100, 1),
                            values=[dict(doc=bl[0][0], type="BL", value=a), dict(doc=pl[0][0], type="PL", value=b)]))
    # packages: B/L vs packing list
    blp = [(d, f["packages"]) for d, f in by_type.get("BL", []) if f.get("packages")]
    plp = [(d, f["packages"]) for d, f in by_type.get("PL", []) if f.get("packages")]
    if blp and plp and blp[0][1] != plp[0][1]:
        out.append(dict(field="packages", severity="mismatch",
                        values=[dict(doc=blp[0][0], type="BL", value=blp[0][1]), dict(doc=plp[0][0], type="PL", value=plp[0][1])]))
    # quantity (units): invoice vs declaration
    iq = [(d, f["quantity"]) for d, f in by_type.get("INV", []) if f.get("quantity")]
    kq = [(d, f["quantity"], t) for t in ("K1", "K2") for d, f in by_type.get(t, []) if f.get("quantity")]
    if iq and kq and iq[0][1] != kq[0][1]:
        out.append(dict(field="quantity", severity="mismatch",
                        values=[dict(doc=iq[0][0], type="INV", value=iq[0][1]), dict(doc=kq[0][0], type=kq[0][2], value=kq[0][1])]))
    return out
