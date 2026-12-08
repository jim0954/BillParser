"""Turn statement text into transactions.

The generic parser handles the common Taiwan layout: one transaction per line,
starting with a transaction date (optionally followed by a posting date) and
ending with the TWD amount. Bank-specific parsers can be added to PARSERS; the
first whose `matches()` returns True is used.
"""
import calendar
import re
import unicodedata
from dataclasses import dataclass, asdict, fields
from datetime import date

from .redact import redact

AMT = r"-?\d{1,3}(?:,\d{3})+(?:\.\d{1,2})?-?|-?\d+(?:\.\d{1,2})?-?"
DATE = r"\d{2,4}[/.-]\d{1,2}[/.-]\d{1,2}|\d{1,2}[/.-]\d{1,2}"
FULL_DATE = r"(\d{2,4})\s*[/.\-年]\s*(\d{1,2})\s*[/.\-月]\s*(\d{1,2})"

# Only real currency codes, so merchant text such as "MRT 1" is not read as foreign currency.
CURRENCIES = ("USD|JPY|EUR|GBP|HKD|CNY|RMB|KRW|SGD|AUD|CAD|NZD|THB|MYR|PHP|IDR|VND|INR|"
              "CHF|SEK|NOK|DKK|MOP|AED|TRY|MXN|BRL|ZAR")
# One transaction per line:
#   dates, optional card column (永豐), description,
#   optional foreign "USD -1.00", optional "TWD" (玉山), TWD amount,
#   optional installment balance left (永豐), optional location "TW" / "1005 US USD 20.00" (台新)
_TXN_HEAD = rf"^\s*(?P<d1>{DATE})\s+(?:(?P<d2>{DATE})\s+)?(?:(?P<card>\d{{4}})\s+(?=\S))?"
_TXN_TAIL = (
    rf"(?:(?P<cur>{CURRENCIES})\s+(?P<famt>{AMT})\s+)?(?:(?:TWD|NTD|NT\$)\s*)?(?P<amt>{AMT})"
    rf"(?:\s+(?P<amt2>{AMT})(?!\s+[A-Z]{{2}}\b))?"
    rf"(?:\s+(?:\d{{4}}\s+)?[A-Z]{{2}}(?:\s+(?P<cur2>{CURRENCIES})\s+(?P<famt2>{AMT}))?)?\s*$"
)
TXN_LINE = re.compile(_TXN_HEAD + r"(?P<desc>.+?)\s+" + _TXN_TAIL)
# Dates and amount with no description: a multi-line description cell was split around
# this line (台新). The description is the line above plus the line below.
BARE_LINE = re.compile(_TXN_HEAD + r"(?P<desc>)" + _TXN_TAIL)
CARD_LINE = re.compile(
    r"(?:[\dXx*]{4}[- ]?){3}(\d{4})(?!\d)"                       # 4311-XXXX-XXXX-1234
    r"|[\dXx*]{4}[- ]?[\dXx*]{6}[- ]?[\dXx*](\d{4})(?!\d)"       # AMEX 3712-XXXXXX-X1234
    r"|末[四4]碼\D{0,5}(\d{4})(?!\d)"                            # 末四碼 1234 / 末4碼 1234
    r"|[Xx*]{4,}[- ]?(\d{4})(?!\d)"                               # ****1234
)
STMT_DATE = re.compile(rf"(?:結帳日|帳單日)(?:期)?\s*[:：]?\s*{FULL_DATE}")
# Same line only, and the amount must not continue as a phone number ("0800-123-456").
def _labelled(labels):
    """Amount on the same line after a label; not the start of a phone number ("0800-123")."""
    return re.compile(rf"(?:{labels})[^\d\-\n]{{0,30}}?({AMT})(?!-?\d)")


