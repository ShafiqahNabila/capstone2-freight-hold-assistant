"""Readers for the messy legacy exports. Pure parsing, no masking here:
build.py decides what is masked before anything is stored.

Quirks handled: repeated page headers and form feeds, subtotal/TOTAL lines,
comma decimals with dot thousands, trailing minus for credits, dd.mm.yyyy and
dd.mm.yy dates, mixed container formats, cp1252 encoding.
"""
import csv
import datetime as dt
import io
import re

CNTR_RX = re.compile(r"\b([A-Za-z]{4})[\s\-]?(\d{6})[\s\-]?(\d)\b")


def read_cp1252(path) -> str:
    return path.read_bytes().decode("cp1252", errors="replace")


def norm_cntr(s: str):
    m = CNTR_RX.search(s or "")
    return (m.group(1).upper() + m.group(2) + m.group(3)) if m else None


def find_cntrs(text: str):
    return sorted({(a.upper() + b + c) for a, b, c in CNTR_RX.findall(text or "")})


def iso_check_ok(c: str) -> bool:
    """ISO 6346 check digit; used to reject OCR garbage that only looks like a container number."""
    vals = {}
    n = 10
    for ch in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
        if n % 11 == 0:
            n += 1
        vals[ch] = n
        n += 1
    try:
        total = sum((vals[ch] if ch.isalpha() else int(ch)) * (2 ** i) for i, ch in enumerate(c[:10]))
    except KeyError:
        return False
    return (total % 11) % 10 == int(c[10])


def parse_date(s: str):
    """Returns ISO yyyy-mm-dd or None. Accepts dd.mm.yyyy, dd.mm.yy, dd/mm/yyyy, yyyy-mm-dd, 18-Nov, datetime."""
    if s is None or s == "":
        return None
    if isinstance(s, (dt.datetime, dt.date)):
        return s.strftime("%Y-%m-%d")
    s = str(s).strip()
    for fmt in ("%d.%m.%Y", "%d.%m.%y", "%d/%m/%Y", "%d/%m/%y", "%Y-%m-%d", "%Y-%m-%d %H:%M:%S"):
        try:
            return dt.datetime.strptime(s, fmt).strftime("%Y-%m-%d")
        except ValueError:
            pass
    m = re.match(r"^(\d{1,2})[-\s]([A-Za-z]{3})$", s)
    if m:
        try:
            return dt.datetime.strptime(f"{m.group(1)} {m.group(2)} 2026", "%d %b %Y").strftime("%Y-%m-%d")
        except ValueError:
            return None
    return None


def parse_amount(s: str):
    s = (s or "").strip()
    if not s:
        return None
    neg = s.endswith("-") or s.startswith("-")
    s = s.strip("-").replace(".", "").replace(",", ".")
    v = float(s)
    return -v if neg else v


JOB_RX = re.compile(r"^((?:IM|EX)\d{6})\s+([IE])\s+(.{1,23}?)\s+([A-Z]{4}\d{8})\s+(.+?)\s+(\d\d\.\d\d\.\d{4})\s+([A-Z]{3})\s*$")


def jobs(exports):
    out = []
    for line in read_cp1252(exports / "LEGACY_JOB_LIST.txt").splitlines():
        m = JOB_RX.match(line.rstrip())
        if m:
            out.append(dict(job_no=m.group(1), direction="IMPORT" if m.group(2) == "I" else "EXPORT",
                            customer_trunc=m.group(3).strip(), bl_no=m.group(4), vessel=m.group(5).strip(),
                            eta=parse_date(m.group(6)), status=m.group(7), carrier=m.group(4)[:4]))
    return out


def containers(exports):
    out = []
    for row in csv.reader(io.StringIO(read_cp1252(exports / "LEGACY_CONTAINER_LIST.csv")), delimiter=";"):
        if len(row) < 9 or not re.match(r"^(IM|EX)\d{6}$", row[0]):
            continue
        out.append(dict(job_no=row[0], cntr=norm_cntr(row[1]), raw=row[1], size=row[2], type=row[3],
                        disch=parse_date(row[5]), gate_out=parse_date(row[6]), gate_in=parse_date(row[7]),
                        empty_rtn=parse_date(row[8])))
    return out


def charges(exports):
    out = []
    for row in csv.reader(io.StringIO(read_cp1252(exports / "LEGACY_CHARGES.csv")), delimiter=";"):
        if len(row) < 9 or not re.match(r"^(IM|EX)\d{6}$", row[0]):
            continue
        out.append(dict(job_no=row[0], ln=int(row[1]), code=row[2], descr=row[3], amount=parse_amount(row[5]),
                        invoice=row[7], posted=parse_date(row[8])))
    return out


def se16(path):
    lines = read_cp1252(path).splitlines()
    hdr_i = next(i for i, l in enumerate(lines) if "\t" in l)
    hdr = lines[hdr_i].split("\t")
    return [dict(zip(hdr, l.split("\t"))) for l in lines[hdr_i + 1:] if l.strip()]


def refs(exports):
    tariff = [r for r in csv.DictReader(open(exports / "REF_carrier_free_time_and_tariff.csv", encoding="utf-8"))
              if r.get("carrier") and r.get("tier_days")]
    hs = list(csv.DictReader(open(exports / "REF_hs_codes_and_permits.csv", encoding="utf-8")))
    terms = list(csv.DictReader(open(exports / "REF_terminals.csv", encoding="utf-8")))
    return tariff, hs, terms


def tracker(exports):
    """All sheets of Ops_Tracker.xlsx, normalised to job/status/remark/pic/contact."""
    import openpyxl
    wb = openpyxl.load_workbook(exports / "Ops_Tracker.xlsx", data_only=True)
    out = []
    for ws in wb:
        rows = list(ws.iter_rows(values_only=True))
        hi = next((i for i, r in enumerate(rows) if r and str(r[0] or "").strip().lower().startswith("job")), None)
        if hi is None:
            continue
        hdr = [str(h or "").strip().lower() for h in rows[hi]]

        def col(*names):
            for n in names:
                for i, h in enumerate(hdr):
                    if h.startswith(n):
                        return i
            return None
        ci = dict(job=col("job"), status=col("status"), remark=col("remark", "notes", "status / remarks"),
                  pic=col("pic", "handler", "staff"), contact=col("cust contact"), cntr=col("container", "cntr", "cont"),
                  eta=col("eta", "arrival", "etd"))
        for rn, r in enumerate(rows[hi + 1:], start=hi + 2):
            job = str(r[ci["job"]] or "").strip().upper() if ci["job"] is not None else ""
            if not re.match(r"^(IM|EX)\d{6}$", job):
                continue
            g = lambda k: (r[ci[k]] if ci[k] is not None and ci[k] < len(r) else None)
            status, remark = g("status"), g("remark")
            if ci["status"] is not None and ci["status"] == ci["remark"]:
                status = remark
            out.append(dict(job_no=job, sheet=ws.title, row=rn, status=str(status or "").strip(),
                            remark=str(remark or "").strip(), pic=str(g("pic") or "").strip(),
                            contact=str(g("contact") or "").strip(), cntrs=find_cntrs(str(g("cntr") or "")),
                            eta=parse_date(g("eta"))))
    return out
