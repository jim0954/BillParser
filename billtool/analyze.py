"""Spending-habit analysis over transactions.csv, standard library only."""
import csv
import re
from collections import Counter, defaultdict
from datetime import date, datetime
from pathlib import Path

from .fileio import csv_unsafe, write_csv

WEEKDAYS = "一二三四五六日"


DATE_FORMATS = ("%Y-%m-%d", "%Y/%m/%d", "%Y.%m.%d", "%m/%d/%Y")


def parse_date(s: str) -> date:
    """ISO dates, plus the forms Excel writes back (2024/1/5) after the user saves the CSV."""
    s = s.strip()
    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            pass
    raise ValueError(f"無法辨識的日期：{s!r}")


def read_csv_rows(path: Path):
    """Our files are UTF-8; Excel re-saves 'CSV' in the Windows code page (cp950)."""
    for enc in ("utf-8-sig", "cp950"):
        try:
            with path.open(encoding=enc, newline="") as f:
                return list(csv.DictReader(f))
        except UnicodeDecodeError:
            continue
    raise ValueError(f"{path.name} 的編碼無法辨識，請另存為「CSV UTF-8」")


def load_transactions(path: Path):
    rows = read_csv_rows(path)
    for r in rows:
        for k, v in r.items():
            if isinstance(v, str):
                r[k] = csv_unsafe(v)
        r["amount"] = float(str(r["amount"]).replace(",", ""))
        r["date"] = parse_date(r["txn_date"])
        r["txn_date"] = r["date"].isoformat()
        last4 = (r.get("card_last4") or "").strip().lstrip("*")
        r["card_last4"] = last4.zfill(4) if last4.isdigit() else last4   # Excel drops leading zeros
    return rows


def load_rules(path: Path):
    if not path.exists():
        return []
    rules = []
    for r in read_csv_rows(path):
        kw, cat = (r.get("keyword") or "").strip(), (r.get("category") or "").strip()
        if kw and cat:
            rules.append((kw.upper(), cat))
    return rules


def categorize(desc: str, rules):
    up = desc.upper()
    return next((cat for kw, cat in rules if kw in up), "未分類")


def merchant_key(desc: str) -> str:
    """Group variants of one merchant: drop spaces, long digit runs and masks."""
    s = desc.split(" / ")[0]                        # drop location: "全聯商城APP / TWN TAIPEI CITY"
    s = s.upper().replace("[REDACTED]", "")
    s = re.sub(r"\d{3,}|[\s*#]", "", s)
    s = re.sub(r"\d{1,2}/\d{1,2}期", "", s)
    return s[:24] or desc


def find_recurring(spend, min_months=3, max_ratio=1.25):
    """Same merchant in >= min_months months, about once a month, with stable amounts."""
    groups = defaultdict(list)
    for r in spend:
        groups[merchant_key(r["description"])].append(r)
    out = []
    for key, rows in groups.items():
        months = {r["date"].strftime("%Y-%m") for r in rows}
        amounts = [r["amount"] for r in rows if r["amount"] > 0]
        if len(months) < min_months or not amounts or len(rows) > len(months) * 1.5:
            continue
        if max(amounts) / min(amounts) <= max_ratio:
            out.append({
                "merchant": max(rows, key=lambda r: r["date"])["description"],
                "months": len(months),
                "avg_amount": round(sum(amounts) / len(amounts)),
                "last_date": max(r["date"] for r in rows).isoformat(),
            })
    return sorted(out, key=lambda x: -x["avg_amount"])


def analyze(rows, rules):
    # Only amounts billed in TWD are added up; 永豐's USD account is listed on its own.
    other = [r for r in rows if r["kind"] != "payment" and (r.get("billed_currency") or "TWD") != "TWD"]
    spend = [r for r in rows if r["kind"] != "payment" and (r.get("billed_currency") or "TWD") == "TWD"]
    for r in spend + other:
        r["category"] = categorize(r["description"], rules)

    by_month = defaultdict(float)
    by_cat = defaultdict(float)
    by_card = defaultdict(float)
    by_weekday = defaultdict(float)
    merch_amt = defaultdict(float)
    merch_cnt = Counter()
    for r in spend:
        by_month[r["date"].strftime("%Y-%m")] += r["amount"]
        by_cat[r["category"]] += r["amount"]
        by_card[f'{r["bank"]} {r["card_last4"] or "?"}'] += r["amount"]
        by_weekday[WEEKDAYS[r["date"].weekday()]] += r["amount"]
        if r["kind"] == "purchase":
            k = merchant_key(r["description"])
            merch_amt[k] += r["amount"]
            merch_cnt[k] += 1

    return {
        "每月消費": sorted(by_month.items()),
        "類別": sorted(by_cat.items(), key=lambda x: -x[1]),
        "卡片": sorted(by_card.items(), key=lambda x: -x[1]),
        "星期": [(d, by_weekday.get(d, 0.0)) for d in WEEKDAYS],
        "商店TOP20": [(k, merch_amt[k], merch_cnt[k]) for k in sorted(merch_amt, key=lambda k: -merch_amt[k])[:20]],
        "固定扣繳候選": find_recurring([r for r in spend if r["kind"] == "purchase"]),
        "外幣消費": [r for r in spend if r["currency"] != "TWD"],
        "分期": [r for r in spend if r["installment"]],
        "外幣帳戶": other,
        "_categorized": spend + other,
    }


def _fmt(n):
    return f"{n:>12,.0f}"


def format_report(res) -> str:
    lines = []
    for title in ("每月消費", "類別", "卡片", "星期"):
        lines.append(f"\n== {title} ==")
        for k, v in res[title]:
            lines.append(f"  {k:<20}{_fmt(v)}")
    lines.append("\n== 商店 TOP20（金額 / 次數） ==")
    for k, amt, cnt in res["商店TOP20"]:
        lines.append(f"  {k:<24}{_fmt(amt)}  x{cnt}")
    lines.append("\n== 固定扣繳候選（連續多月、金額穩定） ==")
    for r in res["固定扣繳候選"]:
        lines.append(f"  {r['merchant']:<24}{_fmt(r['avg_amount'])}  {r['months']} 個月  最近 {r['last_date']}")
    fx = res["外幣消費"]
    lines.append(f"\n== 外幣消費：{len(fx)} 筆，合計 {sum(r['amount'] for r in fx):,.0f} TWD ==")
    by_cur = defaultdict(float)
    for r in res.get("外幣帳戶", []):
        by_cur[r["billed_currency"]] += r["amount"]
    for cur, amt in sorted(by_cur.items()):
        lines.append(f"== 外幣帳戶入帳（未計入上面的台幣統計）：{amt:,.2f} {cur} ==")
    lines.append(f"== 分期：{len(res['分期'])} 筆 ==")
    return "\n".join(lines)


def write_outputs(res, out_dir: Path):
    rows = res["_categorized"]
    cols = [c for c in rows[0] if c != "date"] if rows else []
    write_csv(out_dir / "transactions_categorized.csv", cols,
              ({k: v for k, v in r.items() if k != "date"} for r in rows))
    write_csv(out_dir / "recurring.csv", ["merchant", "months", "avg_amount", "last_date"],
              res["固定扣繳候選"])