# New charges this period (what parsed purchases + fees + refunds should add up to).
TOTAL = _labelled("本期新增款項|本期新增消費|本期消費金額|本期新增金額|本期合計")
# Amount due = previous balance + payments (negative) + new charges.
DUE = _labelled("本期應繳金額合計|本期應繳總金額|本期應繳總額|本期應繳金額")
PREVIOUS = _labelled("上期應繳金額|上期應繳總額|前期應繳金額|上期帳單金額")
# Banks without one overall total print a subtotal per card (星展: "...新增消費小計 435").
SUBTOTAL = re.compile(rf"新增消費小計[^\d\-\n]{{0,10}}?({AMT})(?!-?\d)")
INSTALLMENT = re.compile(r"(\d{1,2})\s*[/-]\s*(\d{1,2})\s*期")   # 02/12期, 24-13 期
FILENAME_YM = re.compile(r"(?<!\d)(?:(20\d{2})[-_]?(0[1-9]|1[0-2])|(1\d{2})[-_]?(0[1-9]|1[0-2]))(?!\d)")

SUMMARY_WORDS = ("本期", "應繳", "上期", "前期", "合計", "小計", "總計", "最低")
PAYMENT_WORDS = ("繳款", "還款", "感謝您", "扣繳", "自動扣款", "轉帳", "自扣")
FEE_WORDS = ("利息", "手續費", "服務費", "年費", "違約金", "循環")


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


def _year(token: str) -> int:
    """4 digits: AD. 3 digits: ROC. 2 digits: ROC 80-99 (1991-2010), else AD 20xx."""
    y = int(token)
    if len(token) >= 4:
        return y
    if len(token) == 3 or y >= 80:
        return y + 1911
    return 2000 + y


def to_date(token: str, ref: date | None) -> date:
    raw = re.split(r"[/.\-]", token)
    parts = [int(p) for p in raw]
    if len(parts) == 3:
        return date(_year(raw[0]), parts[1], parts[2])
    if ref is None:
        raise ValueError("MM/DD date without statement date")
    m, d = parts
    return date(ref.year - (1 if m > ref.month else 0), m, d)


