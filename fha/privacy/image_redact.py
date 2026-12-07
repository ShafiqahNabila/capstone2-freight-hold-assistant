"""Image side of the privacy gateway.

Design rule: page images are NEVER sent to a model. They are OCR'd locally and
only masked text moves on. This module makes redacted page images for staff
screens and for any future vision use:

* ID card copies          -> whole page blacked out
* words that the text gateway would mask (names, phones, e-mails, IC numbers,
  bank accounts, addresses) -> black box over the word
* signature lines         -> band around the 'Signed / signature' line (the scribble
                             sits above the printed name)
* handwriting             -> low-confidence, larger-than-body-text words (OCR of
                             handwriting is poor, so we redact by shape, not by content)

  python -m fha.privacy.image_redact <scan_file.pdf> [...]   -> var/redacted/*.png
"""
import re
import statistics
import sys

from PIL import ImageDraw

from .. import config
from ..ingest.documents import classify_page
from ..ingest.ocr import OcrCache, render_page

SIG = re.compile(r"(?i)sign(ed|ature)")


def redact_page(img, page, gw):
    d = ImageDraw.Draw(img)
    W, H = img.size
    if classify_page(page["text"]) == "ID_CARD":
        d.rectangle([0, 0, W, H], fill="black")
        d.text((40, 40), "ID CARD COPY - REDACTED BY PRIVACY GATEWAY", fill="white")
        return img, {"id_card": 1}
    words = page["words"]
    if not words:
        return img, {}
    med_h = statistics.median([w["h"] for w in words]) or 10
    lines = {}
    for w in words:
        lines.setdefault(tuple(w["line"]), []).append(w)
    stats = {"pii_words": 0, "signature": 0, "handwriting": 0}
    for ws in lines.values():
        ws.sort(key=lambda w: w["x"])
        text = " ".join(w["t"] for w in ws)
        masked = gw.mask(text, mask_customers=False).text
        keep = set(re.findall(r"\S+", masked))
        for w in ws:
            if w["t"] not in keep:
                d.rectangle([w["x"] - 2, w["y"] - 2, w["x"] + w["w"] + 2, w["y"] + w["h"] + 2], fill="black")
                stats["pii_words"] += 1
        if SIG.search(text):
            x0 = min(w["x"] for w in ws)
            y = min(w["y"] for w in ws)
            h = max(w["h"] for w in ws)
            d.rectangle([x0 - 4, y - int(3.5 * h), W, y + h + 4], fill="black")
            stats["signature"] += 1
    for w in words:
        if 0 <= w["c"] < 45 and w["h"] > 1.3 * med_h:
            d.rectangle([w["x"] - 3, w["y"] - 3, w["x"] + w["w"] + 3, w["y"] + w["h"] + 3], fill="black")
            stats["handwriting"] += 1
    return img, stats


def redact_pdf(pdf_path, gw):
    out = config.VAR_DIR / "redacted"
    out.mkdir(exist_ok=True)
    res = []
    for page in OcrCache().get(pdf_path):
        img = render_page(pdf_path, page["page"], page["rotate"])
        img, st = redact_page(img, page, gw)
        p = out / f"{pdf_path.stem}_p{page['page']}.png"
        img.save(p)
        res.append((p, st))
    return res


if __name__ == "__main__":
    from ..worker.tickets import gateway
    g = gateway()
    for name in sys.argv[1:]:
        for p, st in redact_pdf(config.EXPORTS_DIR / "documents" / name, g):
            print(p.name, st)
