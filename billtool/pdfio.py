"""Decrypt PDFs in memory and extract page text. Never writes decrypted PDFs to disk."""
import getpass
import hashlib
import io
from pathlib import Path

import pdfplumber
from pypdf import PdfReader


# 聯徵 reports carry a watermark of digits and "R" that lands inside table rows.
WATERMARKED = "當事人綜合信用報告"
_WATERMARK_CHARS = set("R0123456789")


class PageTexts(list):
    """Page texts, plus notes on what was removed from each page (for the dump)."""

    def __init__(self, *args):
        super().__init__(*args)
        self.notes = []
        self.words = []     # 聯徵 reports: words with positions, per page


def _rotated(ch) -> bool:
    m = ch.get("matrix") or (1, 0, 0, 1, 0, 0)
    return abs(m[1]) > 1e-3 or abs(m[2]) > 1e-3


def _style(ch):
    font = (ch.get("fontname") or "").split("+")[-1]
    return font, round(ch.get("size") or 0, 1), str(ch.get("non_stroking_color"))


def strip_watermark(page):
    """(page without watermark characters, a note describing the character styles).

    Watermark characters are drawn rotated, or in a style (font, size, colour) that
    only ever draws "R" and digits. Table text shares its style with commas, slashes,
    "元" or letters, so it is kept. The note lists styles and counts, never the text.
    """
    chars = page.chars
    by_style = {}
    for ch in chars:
        by_style.setdefault(_style(ch), []).append(ch)
    marked = {s for s, cs in by_style.items()
              if len(cs) >= 5 and any(c["text"] == "R" for c in cs)
              and all(c["text"] in _WATERMARK_CHARS for c in cs)}
    drop = lambda ch: _rotated(ch) or _style(ch) in marked   # noqa: E731
    lines = []
    for s, cs in sorted(by_style.items(), key=lambda kv: -len(kv[1])):
        only = all(c["text"] in _WATERMARK_CHARS for c in cs)
        lines.append(f"  {s[0]} {s[1]}pt 顏色{s[2]}：{len(cs)} 字，旋轉 {sum(map(_rotated, cs))}，"
                     f"{'只有 R 和數字' if only else '一般文字'}，移除 {sum(map(drop, cs))}")
    clean = page.filter(lambda o: o.get("object_type") != "char" or not drop(o))
    return clean, "\n".join(lines)


class DecryptError(Exception):
    """None of the candidate passwords opened the PDF."""


class PasswordBook:
    """Candidate passwords held in memory only.

    Remembers which password last worked per group (the bank, else the folder),
    and tries that one first for the next file of the same group.
    """

    def __init__(self, passwords):
        self.passwords = [p for p in dict.fromkeys(passwords) if p]
        self._last_by_dir = {}

    def candidates(self, key):
        first = self._last_by_dir.get(key)
        ordered = ([first] if first else []) + [p for p in self.passwords if p != first]
        return [""] + ordered  # "" opens owner-password-only PDFs

    def remember(self, key, password: str):
        if password:
            self._last_by_dir[key] = password


def prompt_passwords():
    print("請輸入候選密碼（輸入時不會顯示），直接按 Enter 結束：")
    passwords = []
    while True:
        pw = getpass.getpass(f"  密碼 {len(passwords) + 1}: ")
        if not pw:
            break
        passwords.append(pw)
    return passwords


def read_pdf(path: Path, book: PasswordBook, key=None):
    """Return (page_texts, content_digest). Raises DecryptError.

    The digest is over the extracted text, not the file bytes: re-downloading the
    same statement usually yields a new encryption ID, so bytes differ.
    """
    data = path.read_bytes()
    reader = PdfReader(io.BytesIO(data))
    password = ""
    if reader.is_encrypted:
        key = key if key is not None else path.parent
        for cand in book.candidates(key):
            if reader.decrypt(cand):
                password = cand
                break
        else:
            raise DecryptError(path.name)
        book.remember(key, password)
    with pdfplumber.open(io.BytesIO(data), password=password) as pdf:
        texts = PageTexts(page.extract_text() or "" for page in pdf.pages)
        if any(WATERMARKED in t for t in texts):
            texts = PageTexts()
            for page in pdf.pages:
                clean, note = strip_watermark(page)
                texts.append(clean.extract_text() or "")
                texts.notes.append(note)
                texts.words.append([{k: w[k] for k in ("text", "x0", "x1", "top", "bottom")}
                                    for w in clean.extract_words()])
    joined = "\f".join(texts)
    # Image-only (scanned) PDFs have no text; fall back to bytes so they aren't all "duplicates".
    digest = hashlib.sha256(joined.encode("utf-8") if joined.strip() else data).hexdigest()
    return texts, digest


def find_pdfs(root: Path):
    return sorted(p for p in root.rglob("*") if p.is_file() and p.suffix.lower() == ".pdf")
