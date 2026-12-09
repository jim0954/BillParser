"""聯徵（JCIC）當事人綜合信用報告: the credit card sections only.

表 K1 信用卡持卡紀錄 -> one row per card.
表 K2 信用卡戶帳款資訊 -> one row per card account per month.
Loans, enquiries and the credit score are left out on purpose.

The report is printed with a watermark of digits and "R" that pdfplumber mixes
into the table rows ("20元" where the report says "0元"). pdfio removes it before
the text gets here; the checks below catch what slips through.
"""
import re
from collections import Counter
from dataclasses import asdict, dataclass, field
from datetime import date

from . import banks

MARK = "當事人綜合信用報告"
ROC_DATE = r"\d{2,3}/\d{1,2}/\d{1,2}"
MONEY = r"-?[\d,]+"
# A real amount: "1,234" or "1234", never "7,0607" (a watermark digit got into it).
VALID_MONEY = re.compile(r"-?(?:\d{1,3}(?:,\d{3})+|\d+)")

CARD_ROW = re.compile(rf"^(?P<issuer>\S+)\s+(?P<card>.+?)\s+(?P<issued>{ROC_DATE})"
                      rf"(?:\s+(?P<stopped>{ROC_DATE}))?\s+(?P<status>\S+)\s*$")
MONTH_ROW = re.compile(
    rf"^(?P<date>{ROC_DATE})\s+(?P<issuer>\S+)\s+(?P<card>.+?)\s+(?P<limit>{MONEY})元"
    rf"\s+(?P<due>{MONEY})元\s+(?P<unpaid>{MONEY})元"
    rf"(?:\s+(?P<pay>\S+?))?\s+(?P<cash>有|無)(?:\s+(?P<rest>.*?))?\s*$")
TOTAL = re.compile(rf"信用卡帳款總餘額\s+({MONEY})元")
PRINTED = re.compile(r"印表時間\D{0,4}?(?<!\d)(\d{2,3})/(\d{1,2})/(\d{1,2})")
# Short CJK lines around a row are the wrapped 上期繳款狀況 cell: "全額繳 / 清-無遲 / 延".
FRAGMENT = re.compile(r"^[一-鿿]{1,6}$")
NOISE = re.compile(r"^[R\d\s]{0,6}$")       # watermark left on a line of its own

CARD_COLUMNS = ["report_date", "issuer", "bank", "card_name", "card_type", "issue_date",
                "stop_date", "status"]
MONTH_COLUMNS = ["report_date", "statement_date", "issuer", "bank", "card_name", "credit_limit",
                 "amount_due", "not_yet_due", "last_payment", "cash_advance", "debt_status",
                 "statement_amount_due", "check", "note"]


def is_report(texts) -> bool:
    return any(MARK in t for t in texts)


def _iso(roc: str) -> str:
    y, m, d = (int(x) for x in roc.split("/"))
    try:
        return date(y + 1911 if y < 1911 else y, m, d).isoformat()
    except ValueError:
        return ""


def _money(s: str):
    """(amount, ok): ok is False when the digits cannot be a printed amount."""
    s = s.strip()
    return float(s.replace(",", "")), bool(VALID_MONEY.fullmatch(s))


def report_date(texts) -> str:
    found = Counter(_iso("/".join(m.groups())) for t in texts for m in PRINTED.finditer(t))
    found.pop("", None)
    return found.most_common(1)[0][0] if found else ""


def _bank(issuer: str) -> str:
    return banks.from_text(issuer) or issuer


@dataclass
class Report:
    report_date: str = ""
    cards: list = field(default_factory=list)
    months: list = field(default_factory=list)
    stated_total: float | None = None
    problems: list = field(default_factory=list)

    def computed_total(self):
        """What 表K2's 信用卡帳款總餘額 should be: per card account, its newest month
        within the last two months, 本期應付帳款 + 未到期待付款, unless the debt is closed."""
        latest = {}
        for m in self.months:
            key = (m["issuer"], m["card_name"])
            if key not in latest or m["statement_date"] > latest[key]["statement_date"]:
                latest[key] = m
        newest = max((m["statement_date"] for m in self.months), default="")
        cutoff = _months_back(self.report_date or newest, 2)
        return sum(m["amount_due"] + m["not_yet_due"] for m in latest.values()
                   if m["statement_date"] >= cutoff and not m["debt_status"])


def _months_back(iso: str, n: int) -> str:
    if not iso:
        return ""
    y, m = int(iso[:4]), int(iso[5:7]) - n
    while m < 1:
        y, m = y - 1, m + 12
    return f"{y:04d}-{m:02d}-01"


def _section(lines, start, end):
    """Lines after a line containing `start`, up to one containing `end` (or the end)."""
    out, inside = [], False
    for line in lines:
        if start in line:
            inside = True
            continue
        if inside and end and end in line:
            break
        if inside:
            out.append(line)
    return out


