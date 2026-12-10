"""Hämtar senaste 5-minutersdata, lägger till i den incheckade historiken och skriver tillbaka den.
Körs dagligen av .github/workflows/intraday.yml (och går att köra för hand)."""
import os
import tempfile

os.environ.setdefault("ANALYST_DB", os.path.join(tempfile.mkdtemp(), "i.db"))
from analyst import db, intraday  # noqa: E402

db.init()
print("seed in:", intraday.import_seed())
print("nya:", intraday.collect())
print("seed ut:", intraday.export_seed())
for it in intraday.status()["items"]:
    print(it["sym"], it["days"], "dagar", it["from"], "→", it["to"])
