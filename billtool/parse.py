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

# Without separators at most 7 digits: longer runs are account or barcode numbers.
AMT = r"-?\d{1,3}(?:,\d{3})+(?:\.\d{1,2})?-?|-?\d{1,7}(?:\.\d{1,2})?-?"
DATE = r"\d{2,4}[/.-]\d{1,2}[/.-]\d{1,2}|\d{1,2}[/.-]\d{1,2}"
FULL_DATE = r"(\d{2,4})\s*[/.\-年]\s*(\d{1,2})\s*[/.\-月]\s*(\d{1,2})"

# Only real currency codes, so merchant text such as "MRT 1" is not read as foreign currency.
CURRENCIES = ("USD|JPY|EUR|GBP|HKD|CNY|RMB|KRW|SGD|AUD|CAD|NZD|THB|MYR|PHP|IDR|VND|INR|"
              "CHF|SEK|NOK|DKK|MOP|AED|TRY|MXN|BRL|ZAR")
# One transaction per line:
#   dates, optional card column (永豐), description,
#   optional foreign "USD -1.00", optional "TWD" (玉山), TWD amount,
#   optional installment balance left (永豐), optional location "TW" / "1005 US USD 20.00" (台新)
_TXN_HEAD = rf"^\s*(?P<d1>{DATE})(?:\s*(?P<d2>{DATE}))?(?:\s+|(?=[^\d\s/.\-]))(?:(?P<card>\d{{4}})\s+(?=\S))?"
_TXN_TAIL = (
    rf"(?:(?P<cur>{CURRENCIES})\s+(?P<famt>{AMT})\s+)?(?:(?:TWD|NTD|NT\$)\s*)?(?P<amt>{AMT})"
    # A bare 4-digit number at the end (or before the location) is not a second amount:
    # 中信 prints the card's last 4 there ("999 6596", "214 6860 TW"), 台新 the
    # conversion date before a foreign amount ("637 1005 US USD 20.00").
    rf"(?:\s+(?!\d{{4}}(?:\s+[A-Z]{{2}}\b|\s*$))(?P<amt2>{AMT})(?!\s+[A-Z]{{2}}\b))?"
    rf"(?:\s+(?P<card2>\d{{4}}))?"
    rf"(?:\s+\d{{1,2}}/\d{{1,2}})?"            # 永豐 conversion date: "14,718 02/25 JPY72,950.000"
    rf"(?:\s+[A-Z]{{1,2}})?"                     # location "TW", or 玉山's mobile-pay code "A"
    rf"(?:\s+(?P<cur2>{CURRENCIES})\s*(?P<famt2>-?[\d,]*\d(?:\.\d+)?)"
    # TWD as the original currency only after a location (永豐 USD account "86.27 12/25 GB TWD 2,707.00"):
    # 聯邦 "國外交易手續費 399.00 TWD 6" is a 6 fee on 399, and 玉山 "TWD 6,180 TWD 2,060" charges 2,060.
    rf"|(?<=[A-Z])\s+(?P<twd2>TWD)\s*(?P<famt3>-?[\d,]*\d(?:\.\d+)?)|\s+TWD)?\s*$"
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
    r"|[正附]卡\s*(\d{4})\s*$"                                    # 聯邦: "...鈦商卡-正卡 8800"
)
STMT_DATE = re.compile(rf"(?:結帳日|帳單日)(?:期)?\s*[:：]?\s*{FULL_DATE}")
def _labelled(labels):
    """Amount on the same line after a label; not the start of a phone number ("0800-123")."""
    return re.compile(rf"(?:{labels})[^\d\-\n]{{0,30}}?({AMT})(?!-?\d)")


