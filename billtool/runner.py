"""Core workflows shared by the CLI (bills.py) and the GUI (gui.py).

Each function reports progress through a `log(str)` callable. File names are
redacted before they are logged or written, since bank downloads may carry an ID.
"""
import re
from collections import Counter
from pathlib import Path

from . import banks, jcic
from .fileio import write_csv, write_text_atomic
from .parse import Transaction, find_balances, parse_statement, reconcile
from .pdfio import DecryptError, PasswordBook, find_pdfs, read_pdf
from .redact import load_words, redact, redact_page

# Lower-case path fragments of folders that sync to the cloud or a network share.
SYNC_MARKERS = ("onedrive", "sharepoint", "dropbox", "google drive", "googledrive", "my drive",
                "我的雲端硬碟", "icloud", "synologydrive", "nextcloud", "owncloud", "pcloud",
                "megasync", "\\mega\\", "\\box\\", "/box/", "box sync")
STATEMENT_COLUMNS = ["source_file", "bank", "parser", "statement_date", "txn_count",
                     "parsed_sum", "statement_total", "status", "previous_balance", "amount_due",
                     "error", "note"]
# Payment slips are sent alongside statements and hold no transactions. Only the file
# name decides: statements often carry a slip section, so the text cannot.
PAYMENT_SLIP = re.compile(r"payment[\s_-]*slip|payslip|繳款單|繳款聯", re.IGNORECASE)


def sync_warning(*paths: Path) -> str:
    """Warn about every path inside a cloud-synced folder or on a network share; '' if none."""
    hits = []
    for p in paths:
        if p is None:
            continue
        full = str(Path(p).resolve())
        low = full.lower()
        if full.startswith("\\\\") or any(m in low for m in SYNC_MARKERS):
            hits.append(full)
    if not hits:
        return ""
    return ("⚠ 警告：以下位置可能是雲端同步資料夾或網路磁碟，帳單、輸出或敏感詞檔可能被上傳：\n"
            + "\n".join(f"   {h}" for h in dict.fromkeys(hits))
            + "\n   建議移到本機的非同步資料夾。")


def default_rules(preferred: Path, fallback: Path) -> Path:
    """Use the user's merchant_rules.csv when present, else the bundled example."""
    return preferred if preferred.exists() else fallback


class Batch:
    """Iterate unique, readable PDFs under root.

    One bad file never stops the batch: wrong passwords go to `failed`, damaged or
    unreadable files to `broken`, repeated downloads to `dupes`.
    """

    def __init__(self, root: Path, book: PasswordBook, words=()):
        self.root, self.book, self.words = root, book, words
        self.failed, self.broken, self.dupes = [], [], []
        self.found = 0

    def name(self, pdf: Path) -> str:
        """Relative path with personal data masked."""
        return redact(str(pdf.relative_to(self.root)), self.words)

    def __iter__(self):
        seen = {}
        for pdf in find_pdfs(self.root):
            self.found += 1
            try:
                # Group passwords by bank when the file name tells us, else by folder.
                key = banks.from_filename(pdf.name) or pdf.parent
                texts, digest = read_pdf(pdf, self.book, key)
            except DecryptError:
                self.failed.append(pdf)
                continue
            except Exception as e:  # damaged, empty or unsupported PDF
                self.broken.append((pdf, type(e).__name__))
                continue
            if digest in seen:
                self.dupes.append((pdf, seen[digest]))
                continue
            seen[digest] = pdf
            yield pdf, texts

    def report(self, log):
        for pdf in self.failed:
            log(f"  ✗ 解密失敗：{self.name(pdf)}")
        for pdf, err in self.broken:
            log(f"  ✗ 無法讀取（檔案損毀或格式不支援，{err}）：{self.name(pdf)}")
        for pdf, orig in self.dupes:
            log(f"  = 重複檔案略過：{self.name(pdf)}（同 {self.name(orig)}）")


def _csv_row(t: Transaction) -> dict:
    """Card as ****0005 so Excel keeps the leading zeros (it shows plain 0005 as 5)."""
    row = t.row()
    if row["card_last4"]:
        row["card_last4"] = f"****{row['card_last4']}"
    return row


def _require_dir(root: Path):
    if not root.is_dir():
        raise FileNotFoundError(f"找不到帳單資料夾：{root}")


def _name(batch: Batch, pdf: Path, texts) -> str:
    """A 聯徵 report is renamed by its print date: people save it under their own name."""
    if jcic.is_report(texts):
        folder = Path(batch.name(pdf)).parent
        return str(folder / f"聯徵報告_{jcic.report_date(texts) or '日期不明'}.pdf")
    return batch.name(pdf)


def _write_dump(batch: Batch, pdf: Path, texts, target_root: Path):
    target = target_root / Path(_name(batch, pdf, texts)).with_suffix(".txt")
    body = "\n".join(f"===== page {i + 1} =====\n{t}" for i, t in enumerate(texts))
    notes = getattr(texts, "notes", [])
    if notes:   # how the watermark was told apart, without any of the text
        body += "\n===== 浮水印移除（字型 大小 顏色：字數）=====\n" + "\n".join(
            f"page {i + 1}\n{n}" for i, n in enumerate(notes))
    write_text_atomic(target, redact_page(body, batch.words))


