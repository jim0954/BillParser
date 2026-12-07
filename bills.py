"""Offline credit-card statement tool.

  python bills.py dump      # decrypt + write redacted page text, to check layouts
  python bills.py extract   # decrypt + parse -> output/transactions.csv, output/statements.csv
  python bills.py analyze   # spending report from output/transactions.csv
"""
import argparse
import csv
import sys
from pathlib import Path

from billtool.pdfio import DecryptError, PasswordBook, find_pdfs, prompt_passwords, read_pdf
from billtool.parse import Transaction, parse_statement, reconcile
from billtool.redact import load_words, redact

SYNC_MARKERS = ("onedrive", "dropbox", "google drive", "googledrive", "icloud")


def warn_if_synced(path: Path):
    p = str(path.resolve()).lower()
    if any(m in p for m in SYNC_MARKERS):
        print(f"⚠ 警告：{path.resolve()} 位於雲端同步資料夾，帳單與輸出可能被上傳。建議移到非同步資料夾。")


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

    def report(self):
        for pdf in self.failed:
            print(f"  ✗ 解密失敗：{pdf.relative_to(self.root)}")
        for pdf, orig in self.dupes:
            print(f"  = 重複檔案略過：{pdf.relative_to(self.root)}（同 {orig.relative_to(self.root)}）")


def cmd_dump(args):
    root, out = Path(args.bills), Path(args.out) / "dump"
    words = load_words(Path(args.words))
    batch = Batch(root, PasswordBook(prompt_passwords()))
    n = 0
    for pdf, texts in batch:
        target = out / pdf.relative_to(root).with_suffix(".txt")
        target.parent.mkdir(parents=True, exist_ok=True)
        body = "\n".join(f"===== page {i + 1} =====\n{t}" for i, t in enumerate(texts))
        target.write_text(redact(body, words), encoding="utf-8")
        n += 1
    print(f"\n完成：輸出 {n} 份到 {out}")
    batch.report()


def cmd_extract(args):
    root, out = Path(args.bills), Path(args.out)
    words = load_words(Path(args.words))
    batch = Batch(root, PasswordBook(prompt_passwords()))
    all_txns, stmts = [], []
    for pdf, texts in batch:
        rel = str(pdf.relative_to(root))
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
    cols = ["source_file", "parser", "statement_date", "txn_count", "parsed_sum", "statement_total", "status"]
    with (out / "statements.csv").open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        w.writerows(stmts)

    counts = {}
    for s in stmts:
        counts[s["status"]] = counts.get(s["status"], 0) + 1
    print(f"\n交易 {len(all_txns)} 筆 → {out / 'transactions.csv'}")
    print("帳單核對：" + "、".join(f"{k} {v}" for k, v in sorted(counts.items())))
    for s in stmts:
        if s["status"] != "OK":
            print(f"  ! {s['status']:<12} {s['source_file']}")
    batch.report()
    if any(s["status"] != "OK" for s in stmts):
        print("非 OK 的帳單請用 `python bills.py dump` 檢查版面，並查看 statements.csv。")


def cmd_analyze(args):
    from billtool.analyze import analyze, load_rules, load_transactions, print_report, write_outputs
    src = Path(args.out) / "transactions.csv"
    if not src.exists():
        sys.exit(f"找不到 {src}，請先執行 `python bills.py extract`。")
    res = analyze(load_transactions(src), load_rules(Path(args.rules)))
    print_report(res)
    write_outputs(res, Path(args.out) / "analysis")
    print(f"\n明細與固定扣繳清單 → {Path(args.out) / 'analysis'}")


def main(argv=None):
    ap = argparse.ArgumentParser(description="離線信用卡帳單整理器")
    ap.add_argument("--bills", default="bills", help="帳單 PDF 資料夾（每家銀行一個子資料夾）")
    ap.add_argument("--out", default="output")
    ap.add_argument("--words", default="redact_words.txt", help="自訂敏感詞檔")
    ap.add_argument("--rules", default="merchant_rules.csv", help="商店分類規則")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("dump", help="解密並輸出打碼後的頁面文字，用來檢查版面")
    sub.add_parser("extract", help="解析交易並核對帳單總額")
    sub.add_parser("analyze", help="分析刷卡習慣")
    args = ap.parse_args(argv)
    warn_if_synced(Path.cwd())
    {"dump": cmd_dump, "extract": cmd_extract, "analyze": cmd_analyze}[args.cmd](args)


if __name__ == "__main__":
    main()
