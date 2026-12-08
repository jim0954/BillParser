"""Decrypt PDFs in memory and extract page text. Never writes decrypted PDFs to disk."""
import getpass
import hashlib
import io
from pathlib import Path

import pdfplumber
from pypdf import PdfReader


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
        texts = [page.extract_text() or "" for page in pdf.pages]
    joined = "\f".join(texts)
    # Image-only (scanned) PDFs have no text; fall back to bytes so they aren't all "duplicates".
    digest = hashlib.sha256(joined.encode("utf-8") if joined.strip() else data).hexdigest()
    return texts, digest


def find_pdfs(root: Path):
    return sorted(p for p in root.rglob("*") if p.is_file() and p.suffix.lower() == ".pdf")
