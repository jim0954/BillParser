"""Output helpers: CSV formula-injection guard and atomic writes."""
import csv
import io
import os
import re
import tempfile
from pathlib import Path

_FORMULA_START = ("=", "+", "-", "@", "\t", "\r")
_PLAIN_NUMBER = re.compile(r"[+-]?[\d,]*\.?\d+")   # "-1.00" is a number, not a formula


def csv_safe(value):
    """Prefix text that Excel would run as a formula with an apostrophe. Numbers pass through."""
    if (isinstance(value, str) and value and not _PLAIN_NUMBER.fullmatch(value)
            and (value[0] in _FORMULA_START or value.lstrip()[:1] in _FORMULA_START)):
        return "'" + value
    return value


def csv_unsafe(value: str) -> str:
    """Undo csv_safe when reading our own CSV back."""
    if value.startswith("'") and value[1:2] and (value[1] in _FORMULA_START or value[1:].lstrip()[:1] in _FORMULA_START):
        return value[1:]
    return value


def write_text_atomic(path: Path, text: str, encoding="utf-8"):
    """Write to a temp file in the same folder, then replace: no half-written files."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding=encoding, newline="") as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def write_csv(path: Path, fieldnames, rows):
    """UTF-8 with BOM (Excel-friendly), formula-safe, written atomically."""
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=fieldnames, extrasaction="ignore")
    w.writeheader()
    for row in rows:
        w.writerow({k: csv_safe(v) for k, v in row.items()})
    write_text_atomic(path, buf.getvalue(), encoding="utf-8-sig")