def parse(texts) -> Report:
    rep = Report(report_date=report_date(texts))
    lines = [ln.strip() for t in texts for ln in t.splitlines()]
    lines = [ln for ln in lines if not NOISE.fullmatch(ln)]

    for line in _section(lines, "信用卡持卡紀錄", "信用卡戶帳款資訊"):
        m = CARD_ROW.match(line)
        if not m or "發卡日期" in line:
            continue
        card = m["card"]
        kind = re.search(r"(正卡|附卡)$", card)
        rep.cards.append({
            "report_date": rep.report_date, "issuer": m["issuer"], "bank": _bank(m["issuer"]),
            "card_name": card[:kind.start()].strip() if kind else card,
            "card_type": kind.group(1) if kind else "",
            "issue_date": _iso(m["issued"]), "stop_date": _iso(m["stopped"]) if m["stopped"] else "",
            "status": m["status"]})

    total = next((TOTAL.search(ln) for ln in lines if TOTAL.search(ln)), None)
    if total:
        rep.stated_total, ok = _money(total.group(1))
        if not ok:
            rep.problems.append(f"帳款總餘額 {total.group(1)} 不是正常金額")
    elif any("信用卡戶帳款資訊" in ln for ln in lines):
        rep.problems.append("找不到信用卡帳款總餘額")

    # Rows, and the payment-status fragments found before each row and after the last.
    rows, between, pending = [], [], []
    for line in _section(lines, "信用卡戶帳款資訊", "說明"):
        m = MONTH_ROW.match(line)
        if m:
            rows.append(m)
            between.append(pending)
            pending = []
        elif FRAGMENT.fullmatch(line):
            pending.append(line)
        elif re.match(ROC_DATE, line):
            rep.problems.append(f"無法解析的帳款列：{line}")
    between.append(pending)

    for i, m in enumerate(rows):
        before = list(between[i])
        after = list(between[i + 1]) if i + 1 < len(between) else []
        head = _split(before, from_end=True)
        tail = _split(after, from_end=False)
        pay = "".join(head + [m["pay"] or ""] + tail)
        note = []
        amounts = {}
        for k, col in (("limit", "credit_limit"), ("due", "amount_due"), ("unpaid", "not_yet_due")):
            amounts[col], ok = _money(m[k])
            if not ok:
                note.append(f"{col} {m[k]} 疑似被浮水印干擾")
        rest = (m["rest"] or "").split()
        rep.months.append({
            "report_date": rep.report_date, "statement_date": _iso(m["date"]),
            "issuer": m["issuer"], "bank": _bank(m["issuer"]), "card_name": m["card"],
            **amounts, "last_payment": pay, "cash_advance": m["cash"],
            "debt_status": " ".join(rest), "statement_amount_due": "", "check": "",
            "note": "；".join(note)})
        rep.problems.extend(note)

    if rep.stated_total is not None and rep.months:
        computed = rep.computed_total()
        if abs(computed - rep.stated_total) > 1:
            rep.problems.append(f"帳款總餘額：報告寫 {rep.stated_total:g}，明細算出 {computed:g}")
    return rep


def _split(frags, from_end):
    """Fragments between two rows belong partly to each. The row above takes the
    ones that finish its cell ("延"), the row below the ones that start its cell."""
    if not frags:
        return []
    if from_end:
        # The last fragment starts the next row's cell, unless it is only a tail.
        return [] if _is_tail(frags[-1]) else [frags[-1]]
    # The first fragment finishes this row's cell if it is a tail, or if there are two.
    if _is_tail(frags[0]) or len(frags) >= 2:
        return [frags[0]]
    return []


def _is_tail(frag: str) -> bool:
    return frag.startswith("延") or frag in ("款", "現金", "繳")


def check_against_statements(rep: Report, stmts):
    """Fill statement_amount_due/check: the bank's 本期應繳 for the same bank and month."""
    dues = {}
    for s in stmts:
        if s.get("amount_due") in ("", None) or not s.get("statement_date"):
            continue
        key = (s["bank"], s["statement_date"][:7])
        dues[key] = dues.get(key, 0) + float(s["amount_due"])
    jcic = Counter()
    for m in rep.months:
        jcic[(m["bank"], m["statement_date"][:7])] += m["amount_due"]
    for m in rep.months:
        key = (m["bank"], m["statement_date"][:7])
        if key not in dues:
            m["check"] = "沒有帳單"
            continue
        m["statement_amount_due"] = dues[key]
        m["check"] = "一致" if abs(dues[key] - jcic[key]) <= 1 else "不一致"


def as_dict(rep: Report) -> dict:
    return asdict(rep)