def find_statement_date(text: str, filename: str) -> date | None:
    m = STMT_DATE.search(text)
    if m:
        try:
            return date(_year(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            pass
    m = FILENAME_YM.search(filename)
    if m:
        y, mo = (m.group(1), m.group(2)) if m.group(1) else (m.group(3), m.group(4))
        year, month = _year(y), int(mo)
        return date(year, month, calendar.monthrange(year, month)[1])   # assume month end
    return None


def find_total(text: str, txns=()) -> float | None:
    """The new charges this statement says it has, for reconciliation.

    1. An explicit new-charges total (本期新增款項, 本期合計, ...).
    2. The sum of per-card subtotals (星展 新增消費小計).
    3. Amount due minus previous balance minus payments; without a previous balance
       the bill is assumed paid in full, so amount due = new charges (永豐).
    """
    m = TOTAL.search(text)
    if m:
        return parse_amount(m.group(1))
    subs = SUBTOTAL.findall(text)
    if subs:
        return round(sum(parse_amount(a) for a in subs), 2)
    due = DUE.search(text)
    if not due:
        return None
    prev = PREVIOUS.search(text)
    if not prev:
        return parse_amount(due.group(1))
    payments = sum(t.amount for t in txns if t.kind == "payment")
    return round(parse_amount(due.group(1)) - parse_amount(prev.group(1)) - payments, 2)


def classify(desc: str, amount: float) -> str:
    """Fees first ("繳款手續費" is a fee). The sign is never changed: refunds are negative.

    A payment is money coming in, so it must be negative: a positive "電信費自動扣繳"
    is a purchase charged to the card, while "銀行自動扣繳 -1,145" pays the bill.
    """
    if any(w in desc for w in FEE_WORDS):
        return "fee"
    if amount < 0 and any(w in desc for w in PAYMENT_WORDS):
        return "payment"
    if amount < 0:
        return "refund"
    return "purchase"


def _is_description_part(line: str) -> bool:
    """A plain text line that can be half of a split description cell."""
    t = line.strip()
    return bool(t) and not re.match(DATE, t) and not any(w in t for w in SUMMARY_WORDS) \
        and "消費日" not in t and not CARD_LINE.search(t)


def _join(top: str, bottom: str) -> str:
    """Join the halves; no space between Chinese characters ("台新信用" + "卡款")."""
    if not top or not bottom:
        return top or bottom
    sep = "" if (ord(top[-1]) > 0x2E80 and ord(bottom[0]) > 0x2E80) else " "
    return top + sep + bottom


class GenericParser:
    name = "generic"

    def matches(self, text: str) -> bool:
        return True

    def parse(self, text, *, bank, source_file, stmt_date, words=()):
        txns = []
        card = ""
        ref = stmt_date
        lines = text.splitlines()
        prev_text = ""            # last plain text line: may be the top of a split description
        i = 0
        while i < len(lines):
            line = lines[i]
            i += 1
            m = BARE_LINE.match(line)
            bare = bool(m)
            m = m or TXN_LINE.match(line)
            if not m:
                c = CARD_LINE.search(line)
                if c and ("卡" in line or re.search(r"[Xx*]{4}", line)):
                    card = next(g for g in c.groups() if g)
                    prev_text = ""
                elif _is_description_part(line):
                    prev_text = line.strip()
                else:
                    prev_text = ""
                continue
            desc = m.group("desc").strip()
            if bare:
                below = lines[i].strip() if i < len(lines) and _is_description_part(lines[i]) else ""
                if below:
                    i += 1        # consumed: it is this row's second line, not the next row's first
                desc = _join(prev_text, below)
            prev_text = ""
            amt_text, inst = m.group("amt"), INSTALLMENT.search(desc)
            if m.group("amt2"):
                if inst:     # 永豐: "... 950 10,450" = amount, then installment balance left
                    pass
                else:        # the first number belonged to the description ("停車場 2833 20")
                    desc, amt_text = f"{desc} {amt_text}", m.group("amt2")
            if any(w in desc for w in SUMMARY_WORDS):
                continue
            try:
                d1 = to_date(m.group("d1"), ref)
                d2 = to_date(m.group("d2"), ref) if m.group("d2") else None
            except ValueError:
                continue
            amount = parse_amount(amt_text)
            if amount == 0:      # notices such as "消費回饋入帳戶 0"
                continue
            kind = classify(desc, amount)
            txns.append(Transaction(
                bank=bank,
                source_file=source_file,
                statement_date=stmt_date.isoformat() if stmt_date else "",
                card_last4=m.group("card") or card,
                txn_date=d1.isoformat(),
                post_date=d2.isoformat() if d2 else "",
                description=redact(desc, words),
                amount=amount,
                currency=m.group("cur") or m.group("cur2") or "TWD",
                foreign_amount=m.group("famt") or m.group("famt2") or "",
                kind=kind,
                installment=f"{inst.group(1)}/{inst.group(2)}期" if inst else "",   # "期" keeps Excel from making it a date
            ))
        return txns


PARSERS = [GenericParser()]


def parse_statement(text, *, bank, source_file, words=(), filename=None):
    """Return (transactions, statement_date, total_on_statement, parser_name).

    source_file is stored in the output (pass it redacted); filename is the real file
    name, used only to guess the statement month.
    """
    text = unicodedata.normalize("NFKC", text)   # full-width "ＡＰＰ", "１２３" -> "APP", "123"
    stmt_date = find_statement_date(text, filename if filename is not None else source_file)
    parser = next(p for p in PARSERS if p.matches(text))
    txns = parser.parse(text, bank=bank, source_file=source_file, stmt_date=stmt_date, words=words)
    return txns, stmt_date, find_total(text, txns), parser.name


def reconcile(txns, total):
    """Compare parsed new charges (everything except payments) with the statement total."""
    parsed = round(sum(t.amount for t in txns if t.kind != "payment"), 2)
    if not txns:
        return "NO_TXN", parsed
    if total is None:
        return "NO_TOTAL", parsed
    return ("OK" if abs(parsed - total) <= 1 else "MISMATCH"), parsed