# New charges this period (what parsed purchases + fees + refunds should add up to).
TOTAL_LABELS = "本期新增款項|本期新增消費|本期消費金額|本期新增金額|本期合計"
# Amount due = previous balance + payments (negative) + new charges.
DUE_LABELS = "本期無應繳款|本期應繳金額合計|本期應繳總金額|本期應繳總額|本期應繳金額|本期總應繳款|本期待繳總額"
PREVIOUS_LABELS = "上期金額|上期應繳金額|上期應繳總金額|上期應繳總額|前期應繳金額|前期應繳總額|上期帳單金額|上期帳單總額|上期待繳總額"
TOTAL, DUE, PREVIOUS = (_labelled(x) for x in (TOTAL_LABELS, DUE_LABELS, PREVIOUS_LABELS))
# 聯邦: the transaction list ends with "總計 4,174" on its own line.
GRAND_TOTAL = re.compile(rf"^\s*總計\s+({AMT})\s*$", re.M)
# 中信: the summary row, whose labels are images: statement date, then the balances,
# ending with the new charges "+2,227".
SUMMARY_ROW = re.compile(rf"^\s*(\d{{3,4}})/(\d{{1,2}})/(\d{{1,2}})(?:\s+[+-]?(?:{AMT})){{3,}}\s+\+({AMT})\s*$", re.M)
# A row of numbers under a row of labels (彰化: "上期應繳總額 上期繳款金額 ..." / "755 - 755 ...").
_VALUES_ROW = re.compile(r"^[\s\d,.%=+\-]*\d[\s\d,.%=+\-]*$")
_TABLE_NUMBER = re.compile(r"(?<!\d)-?\d[\d,]*(?:\.\d+)?%?")
_OPERATOR = re.compile(r"^[-+=/]+$")
# Banks without one overall total print a subtotal per card (星展: "...新增消費小計 435").
SUBTOTAL = re.compile(rf"新增消費小計[^\d\-\n]{{0,10}}?({AMT})(?!-?\d)")
# Total periods, then this period: 永豐 "24-13 期", 兆豐 "分 3期第 1期".
INSTALLMENT = re.compile(r"(\d{1,2})\s*[/-]\s*(\d{1,2})\s*期|分\s*(\d{1,2})\s*期之?第\s*(\d{1,2})\s*期")
FILENAME_YM = re.compile(r"(?<!\d)(?:(20\d{2})[-_]?(0[1-9]|1[0-2])|(1\d{2})[-_]?(0[1-9]|1[0-2]))(?!\d)")

SECTION_CURRENCY = {"臺幣": "TWD", "台幣": "TWD", "新臺幣": "TWD", "美元": "USD", "日圓": "JPY", "日幣": "JPY"}
SUMMARY_WORDS = ("本期", "應繳", "上期", "前期", "合計", "小計", "總計", "最低")
PAYMENT_WORDS = ("繳款", "還款", "感謝您", "扣繳", "自動扣款", "轉帳", "自扣")
NOT_PAYMENT_WORDS = ("回饋",)     # 聯邦 "生活代扣繳回饋 -41" is cash back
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
    billed_currency: str = "TWD"   # the currency `amount` is in: 永豐 has a separate USD account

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
    found = _table_date(text) or SUMMARY_ROW.search(text)
    if found:
        try:
            return date(_year(found.group(1)), int(found.group(2)), int(found.group(3)))
        except ValueError:
            pass
    m = FILENAME_YM.search(filename)
    if m:
        y, mo = (m.group(1), m.group(2)) if m.group(1) else (m.group(3), m.group(4))
        year, month = _year(y), int(mo)
        return date(year, month, calendar.monthrange(year, month)[1])   # assume month end
    return None


def _table_date(text):
    """彰化: "結帳日 繳款截止日" with the dates within the next few lines."""
    lines = text.splitlines()
    for k, head in enumerate(lines):
        names = head.split()
        # A column header, not a sentence that mentions 結帳日 (富邦 "...帳單結帳日如遇連續假日").
        idx = next((j for j, n in enumerate(names) if re.fullmatch(r"(?:帳單)?結帳日(?:期)?", n)), None)
        if idx is not None and not re.search(r"\d", head):
            for row in lines[k + 1:k + 4]:
                dates = list(re.finditer(FULL_DATE, row))
                if dates:
                    return dates[idx] if idx < len(dates) else dates[0]
    return None


def _table_cells(text):
    """{label: amount} from label rows followed by a row of as many numbers."""
    cells = {}
    lines = text.splitlines()
    for head, row in zip(lines, lines[1:]):
        # 永豐: "幣別 上期應繳總金額 ..." over "臺幣 23,518 ...": drop the currency column
        cur = re.match(r"\s*(臺幣|台幣|新臺幣)\s+", row)
        if cur and head.split()[:1] == ["幣別"]:
            head, row = head.split(None, 1)[1], row[cur.end():]
        if re.search(r"\d", head) or not _VALUES_ROW.match(row):
            continue
        # 華南: "上期應繳總額 - 繳款金額 - ... = 本期應繳總額": the operators are not columns
        names = [n for n in head.split() if not _OPERATOR.match(n)]
        values = _TABLE_NUMBER.findall(row)
        if len(names) == len(values):
            for n, v in zip(names, values):
                if not v.endswith("%"):
                    cells.setdefault(n, parse_amount(v))
    return cells