def _jcic_row(name, texts, reports) -> dict:
    """The statements.csv row for a 聯徵 report: OK when every row read cleanly."""
    row = {"source_file": name, "bank": "聯徵", "parser": "JCIC"}
    try:
        rep = jcic.parse(texts)
    except Exception as e:  # a parser bug must not lose the other statements
        return {**row, "status": "PARSE_ERROR", "error": type(e).__name__}
    reports.append(rep)
    status = "OK" if rep.months and not rep.problems else ("NO_TXN" if not rep.months else "MISMATCH")
    note = f"信用卡 {len(rep.cards)} 張、帳款 {len(rep.months)} 筆"
    if rep.problems:
        note += "；" + "；".join(rep.problems)
    return {**row, "statement_date": rep.report_date, "txn_count": len(rep.months),
            "statement_total": "" if rep.stated_total is None else rep.stated_total,
            "status": status, "note": note}


def _write_jcic(reports, stmts, out: Path, log):
    """jcic_cards.csv and jcic_card_months.csv; each month checked against the statements."""
    bills = [s for s in stmts if s.get("parser") != "JCIC"]
    cards, months = [], []
    for rep in reports:
        jcic.check_against_statements(rep, bills)
        cards.extend(rep.cards)
        months.extend(rep.months)
    write_csv(out / "jcic_cards.csv", jcic.CARD_COLUMNS, cards)
    write_csv(out / "jcic_card_months.csv", jcic.MONTH_COLUMNS,
              sorted(months, key=lambda m: (m["bank"], m["statement_date"])))
    differ = sum(m["check"] == "不一致" for m in months)
    log(f"聯徵：信用卡 {len(cards)} 張、帳款 {len(months)} 筆 → {out / 'jcic_card_months.csv'}"
        + (f"（{differ} 筆和帳單的本期應繳不一致）" if differ else ""))


def run_dump(root: Path, out: Path, passwords, words_file: Path, log=print):
    """Write redacted page text of each PDF to out/dump/ for layout inspection."""
    _require_dir(root)
    batch = Batch(root, PasswordBook(passwords), load_words(words_file))
    n = 0
    for pdf, texts in batch:
        _write_dump(batch, pdf, texts, out / "dump")
        n += 1
    log(f"版面文字：輸出 {n} 份到 {out / 'dump'}（已自動遮蔽，分享前仍請逐行確認）")
    batch.report(log)
    return n


def run_extract(root: Path, out: Path, passwords, words_file: Path, log=print, dump=False):
    """Parse all statements into out/transactions.csv and out/statements.csv.

    With dump=True also writes redacted page text in the same pass (one decryption per file).
    Returns {"found": int, "txn_count": int, "status": Counter, "problems": [(status, file)]}.
    """
    _require_dir(root)
    batch = Batch(root, PasswordBook(passwords), load_words(words_file))
    all_txns, stmts, reports = [], [], []
    for pdf, texts in batch:
        name = _name(batch, pdf, texts)
        if dump:
            _write_dump(batch, pdf, texts, out / "dump")
        if jcic.is_report(texts):
            log(f"處理中：{name}（聯徵報告）")
            stmts.append(_jcic_row(name, texts, reports))
            continue
        bank = redact(banks.detect(pdf, root, "\n".join(texts[:2])), batch.words)
        log(f"處理中：{name}（{bank}）")
        try:
            txns, sdate, total, parser = parse_statement(
                "\n".join(texts), bank=bank,
                source_file=name, words=batch.words, filename=pdf.name)
            prev, due = find_balances("\n".join(texts))
        except Exception as e:  # a parser bug must not lose the other statements
            stmts.append({"source_file": name, "bank": bank, "status": "PARSE_ERROR",
                          "error": type(e).__name__})
            continue
        status, parsed = reconcile(txns, total)
        note = ""
        if status == "NO_TXN" and PAYMENT_SLIP.search(pdf.name):
            status, note = "OK", "繳款單，不是對帳單，沒有交易"
        stmts.append({"source_file": name, "bank": bank, "parser": parser,
                      "statement_date": sdate.isoformat() if sdate else "",
                      "txn_count": len(txns), "parsed_sum": parsed,
                      "statement_total": "" if total is None else total, "status": status,
                      "previous_balance": "" if prev is None else prev,
                      "amount_due": "" if due is None else due, "note": note})
        all_txns.extend(txns)
    for pdf in batch.failed:
        stmts.append({"source_file": batch.name(pdf), "bank": banks.detect(pdf, root),
                      "status": "DECRYPT_FAIL"})
    for pdf, err in batch.broken:
        stmts.append({"source_file": batch.name(pdf), "bank": banks.detect(pdf, root),
                      "status": "READ_ERROR", "error": err})

    if reports:
        _write_jcic(reports, stmts, out, log)
    write_csv(out / "transactions.csv", Transaction.columns(),
              (_csv_row(t) for t in sorted(all_txns, key=lambda t: t.txn_date)))
    write_csv(out / "statements.csv", STATEMENT_COLUMNS, stmts)

    counts = Counter(s["status"] for s in stmts)
    problems = [(s["status"], s["source_file"]) for s in stmts if s["status"] != "OK"]
    log(f"\n交易 {len(all_txns)} 筆 → {out / 'transactions.csv'}")
    log("帳單核對：" + ("、".join(f"{k} {v}" for k, v in sorted(counts.items())) or "沒有找到任何 PDF"))
    for status, f in problems:
        log(f"  ! {status:<12} {f}")
    batch.report(log)
    if dump:
        log(f"版面文字 → {out / 'dump'}（已自動遮蔽，分享前仍請逐行確認）")
    if problems:
        log("非 OK 的帳單請輸出版面文字檢查，並查看 statements.csv。")
    return {"found": batch.found, "txn_count": len(all_txns), "status": counts, "problems": problems}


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
    write_text_atomic(out / "analysis" / "report.txt", text, encoding="utf-8-sig")
    log(text)
    log(f"\n明細與固定扣繳清單 → {out / 'analysis'}")
    return text
