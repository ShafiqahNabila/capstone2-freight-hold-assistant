"""Pre-run OCR for all scanned PDFs (fills the encrypted cache). Optional: build does it too."""
import sys
from concurrent.futures import ProcessPoolExecutor
from fha import config
from fha.ingest.ocr import OcrCache

def one(p):
    OcrCache().get(p); return p.name

if __name__ == "__main__":
    files = sorted((config.EXPORTS_DIR / "documents").glob("scan_*.pdf"))
    with ProcessPoolExecutor(int(sys.argv[1]) if len(sys.argv) > 1 else 2) as ex:
        for i, n in enumerate(ex.map(one, files)):
            print(i + 1, n, flush=True)
