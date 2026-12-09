"""Mask personal data in text. Used on dump output, file names and descriptions."""
import re
from functools import lru_cache
from pathlib import Path

MASK = "[REDACTED]"

# Card numbers keep their last 4 digits (needed to tell cards apart). Only formats that
# look like cards are kept this way: separated groups, or containing mask characters.
# A bare 16-digit run is treated as an account number and fully masked below.
_CARDS = [
    re.compile(r"(?<![\dXx*])(?:[\dXx*]{4}[- ]){3}(\d{4})(?!\d)"),                 # 4-4-4-4
    re.compile(r"(?<![\dXx*])[\dXx*]{4}[- ][\dXx*]{6}[- ][\dXx*](\d{4})(?!\d)"),   # AMEX 4-6-5
    re.compile(r"(?<![\dXx*])(?=[\dXx*]{15,16}(?![\dXx*]))"                         # masked, no separators
               r"[\dXx*]*[Xx*][\dXx*]*?(\d{4})(?![\dXx*])"),
]
_RULES = [
    # National ID [12], new resident certificate [89], old resident certificate [A-D]
    re.compile(r"(?<![A-Za-z0-9])[A-Za-z][1289A-Da-d]\d{8}(?!\d)"),
    # Mobile: 0912-345-678, 0912 345 678, +886-912-345-678, 886912345678
    re.compile(r"(?<!\d)(?:\+?886[- ]?|0)9\d{2}[- ]?\d{3}[- ]?\d{3}(?!\d)"),
    # Landline: (02)2345-6789, 02-23456789, 037-123456
    re.compile(r"(?<!\d)(?:\(0\d{1,3}\)\s?|0\d{1,3}-)\d{3,4}-?\d{3,4}(?!\d)"),
    re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+"),                                    # email
    # Long numbers, any length. A dot only blocks the match when it is a decimal point
    # ("12345678901.5"), not when it ends a file name ("...0000001000078.pdf").
    re.compile(r"(?<![\d,])(?<!\d\.)\d{10,}(?![\d,])(?!\.\d)"),
]
# Names next to a title or greeting ("王小明 先生", "親愛的小明卡友"), and names the bank
# already half-masked ("王○明").
_NAME = r"[\u4e00-\u9fff][\u4e00-\u9fff○〇◯ＯO＊*]{1,3}"
# Rules whose match is a name: also masked wherever else it appears on the same page.
_NAME_RULES = [
    re.compile(_NAME + r"(?=\s*(?:先生|小姐|女士|君(?![\u4e00-\u9fff])))"),     # 王小明 先生
    re.compile(r"(?<=親愛的)[\u4e00-\u9fff]{1,4}?(?=卡友|貴賓|會員)"),            # 親愛的小明卡友
    re.compile(r"(?:(?<=親愛的 )|(?<=親愛的))(?!客戶|卡友|貴賓|會員)" + _NAME
               + r"(?=\s*您好)"),                                                # 親愛的 王＊明 您好
]
_NAMES = _NAME_RULES + [
    re.compile(r"[\u4e00-\u9fff][○〇◯ＯO][\u4e00-\u9fff]{1,2}"),               # bank-masked 王○明
    re.compile(r"(?<=手機後五碼為)\d{5}"),                                       # 星展
    re.compile(r"(?<![A-Za-z0-9])[A-Za-z]{1,3}\d{8,}(?![A-Za-z0-9])"),           # bill no. C050075467
]
# Numbers the bank partly masked ("1680-18-***989-47", "16801xx0898x47", "(091215****)"):
# the visible digits still identify the account or phone.
_MASKED_NUMBER = re.compile(r"(?<![A-Za-z0-9*-])[\dXx*][\dXx*-]{6,}[\dXx*](?![A-Za-z0-9*-])")
# Hyphenated account numbers such as 012-345-678901: masked when they hold >= 10 digits.
_HYPHEN_NUMBER = re.compile(r"(?<![\w-])\d{2,}(?:-\d{2,}){1,4}(?![\w-])")

