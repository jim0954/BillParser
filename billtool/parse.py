"""Turn statement text into transactions.

The generic parser handles the common Taiwan layout: one transaction per line,
starting with a transaction date (optionally followed by a posting date) and
ending with the TWD amount. Bank-specific parsers can be added to PARSERS; the
first whose `matches()` returns True is used.
"""
import re
from dataclasses import dataclass, asdict, fields
from datetime import date

from .redact import redact

AMT = r"-?\d{1,3}(?:,\d{3})+(?:\.\d{1,2})?-?|-?\d+(?:\.\d{1,2})?-?"
DATE = r"\d{2,4}[/.-]\d{1,2}[/.-]\d{1,2}|\d{1,2}[/.-]\d{1,2}"
FULL_DATE = r"(\d{2,4})\s*[/.\-年]\s*(\d{1,2})\s*[/.\-月]\s*(\d{1,2})"

TXN_LINE = re.compile(
    rf"^\s*(?P<d1>{DATE})\s+(?:(?P<d2>{DATE})\s+)?(?P<desc>.+?)\s+"
    rf"(?:(?P<cur>[A-Z]{{3}})\s+(?P<famt>{AMT})\s+)?(?P<amt>{AMT})\s*$"
)
CARD_LINE = re.compile(r"(?:[\dXx*]{4}[- ]?){3}(\d{4})(?!\d)|末四碼\D{0,5}(\d{4})(?!\d)")
STMT_DATE = re.compile(rf"(?:結帳日|帳單日)(?:期)?\s*[:：]?\s*{FULL_DATE}")
TOTAL = re.compile(rf"(?:本期新增款項|本期新增消費|本期消費金額|本期新增金額)[^\d\-]*({AMT})")
INSTALLMENT = re.compile(r"(\d{1,2})\s*/\s*(\d{1,2})\s*期")
FILENAME_YM = re.compile(r"(20\d{2})[-_]?(0[1-9]|1[0-2])|(1\d{2})[-_]?(0[1-9]|1[0-2])")

SUMMARY_WORDS = ("本期", "應繳", "上期", "前期", "合計", "小計", "總計", "最低")
PAYMENT_WORDS = ("繳款", "還款", "感謝您")
FEE_WORDS = ("利息", "手續費", "年費", "違約金", "循環")
REFUND_WORDS = ("退貨", "退款", "取消", "折讓")


@dataclass
class Transaction:
    bank: str
    source_file: str
    statement_date: str
    card_last4: str
    txn_date: str
    post_date: str
    description: str
    amount: float
    currency: str
    foreign_amount: str
    kind: str          # purchase / refund / fee / payment
    installment: str

    @classmethod
    def columns(cls):
        return [f.name for f in fields(cls)]

    def row(self):
        return asdict(self)


def parse_amount(s: str) -> float:
    s = s.replace(",", "")
    neg = s.endswith("-") or s.startswith("-")
    value = float(s.strip("-"))
    return -value if neg else value


def _year(y: int) -> int:
    return y + 1911 if y < 1000 else y


def to_date(token: str, ref: date | None) -> date:
    parts = [int(p) for p in re.split(r"[/.\-]", token)]
    if len(parts) == 3:
        return date(_year(parts[0]), parts[1], parts[2])
    if ref is None:
        raise ValueError("MM/DD date without statement date")
    m, d = parts
    return date(ref.year - (1 if m > ref.month else 0), m, d)


def find_statement_date(text: str, filename: str) -> date | None:
    m = STMT_DATE.search(text)
    if m:
        try:
            return date(_year(int(m.group(1))), int(m.group(2)), int(m.group(3)))
        except ValueError:
            pass
    m = FILENAME_YM.search(filename)
    if m:
        y, mo = (m.group(1), m.group(2)) if m.group(1) else (m.group(3), m.group(4))
        return date(_year(int(y)), int(mo), 28)
    return None


def find_total(text: str) -> float | None:
    m = TOTAL.search(text)
    return parse_amount(m.group(1)) if m else None


def classify(desc: str, amount: float) -> str:
    if any(w in desc for w in PAYMENT_WORDS):
        return "payment"
    if any(w in desc for w in FEE_WORDS):
        return "fee"
    if amount < 0 or any(w in desc for w in REFUND_WORDS):
        return "refund"
    return "purchase"


class GenericParser:
    name = "generic"

    def matches(self, text: str) -> bool:
        return True

    def parse(self, text, *, bank, source_file, stmt_date, words=()):
        txns = []
        card = ""
        ref = stmt_date
        for line in text.splitlines():
            m = TXN_LINE.match(line)
            if not m:
                c = CARD_LINE.search(line)
                if c and ("卡" in line or re.search(r"[Xx*]{4}", line)):
                    card = c.group(1) or c.group(2)
                continue
            desc = m.group("desc").strip()
            if any(w in desc for w in SUMMARY_WORDS):
                continue
            try:
                d1 = to_date(m.group("d1"), ref)
                d2 = to_date(m.group("d2"), ref) if m.group("d2") else None
            except ValueError:
                continue
            amount = parse_amount(m.group("amt"))
            kind = classify(desc, amount)
            if kind == "refund" and amount > 0:
                amount = -amount
            inst = INSTALLMENT.search(desc)
            txns.append(Transaction(
                bank=bank,
                source_file=source_file,
                statement_date=stmt_date.isoformat() if stmt_date else "",
                card_last4=card,
                txn_date=d1.isoformat(),
                post_date=d2.isoformat() if d2 else "",
                description=redact(desc, words),
                amount=amount,
                currency=m.group("cur") or "TWD",
                foreign_amount=m.group("famt") or "",
                kind=kind,
                installment=f"{inst.group(1)}/{inst.group(2)}" if inst else "",
            ))
        return txns


PARSERS = [GenericParser()]


def parse_statement(text, *, bank, source_file, words=()):
    """Return (transactions, statement_date, total_on_statement, parser_name)."""
    stmt_date = find_statement_date(text, source_file)
    parser = next(p for p in PARSERS if p.matches(text))
    txns = parser.parse(text, bank=bank, source_file=source_file, stmt_date=stmt_date, words=words)
    return txns, stmt_date, find_total(text), parser.name


def reconcile(txns, total):
    """Compare parsed new charges (everything except payments) with the statement total."""
    parsed = round(sum(t.amount for t in txns if t.kind != "payment"), 2)
    if not txns:
        return "NO_TXN", parsed
    if total is None:
        return "NO_TOTAL", parsed
    return ("OK" if abs(parsed - total) <= 1 else "MISMATCH"), parsed
