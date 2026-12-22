#!/usr/bin/env python3
"""מוסיף שורות ל-invoices.json, בלי כפילויות, ומעתיק את קובצי ה-PDF לתיקייה עם שם מסודר.

  python3 add.py ~/חשבוניות-2026 < rows.json
  python3 add.py ~/חשבוניות-2026 --status

rows.json = מערך של שורות. שדה אופציונלי "src": הנתיב שבו כלי ההורדה של המייל שמר את ה-PDF.
הקובץ מועתק ל-pdf/<תאריך>_<ספק>_<סכום>.pdf, ושדה file מתעדכן. שורה עם id שכבר קיים מחליפה את הישנה.
"""
from __future__ import annotations

import json
import re
import shutil
import sys
from pathlib import Path

KINDS = {"expense", "income", "skip"}


def safe(s: str) -> str:
    s = re.sub(r"[^\w\u0590-\u05FF.-]+", "-", str(s or "")).strip("-")
    return s[:40] or "ספק"


def main() -> None:
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    out = Path(sys.argv[1]).expanduser().resolve()
    out.mkdir(parents=True, exist_ok=True)
    db = out / "invoices.json"
    rows = json.loads(db.read_text(encoding="utf-8")) if db.exists() else []
    by_id = {r["id"]: r for r in rows if r.get("id")}

    if "--status" not in sys.argv:
        new = json.load(sys.stdin)
        if isinstance(new, dict):
            new = [new]
        for r in new:
            if not r.get("id") or r.get("kind") not in KINDS:
                print(f"  דילגתי על שורה בלי id או עם kind לא מוכר: {r.get('vendor')}", file=sys.stderr)
                continue
            if r.get("kind") == "expense" and r.get("amount") not in (None, ""):
                r["amount"] = float(str(r["amount"]).replace(",", ""))
            src = r.pop("src", None)
            if src and Path(src).expanduser().exists():
                (out / "pdf").mkdir(exist_ok=True)
                amount = f"{r['amount']:.0f}" if isinstance(r.get("amount"), float) else "0"
                name = f"{r.get('date', '')}_{safe(r.get('vendor'))}_{amount}.pdf"
                dst = out / "pdf" / name
                n = 2
                while dst.exists() and by_id.get(r["id"], {}).get("file") != f"pdf/{dst.name}":
                    dst = out / "pdf" / name.replace(".pdf", f"_{n}.pdf")
                    n += 1
                shutil.copyfile(Path(src).expanduser(), dst)
                r["file"] = f"pdf/{dst.name}"
            elif by_id.get(r["id"], {}).get("file") and not r.get("file"):
                r["file"] = by_id[r["id"]]["file"]
            by_id[r["id"]] = r
        rows = sorted(by_id.values(), key=lambda r: r.get("date", ""))
        db.write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")

    exp = [r for r in rows if r.get("kind") == "expense"]
    missing = [r for r in exp if r.get("amount") in (None, "")]
    print(f"עד עכשיו: {len(exp)} הוצאות, {sum(1 for r in rows if r.get('kind') == 'income')} מסמכי הכנסה, "
          f"{sum(1 for r in rows if r.get('kind') == 'skip')} דילוגים · {sum(1 for r in exp if r.get('file'))} קבצים")
    if missing:
        print(f"חסר סכום ב-{len(missing)}: " + ", ".join(r["id"] for r in missing[:15]))


if __name__ == "__main__":
    main()
