#!/usr/bin/env python3
"""מקבל את invoices.json שהסוכן מילא מהמייל, ומפיק: סיכום, טבלה לרואה החשבון, ודף מונפש.

  python3 report.py ~/חשבוניות-2026/invoices.json [--open]

כל שורה ב-invoices.json:
  {"id": "...", "date": "2026-12-20", "vendor": "fast-servers", "amount": 55.46, "currency": "ILS",
   "vat": 8.46, "category": "אחסון ודומיינים", "kind": "expense", "file": "pdf/2026-12-20_fast-servers.pdf",
   "link": "https://mail.google.com/...", "review": null, "note": ""}

kind: expense (שילמת), income (מסמך שהוצאת ללקוח), skip (תזכורת, פרסומת, כפילות).
amount = הסכום הכולל ששולם, כולל מע"מ, או null אם לא נמצא. vat = המע"מ שכתוב במסמך (גם 0), או null.
review = סיבה קצרה לבדיקה עם רואה החשבון ("אישי?", "תרומה", "על שם אחר"), או null.
שורה בלי סכום או עם review נכנסת לטבלה, אבל לא לסכום הראשי.
"""
from __future__ import annotations

import base64
import csv
import json
import sys
import urllib.request
import webbrowser
from collections import defaultdict
from datetime import date, datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
ASSETS = HERE / "assets"
FALLBACK_RATES = {"ILS": 1.0, "USD": 3.33, "EUR": 3.56, "GBP": 4.25}
MONTHS = ["ינואר", "פברואר", "מרץ", "אפריל", "מאי", "יוני", "יולי", "אוגוסט", "ספטמבר",
          "אוקטובר", "נובמבר", "דצמבר"]
DISCLAIMER = ("הסיכום נבנה אוטומטית מהמיילים, והוא לא ייעוץ מס. מה מוכר כהוצאה ובאיזה שיעור "
              "תלוי בעסק שלך: את התיקייה והטבלה מעבירים לרואה החשבון, והוא מחליט.")


def rates() -> tuple[dict, str]:
    """שערים יציגים מבנק ישראל (ממשק ציבורי, בלי מפתח). בלי רשת: שערים קבועים, ואומרים את זה."""
    try:
        url = "https://boi.org.il/PublicApi/GetExchangeRates?asJson=true"
        with urllib.request.urlopen(url, timeout=10) as r:
            data = json.load(r)
        out = {"ILS": 1.0}
        for row in data["exchangeRates"]:
            out[row["key"]] = float(row["currentExchangeRate"]) / float(row.get("unit") or 1)
        return out, f"שער יציג של בנק ישראל, {data['exchangeRates'][0]['lastUpdate'][:10]}"
    except Exception:
        return FALLBACK_RATES, "שער משוער (לא הייתה גישה לבנק ישראל)"


def load(path: Path) -> list[dict]:
    rows = json.loads(path.read_text(encoding="utf-8"))
    seen, out = set(), []
    for r in rows:
        key = r.get("id") or (r.get("vendor"), r.get("date"), r.get("amount"))
        if key in seen:
            continue
        seen.add(key)
        out.append(r)
    return out


# מנוי = תוכנה, אחסון או תקשורת שחוזרים כל חודש באותו סכום. שכירות וועד בית הם הוצאה קבועה, לא "מנוי".
SUB_CATS = {"תוכנה ומנויים", "אחסון ודומיינים", "טלפון ואינטרנט"}


