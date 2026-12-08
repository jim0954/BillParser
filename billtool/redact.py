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
# Hyphenated account numbers such as 012-345-678901: masked when they hold >= 10 digits.
_HYPHEN_NUMBER = re.compile(r"(?<![\w-])\d{2,}(?:-\d{2,}){1,4}(?![\w-])")

# Dump only: hide what follows these labels, and lines that look like a street address.
_LABEL_LINE = re.compile(r"(持卡人|姓\s*名|戶\s*名|地\s*址|住\s*址|寄送|通訊處|信用額度)(.*)")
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


def redact(text: str, words=()):
    """Mask IDs, phones, emails, account numbers and custom words. Cards keep last 4 digits."""
    for card in _CARDS:
        text = card.sub(lambda m: f"****{m.group(1)}", text)
    for rule in _RULES:
        text = rule.sub(MASK, text)
    text = _HYPHEN_NUMBER.sub(_mask_hyphen_number, text)
    for pat in _word_patterns(tuple(words)):
        text = pat.sub(MASK, text)
    return text


def redact_page(text: str, words=()):
    """Stronger masking for full-page dumps: also labelled fields and address lines."""
    out = []
    for line in redact(text, words).splitlines():
        if _ADDRESS_LINE.search(line):
            out.append(MASK)
            continue
        out.append(_LABEL_LINE.sub(lambda m: f"{m.group(1)} {MASK}", line))
    return "\n".join(out)
