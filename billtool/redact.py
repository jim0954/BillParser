"""Mask personal data in text. Used on dump output and as a backstop on descriptions."""
import re
from pathlib import Path

MASK = "[REDACTED]"

# Order matters: card numbers before generic long digit runs.
_CARD = re.compile(r"(?<![\dXx*])(?:[\dXx*]{4}[- ]?){3}(\d{4})(?!\d)")
_RULES = [
    re.compile(r"(?<![A-Za-z0-9])[A-Za-z][12]\d{8}(?!\d)"),          # Taiwan national ID
    re.compile(r"(?<!\d)09\d{2}-?\d{3}-?\d{3}(?!\d)"),                 # Taiwan mobile
    re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+"),                       # email
    re.compile(r"(?<![\d,.])\d{10,16}(?![\d,.])"),                     # account numbers
]


def load_words(path: Path):
    if not path.exists():
        return []
    words = []
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            words.append(line)
    return sorted(set(words), key=len, reverse=True)


def redact(text: str, words=()):
    """Mask IDs, phones, emails, long numbers and custom words. Cards keep last 4 digits."""
    text = _CARD.sub(lambda m: f"****{m.group(1)}", text)
    for rule in _RULES:
        text = rule.sub(MASK, text)
    for w in words:
        text = text.replace(w, MASK)
    return text