def summarize(rows: list[dict], year: int) -> dict:
    fx, fx_note = rates()
    exp = []
    for r in rows:
        if r.get("kind") != "expense":
            continue
        cur = (r.get("currency") or "ILS").upper()
        has_amount = r.get("amount") not in (None, "")
        ils = round(float(r["amount"]) * fx.get(cur, FALLBACK_RATES.get(cur, 1.0)), 2) if has_amount else None
        vat = r.get("vat")
        review = r.get("review") or (None if has_amount else "סכום חסר")
        exp.append({**r, "currency": cur, "ils": ils, "review": review,
                    "vat": round(float(vat), 2) if vat not in (None, "") and cur == "ILS" else None,
                    "month": int(r["date"][5:7])})
    exp.sort(key=lambda r: r["date"])

    # הסכום הראשי = רק הוצאות ברורות: יש סכום, ואין סימן לבדיקה.
    clear = [r for r in exp if r["ils"] is not None and not r.get("review")]
    review = [r for r in exp if r.get("review")]

    total = round(sum(r["ils"] for r in clear), 2)
    vat_total = round(sum(r["vat"] or 0 for r in clear), 2)
    by_month = [0.0] * 12
    by_cat, by_vendor = defaultdict(float), defaultdict(float)
    months_of, amounts_of, cat_of = defaultdict(set), defaultdict(list), {}
    for r in clear:
        by_month[r["month"] - 1] += r["ils"]
        by_cat[r.get("category") or "אחר"] += r["ils"]
        by_vendor[r["vendor"]] += r["ils"]
        months_of[r["vendor"]].add(r["month"])
        amounts_of[r["vendor"]].append(float(r["amount"]))
        cat_of[r["vendor"]] = r.get("category")

    # מנוי: 3 חודשים לפחות, סכום קבוע (עד 15% הבדל במטבע המקורי), בקטגוריה של תוכנה/אחסון/תקשורת.
    def steady(v: str) -> bool:
        a = sorted(amounts_of[v])
        mid = a[len(a) // 2]
        return mid > 0 and sum(1 for x in a if abs(x - mid) <= 0.15 * mid) >= 0.8 * len(a)

    # פעיל = חויב בחודש האחרון שיש עליו נתונים, או בחודש שלפניו. מנוי שבוטל באמצע השנה לא נספר ב"בחודש".
    latest = max((r["month"] for r in clear), default=12)
    subs = sorted(
        ({"vendor": v, "months": len(m), "total": round(by_vendor[v], 2),
          "monthly": round(by_vendor[v] / len(m), 2), "active": max(m) >= latest - 1}
         for v, m in months_of.items() if len(m) >= 3 and cat_of.get(v) in SUB_CATS and steady(v)),
        key=lambda s: (not s["active"], -s["monthly"]))

    reasons = defaultdict(int)
    for r in review:
        reasons[r["review"]] += 1

    return {
        "year": year,
        "generated": datetime.now().strftime("%d.%m.%Y %H:%M"),
        "count": len(clear),
        "files": sum(1 for r in exp if r.get("file")),
        "total": total,
        "vat": vat_total,
        "vendors": len(by_vendor),
        "review_count": len(review),
        "review_total": round(sum(r["ils"] or 0 for r in review), 2),
        "review_reasons": sorted(reasons.items(), key=lambda x: -x[1]),
        "by_month": [{"name": MONTHS[i], "ils": round(v, 2)} for i, v in enumerate(by_month)],
        "by_category": [{"name": k, "ils": round(v, 2)} for k, v in sorted(by_cat.items(), key=lambda x: -x[1])],
        "top_vendors": [{"name": k, "ils": round(v, 2)} for k, v in sorted(by_vendor.items(), key=lambda x: -x[1])[:8]],
        "subscriptions": subs,
        "subs_total": round(sum(s["total"] for s in subs), 2),
        "subs_monthly": round(sum(s["monthly"] for s in subs if s["active"]), 2),  # כמה עולים היום המנויים הפעילים
        "subs_active": sum(1 for s in subs if s["active"]),
        "income_docs": sum(1 for r in rows if r.get("kind") == "income"),
        "skipped": sum(1 for r in rows if r.get("kind") == "skip"),
        "fx_note": fx_note,
        "disclaimer": DISCLAIMER,
        "rows": [{k: r.get(k) for k in ("date", "vendor", "ils", "amount", "currency", "vat", "category", "file",
                                        "review", "link")} for r in exp],
    }


def write_csv(summary: dict, out: Path) -> Path:
    path = out / f"הוצאות-{summary['year']}-לרואה-החשבון.csv"
    with path.open("w", encoding="utf-8-sig", newline="") as f:  # BOM: אקסל פותח עברית נכון
        w = csv.writer(f)
        w.writerow(["תאריך", "ספק", "קטגוריה", "סכום מקורי", "מטבע", 'סכום בש"ח', 'מע"מ במסמך', "קובץ",
                    "לבדיקה", "קישור למייל"])
        for r in summary["rows"]:
            w.writerow([r["date"], r["vendor"], r["category"] or "אחר",
                        r["amount"] if r["amount"] not in (None, "") else "", r["currency"],
                        r["ils"] if r["ils"] is not None else "", r["vat"] if r["vat"] is not None else "",
                        r["file"] or "", r["review"] or "", r["link"] or ""])
        w.writerow([])
        w.writerow(['סה"כ הוצאות ברורות', "", "", "", "", summary["total"], summary["vat"], "", "", ""])
        if summary["review_count"]:
            w.writerow([f'לבדיקה ({summary["review_count"]} שורות, הסכומים הידועים)', "", "", "", "",
                        summary["review_total"], "", "", "", ""])
    return path


def build_page(summary: dict, out: Path) -> Path:
    html = (ASSETS / "result.html").read_text(encoding="utf-8")
    font = lambda n: base64.b64encode((ASSETS / "fonts" / n).read_bytes()).decode()
    data = json.dumps(summary, ensure_ascii=False).replace("</", "<\\/")
    html = (html.replace("__FONT_HE__", font("Heebo-hebrew.woff2"))
                .replace("__FONT_LA__", font("Heebo-latin.woff2"))
                .replace("__FONT_BLACK__", font("NotoSansHebrew-Black.woff2"))
                .replace("__YEAR__", str(summary["year"]))
                .replace("/*__DATA__*/null", data))
    path = out / "result.html"
    path.write_text(html, encoding="utf-8")
    return path


def shekel(n: float) -> str:
    return f"{n:,.0f} ₪"


def main() -> None:
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    if not args:
        sys.exit(__doc__)
    src = Path(args[0]).expanduser().resolve()
    rows = load(src)
    years = [int(r["date"][:4]) for r in rows if r.get("date")]
    year = max(set(years), key=years.count) if years else date.today().year
    s = summarize(rows, year)
    out = src.parent
    (out / "summary.json").write_text(json.dumps(s, ensure_ascii=False, indent=1), encoding="utf-8")
    table = write_csv(s, out)
    page = build_page(s, out)

    print(f"\n=== התוצאה: {year} ===")
    print(f"נמצאו {s['count']} חשבוניות הוצאה מ-{s['vendors']} ספקים · סה\"כ {shekel(s['total'])}")
    if s["vat"]:
        print(f'מע"מ שמופיע בחשבוניות ישראליות: {shekel(s["vat"])}')
    print("הקטגוריות הגדולות: " + " · ".join(f"{c['name']} {shekel(c['ils'])}" for c in s["by_category"][:3]))
    if s["subscriptions"]:
        print(f"מנויים פעילים: {s['subs_active']}, ביחד {shekel(s['subs_monthly'])} בחודש. "
              f"על כל המנויים ({len(s['subscriptions'])}) שולמו השנה {shekel(s['subs_total'])}")
    if s["review_count"]:
        why = ", ".join(f"{k} {n}" for k, n in s["review_reasons"])
        extra = f", בסכום ידוע של {shekel(s['review_total'])}" if s["review_total"] else ""
        print(f"לבדיקה עם רואה החשבון: {s['review_count']} שורות{extra} ({why}). הן בטבלה, לא בסכום הראשי.")
    print(f"קבצי PDF שנשמרו: {s['files']}")
    if s["income_docs"]:
        print("מסמכים שהעסק שלך הוציא ללקוחות לא נספרו כהוצאה.")
    print(f"המרת מטבע: {s['fx_note']}")
    print(s["disclaimer"])
    print(f"\nהטבלה: {table}\nהדף: {page}")
    if "--open" in sys.argv:
        webbrowser.open(page.as_uri())


if __name__ == "__main__":
    main()