def _amount(pattern, labels, text, cells):
    m = pattern.search(text)
    if m:
        return parse_amount(m.group(1))
    # A table header is the whole label, maybe with a note: "本期應繳總額(註三)".
    whole = re.compile(rf"(?:{labels})(?:\(.*\))?$")
    return next((v for n, v in cells.items() if whole.match(n)), None)


def find_total(text: str, txns=()) -> float | None:
    """The new charges this statement says it has, for reconciliation.

    Every way the statement states its total is a candidate:
    1. An explicit new-charges total (本期新增款項, 本期合計, ...).
    2. 中信's summary row, 星展's per-card subtotals, 聯邦's "總計".
    3. Amount due minus previous balance minus payments; without a previous balance
       the bill is assumed paid in full, so amount due = new charges (永豐).
    The first candidate the parsed transactions add up to is returned, else the first:
    彰化's 本期新增金額 counts purchases only, while its cash back is in "amount due".
    """
    cells = _table_cells(text)
    candidates = []
    total = _amount(TOTAL, TOTAL_LABELS + "|本期新增", text, cells)    # 富邦 header "本期新增"
    if total is not None:
        candidates.append(total)
    row = SUMMARY_ROW.search(text)
    if row:
        candidates.append(parse_amount(row.group(4)))
    subs = SUBTOTAL.findall(text)
    if subs:
        candidates.append(round(sum(parse_amount(a) for a in subs), 2))
    grand = GRAND_TOTAL.search(text)
    if grand:
        candidates.append(parse_amount(grand.group(1)))
        prev = _amount(PREVIOUS, PREVIOUS_LABELS, text, cells)
        if prev is not None:     # 聯邦's 總計 includes an overpaid "上期金額 -45"
            payments = sum(t.amount for t in txns if t.kind == "payment" and t.billed_currency == "TWD")
            candidates.append(round(parse_amount(grand.group(1)) - prev - payments, 2))
    due = _amount(DUE, DUE_LABELS, text, cells)
    if due is not None:
        prev = _amount(PREVIOUS, PREVIOUS_LABELS, text, cells)
        if prev is None:
            candidates.append(due)
        else:
            payments = sum(t.amount for t in txns if t.kind == "payment" and t.billed_currency == "TWD")
            candidates.append(round(due - prev - payments, 2))
    if re.search(r"無[需須]繳款|本期無應繳款", text):
        candidates.append(0.0)    # 星展 "無需繳款": nothing new this month
    if not candidates:
        return None
    parsed = sum(t.amount for t in txns if t.kind != "payment" and t.billed_currency == "TWD")
    return next((c for c in candidates if abs(parsed - c) <= 1), candidates[0])


def find_balances(text: str) -> tuple[float | None, float | None]:
    """(previous balance, amount due) as the statement states them; None when not found.

    The amount due is what the bank asks for this month: new charges plus whatever
    of the previous balance was not paid (富邦 2026/6: 253 unpaid + 408 new = 661).
    """
    cells = _table_cells(text)
    due = _amount(DUE, DUE_LABELS, text, cells)
    grand = GRAND_TOTAL.search(text)
    if due is None and grand:     # 聯邦's "總計" runs from 上期金額 down to the last charge
        due = parse_amount(grand.group(1))
    return _amount(PREVIOUS, PREVIOUS_LABELS, text, cells), due


def classify(desc: str, amount: float) -> str:
    """Fees first ("繳款手續費" is a fee). The sign is never changed: refunds are negative.

    A payment is money coming in, so it must be negative: a positive "電信費自動扣繳"
    is a purchase charged to the card, while "銀行自動扣繳 -1,145" pays the bill.
    """
    if any(w in desc for w in FEE_WORDS):
        return "fee"
    if amount < 0 and any(w in desc for w in PAYMENT_WORDS) \
            and not any(w in desc for w in NOT_PAYMENT_WORDS):
        return "payment"
    if amount < 0:
        return "refund"
    return "purchase"


def _desc_card(desc):
    """兆豐 "****3993年費": the row names its own card."""
    m = re.match(r"\*{4}(\d{4})", desc)
    return m.group(1) if m else ""


def _is_payment_row(desc, amt_text):
    """華南 "您上期繳款已入帳-ACH自扣 -1,164" mentions 上期 but is the payment itself."""
    return parse_amount(amt_text) < 0 and any(w in desc for w in PAYMENT_WORDS) \
        and not any(w in desc for w in ("小計", "合計", "總計", "總額", "應繳"))