# Dump only: hide what follows these labels, and lines that look like a street address.
_LABEL_LINE = re.compile(r"(持卡人|姓\s*名|戶\s*名|地\s*址|住\s*址|寄送|通訊處|信用額度|出\s*生(?:\s*日期|\s*年月日)?|生\s*日|報表編號)(.*)")
_ADDRESS_LINE = re.compile(r"[縣市].{0,12}?[區鄉鎮市].*?[路街道段巷弄號樓]")


def load_words(path: Path):
    if not path.exists():
        return []
    words = []
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            words.append(line)
    return sorted(set(words), key=len, reverse=True)


@lru_cache(maxsize=32)
def _word_patterns(words: tuple):
    """Case-insensitive; tolerate spaces between characters ("王 小 明", "WANG XIAO MING")."""
    pats = []
    for w in words:
        chars = [c for c in w if not c.isspace()]
        if chars:
            pats.append(re.compile(r"\s*".join(re.escape(c) for c in chars), re.IGNORECASE))
    return pats


def _mask_hyphen_number(m):
    return MASK if sum(c.isdigit() for c in m.group(0)) >= 10 else m.group(0)


def _mask_masked_number(m):
    t = m.group(0)
    hidden = sum(c in "Xx*" for c in t)
    return MASK if hidden and sum(c.isdigit() for c in t) >= 5 else t


# License plates: letters and digits joined by a hyphen ("ABC-1234", "1234-AB", "2833-H6").
# Only the last 2 characters stay, so two cars can still be told apart: "****-H6".
_PLATE = re.compile(r"(?<![A-Za-z0-9-])(?=[A-Za-z0-9-]*[A-Za-z])(?=[A-Za-z0-9-]*\d)"
                    r"[A-Za-z0-9]{2,4}-[A-Za-z0-9]{2,4}(?![A-Za-z0-9-])")


def _mask_plate(m):
    t = m.group(0)
    return re.sub(r"[A-Za-z0-9]", "*", t[:-2]) + t[-2:]


def redact(text: str, words=()):
    """Mask IDs, phones, emails, account numbers and custom words. Cards keep last 4 digits."""
    for card in _CARDS:
        text = card.sub(lambda m: f"****{m.group(1)}", text)
    for rule in _RULES:
        text = rule.sub(MASK, text)
    text = _HYPHEN_NUMBER.sub(_mask_hyphen_number, text)
    text = _MASKED_NUMBER.sub(_mask_masked_number, text)
    text = _PLATE.sub(_mask_plate, text)
    for rule in _NAMES:
        text = rule.sub(MASK, text)
    for pat in _word_patterns(tuple(words)):
        text = pat.sub(MASK, text)
    return text


def _learned_names(text):
    """Names the page itself reveals, to mask them where they stand alone ("林小明" on the
    payment slip): the name before 先生/君, the given name in a greeting, and for a bank-masked
    "林○明" any "林?明"."""
    words = {m.group(0) for rule in _NAME_RULES for m in rule.finditer(text)}
    pats = [re.compile(re.escape(m.group(1)) + r"[\u4e00-\u9fff]{1,2}" + re.escape(m.group(2)))
            for m in re.finditer(r"([\u4e00-\u9fff])[○〇◯ＯO]([\u4e00-\u9fff])", text)]
    return tuple(words), pats


def redact_page(text: str, words=()):
    """Stronger masking for full-page dumps: also labelled fields and address lines."""
    learned, pats = _learned_names(text)
    for pat in pats:
        text = pat.sub(MASK, text)
    # Longest first, so "王小明" goes before its given name "小明" can split it.
    text = redact(text, sorted(set(words) | set(learned), key=len, reverse=True))
    out = []
    for line in text.splitlines():
        if _ADDRESS_LINE.search(line):
            out.append(MASK)
            continue
        out.append(_LABEL_LINE.sub(lambda m: f"{m.group(1)} {MASK}", line))
    return "\n".join(out)
