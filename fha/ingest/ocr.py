"""Local OCR (Tesseract). Nothing here calls a cloud service.

* Tries the page as-is; if the result is weak it also tries 180/90/270 degrees
  and keeps the orientation with the best confidence score (OSD alone missed
  upside-down scans in this data set).
* Rebuilds a 'layout' text (words placed by x position) so the same field
  parser works for text PDFs (pdftotext -layout) and scans.
* Keeps word boxes so the image redactor can black out personal data.
* The raw OCR cache contains personal data, so it is encrypted at rest.
"""
import hashlib
import json
import statistics

import pytesseract
from cryptography.fernet import Fernet
from pdf2image import convert_from_path

from .. import config

DPI = 200
if config.env("TESSERACT_CMD"):  # e.g. C:\\Program Files\\Tesseract-OCR\\tesseract.exe
    pytesseract.pytesseract.tesseract_cmd = config.env("TESSERACT_CMD")
POPPLER_PATH = config.env("POPPLER_PATH") or None  # folder with pdftoppm.exe on Windows


def _words(img):
    d = pytesseract.image_to_data(img.convert("L"), output_type=pytesseract.Output.DICT, config="--psm 3")
    out = []
    for i, w in enumerate(d["text"]):
        w = (w or "").strip()
        if not w:
            continue
        out.append(dict(t=w, x=d["left"][i], y=d["top"][i], w=d["width"][i], h=d["height"][i],
                        c=float(d["conf"][i]), line=(d["block_num"][i], d["par_num"][i], d["line_num"][i])))
    return out


def _score(words):
    good = [w for w in words if w["c"] >= 70 and sum(ch.isalpha() for ch in w["t"]) >= 3]
    return len(good)


def layout_text(words):
    if not words:
        return ""
    cw = statistics.median([w["w"] / max(len(w["t"]), 1) for w in words]) or 10
    lines = {}
    for w in words:
        lines.setdefault(w["line"], []).append(w)
    rows = sorted(lines.values(), key=lambda ws: statistics.median([w["y"] for w in ws]))
    # merge tesseract lines that sit on the same baseline (columns)
    merged = []
    for ws in rows:
        y = statistics.median([w["y"] for w in ws])
        h = statistics.median([w["h"] for w in ws])
        if merged and abs(merged[-1][0] - y) < 0.6 * h:
            merged[-1][1].extend(ws)
        else:
            merged.append([y, list(ws)])
    out = []
    for _, ws in merged:
        s = ""
        for w in sorted(ws, key=lambda w: w["x"]):
            col = int(w["x"] / cw)
            if len(s) < col:
                s += " " * (col - len(s))
            elif s:
                s += " "
            s += w["t"]
        out.append(s.rstrip())
    return "\n".join(out)


def ocr_page(img):
    best = None
    for rot in (0, 180, 90, 270):
        im = img.rotate(-rot, expand=True) if rot else img
        ws = _words(im)
        sc = _score(ws)
        if best is None or sc > best["score"]:
            best = dict(rotate=rot, score=sc, words=ws, size=im.size)
        if rot == 0 and sc >= 25:
            break  # clearly readable upright, skip other orientations
    confs = [w["c"] for w in best["words"] if w["c"] >= 0]
    best["mean_conf"] = round(sum(confs) / len(confs), 1) if confs else 0
    best["text"] = layout_text(best["words"])
    return best


class OcrCache:
    def __init__(self):
        self.dir = config.VAR_DIR / "ocr_cache"
        self.dir.mkdir(exist_ok=True)
        self.f = Fernet(config.VAULT_KEY.encode())

    def get(self, pdf_path):
        h = hashlib.sha256(pdf_path.read_bytes()).hexdigest()[:20]
        p = self.dir / f"{h}.bin"
        if p.exists():
            return json.loads(self.f.decrypt(p.read_bytes()))
        pages = []
        for i, img in enumerate(convert_from_path(str(pdf_path), dpi=DPI, poppler_path=POPPLER_PATH)):
            r = ocr_page(img)
            pages.append(dict(page=i + 1, rotate=r["rotate"], mean_conf=r["mean_conf"], text=r["text"],
                              words=r["words"], size=r["size"]))
        p.write_bytes(self.f.encrypt(json.dumps(pages).encode()))
        return pages


def render_page(pdf_path, page, rotate=0):
    img = convert_from_path(str(pdf_path), dpi=DPI, first_page=page, last_page=page, poppler_path=POPPLER_PATH)[0]
    return img.rotate(-rotate, expand=True) if rotate else img