def _is_description_part(line: str) -> bool:
    """A plain text line that can be half of a split description cell."""
    t = line.strip()
    return bool(t) and not re.match(DATE, t) and not any(w in t for w in SUMMARY_WORDS) \
        and "消費日" not in t and "(cid:" not in t and not CARD_LINE.search(t)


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
        post_first = bool(re.search(r"入帳日\s+消費日", text))    # 聯邦, 彰化: posting date first
        billed = "TWD"            # 永豐 lists its USD account under a "美元" heading
        i = 0
        while i < len(lines):
            line = lines[i]
            i += 1
            m = BARE_LINE.match(line)
            bare = bool(m)
            m = m or TXN_LINE.match(line)
            if not m:
                if line.strip() in SECTION_CURRENCY:
                    billed = SECTION_CURRENCY[line.strip()]
                c = CARD_LINE.search(line)
                if c and ("卡" in line or re.search(r"[Xx*]{4}", line)) and "帳號" not in line:
                    card = next(g for g in c.groups() if g)
                    prev_text = ""
                elif _is_description_part(line):
                    prev_text = line.strip()
                else:
                    prev_text = ""
                continue
            desc = m.group("desc").strip()
            if bare:
                # Both halves are needed: 中信 prints no description text at all (its
                # Chinese is drawn as images), and the next line is an unrelated notice.
                below = lines[i].strip() if i < len(lines) and _is_description_part(lines[i]) else ""
                if prev_text and below:
                    i += 1        # consumed: it is this row's second line, not the next row's first
                    desc = _join(prev_text, below)
            prev_text = ""
            if bare and not desc and not m.group("d2") and not m.group("amt").startswith("-") \
                    and not m.group("amt").endswith("-"):
                continue      # 國泰 "114/01/21 300,000": a date and the credit limit, not a purchase
            d2_text = m.group("d2")
            if not d2_text:   # 富邦: "消費日 說明 入帳日 金額", the posting date ends the description
                tail = re.search(rf"\s+({DATE})$", desc)
                if tail:
                    desc, d2_text = desc[:tail.start()], tail.group(1)
            amt_text, inst = m.group("amt"), INSTALLMENT.search(desc)
            if m.group("amt2"):
                if inst:     # 永豐: "... 950 10,450" = amount, then installment balance left
                    pass
                elif parse_amount(amt_text) == parse_amount(m.group("amt2")):
                    pass     # 彰化: "TWD 287.00 287.00" = original amount, then TWD amount
                else:        # the first number belonged to the description ("停車場 2833 20")
                    desc, amt_text = f"{desc} {amt_text}", m.group("amt2")
            if any(w in desc for w in SUMMARY_WORDS) and not _is_payment_row(desc, amt_text):
                continue
            try:
                d1 = to_date(m.group("d1"), ref)
                d2 = to_date(d2_text, ref) if d2_text else None
            except ValueError:
                continue
            if stmt_date and any(d and d > stmt_date and len(re.split(r"[/.\-]", tok)) == 3
                                 for d, tok in ((d1, m.group("d1")), (d2, d2_text))):
                continue         # dated after the statement: 中信's payment slip "115/12/08 <account> 2,227",
                                 # 華南's "結帳日 繳款截止日 信用額度" row
            if post_first and d2:
                d1, d2 = d2, d1
            amount = parse_amount(amt_text)
            if amount == 0:      # notices such as "消費回饋入帳戶 0"
                continue
            kind = classify(desc, amount)
            if not desc and amount < 0 and not d2:
                kind = "payment"   # 中信: "115/11/09 -4,413", one date and no text = payment
            txns.append(Transaction(
                bank=bank,
                source_file=source_file,
                statement_date=stmt_date.isoformat() if stmt_date else "",
                card_last4=m.group("card") or (m.group("card2") if not m.group("cur2") else "")
                or _desc_card(desc) or card,
                txn_date=d1.isoformat(),
                post_date=d2.isoformat() if d2 else "",
                description=redact(desc, words),
                amount=amount,
                currency=m.group("cur") or m.group("cur2") or m.group("twd2") or billed,
                foreign_amount=m.group("famt") or m.group("famt2") or m.group("famt3") or "",
                kind=kind,
                installment="{}/{}期".format(*[g for g in inst.groups() if g]) if inst else "",
                billed_currency=billed,   # "期" keeps Excel from making it a date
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
    parsed = round(sum(t.amount for t in txns if t.kind != "payment" and t.billed_currency == "TWD"), 2)
    if not txns:
        # A month with no activity: the statement itself says nothing new was charged.
        if total is not None and abs(total) <= 1:
            return "OK", parsed
        return "NO_TXN", parsed
    if total is None:
        return "NO_TOTAL", parsed
    return ("OK" if abs(parsed - total) <= 1 else "MISMATCH"), parsed
