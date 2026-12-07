"""Dev helper: python -m scripts.q "SQL" """
import sys
from fha import db
for r in db.connect().execute(sys.argv[1]).fetchall():
    print(" | ".join(str(x)[:int(sys.argv[2]) if len(sys.argv) > 2 else 200] for x in r))
