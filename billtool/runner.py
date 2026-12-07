"""Core workflows shared by the CLI (bills.py) and the GUI (gui.py).

Each function reports progress through a `log(str)` callable.
"""
import csv
from collections import Counter
from pathlib import Path

from .parse import Transaction, parse_statement, reconcile
from .pdfio import DecryptError, PasswordBook, find_pdfs, read_pdf
from .redact import load_words, redact

SYNC_MARKERS = ("onedrive", "dropbox", "google drive", "googledrive", "icloud")
STATEMENT_COLUMNS = ["source_file", "parser", "statement_date", "txn_count",
                     "parsed_sum", "statement_total", "status"]


def sync_warning(*paths: Path):
    """Return a warning if any path is inside a cloud-synced folder, else ''."""
    for p in paths:
        full = str(Path(p).resolve())
        if any(m in full.lower() for m in SYNC_MARKERS):
            return f"⚠ 警告：{full} 位於雲端同步資料夾，帳單與輸出可能被上傳。建議移到非同步資料夾。"
    return ""


def bank_of(pdf: Path, root: Path) -> str:
    rel = pdf.relative_to(root)
    return rel.parts[0] if len(rel.parts) > 1 else "unknown"


class Batch:
    """Iterate unique, decryptable PDFs under root; collect failures and duplicates."""

    def __init__(self, root: Path, book: PasswordBook):
        self.root, self.book = root, book
        self.failed, self.dupes = [], []

    def __iter__(self):
        seen = {}
        for pdf in find_pdfs(self.root):
            try:
                texts, digest = read_pdf(pdf, self.book)
            except DecryptError:
                self.failed.append(pdf)
                continue
            if digest in seen:
                self.dupes.append((pdf, seen[digest]))
                continue
            seen[digest] = pdf
            yield pdf, texts

    def report(self, log):
        for pdf in self.failed:
            log(f"  ✗ 解密失敗：{pdf.relative_to(self.root)}")
        for pdf, orig in self.dupes:
            log(f"  = 重複檔案略過：{pdf.relative_to(self.root)}（同 {orig.relative_to(self.root)}）")


def run_dump(root: Path, out: Path, passwords, words_file: Path, log=print):
    """Write redacted page text of each PDF to out/dump/ for layout inspection."""
    words = load_words(words_file)
    batch = Batch(root, PasswordBook(passwords))
    target_root = out / "dump"
    n = 0
    for pdf, texts in batch:
        target = target_root / pdf.relative_to(root).with_suffix(".txt")
        target.parent.mkdir(parents=True, exist_ok=True)
        body = "\n".join(f"===== page {i + 1} =====\n{t}" for i, t in enumerate(texts))
        target.write_text(redact(body, words), encoding="utf-8")
        n += 1
    log(f"版面文字：輸出 {n} 份到 {target_root}")
    batch.report(log)
    return n


def run_extract(root: Path, out: Path, passwords, words_file: Path, log=print):
    """Parse all statements into out/transactions.csv and out/statements.csv.

    Returns {"txn_count": int, "status": Counter, "problems": [(status, file)]}.
    """
    if not root.is_dir():
        raise FileNotFoundError(f"找不到帳單資料夾：{root}")
    words = load_words(words_file)
    batch = Batch(root, PasswordBook(passwords))
    all_txns, stmts = [], []
    for pdf, texts in batch:
        rel = str(pdf.relative_to(root))
        log(f"處理中：{rel}")
        txns, sdate, total, parser = parse_statement(
            "\n".join(texts), bank=bank_of(pdf, root), source_file=rel, words=words)
        status, parsed = reconcile(txns, total)
        stmts.append({"source_file": rel, "parser": parser,
                      "statement_date": sdate.isoformat() if sdate else "",
                      "txn_count": len(txns), "parsed_sum": parsed,
                      "statement_total": "" if total is None else total, "status": status})
        all_txns.extend(txns)
    for pdf in batch.failed:
        stmts.append({"source_file": str(pdf.relative_to(root)), "status": "DECRYPT_FAIL"})

    out.mkdir(parents=True, exist_ok=True)
    with (out / "transactions.csv").open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=Transaction.columns())
        w.writeheader()
        w.writerows(t.row() for t in sorted(all_txns, key=lambda t: t.txn_date))
    with (out / "statements.csv").open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=STATEMENT_COLUMNS)
        w.writeheader()
        w.writerows(stmts)

    counts = Counter(s["status"] for s in stmts)
    problems = [(s["status"], s["source_file"]) for s in stmts if s["status"] != "OK"]
    log(f"\n交易 {len(all_txns)} 筆 → {out / 'transactions.csv'}")
    log("帳單核對：" + ("、".join(f"{k} {v}" for k, v in sorted(counts.items())) or "沒有找到任何 PDF"))
    for status, f in problems:
        log(f"  ! {status:<12} {f}")
    batch.report(log)
    if problems:
        log("非 OK 的帳單請輸出版面文字檢查，並查看 statements.csv。")
    return {"txn_count": len(all_txns), "status": counts, "problems": problems}


def run_analyze(out: Path, rules_file: Path, log=print):
    """Analyze out/transactions.csv; write out/analysis/. Returns the report text."""
    from .analyze import analyze, format_report, load_rules, load_transactions, write_outputs
    src = out / "transactions.csv"
    if not src.exists():
        raise FileNotFoundError(f"找不到 {src}，請先整理帳單。")
    rows = load_transactions(src)
    if not rows:
        log("沒有交易資料可分析。")
        return ""
    res = analyze(rows, load_rules(rules_file))
    text = format_report(res)
    write_outputs(res, out / "analysis")
    (out / "analysis" / "report.txt").write_text(text, encoding="utf-8-sig")
    log(text)
    log(f"\n明細與固定扣繳清單 → {out / 'analysis'}")
    return text
