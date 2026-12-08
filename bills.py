"""Offline credit-card statement tool (command line). For the window app, run gui.py.

  python bills.py dump      # decrypt + write redacted page text, to check layouts
  python bills.py extract   # decrypt + parse -> output/transactions.csv, output/statements.csv
  python bills.py analyze   # spending report from output/transactions.csv
"""
import argparse
import sys
from pathlib import Path

from billtool.pdfio import prompt_passwords
from billtool.runner import default_rules, run_analyze, run_dump, run_extract, sync_warning

EXAMPLE_RULES = Path(__file__).resolve().parent / "merchant_rules.example.csv"


def main(argv=None):
    ap = argparse.ArgumentParser(description="離線信用卡帳單整理器")
    ap.add_argument("--bills", default="bills", help="帳單 PDF 資料夾（每家銀行一個子資料夾）")
    ap.add_argument("--out", default="output")
    ap.add_argument("--words", default="redact_words.txt", help="自訂敏感詞檔")
    ap.add_argument("--rules", default="merchant_rules.csv", help="商店分類規則（找不到時使用範例規則）")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("dump", help="解密並輸出打碼後的頁面文字，用來檢查版面")
    sub.add_parser("extract", help="解析交易並核對帳單總額")
    sub.add_parser("analyze", help="分析刷卡習慣")
    args = ap.parse_args(argv)
    # Redirected output on Windows may use a legacy code page; never crash on Chinese text.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")

    bills, out, words = Path(args.bills), Path(args.out), Path(args.words)
    warning = sync_warning(Path.cwd(), bills, out, words if words.exists() else None)
    if warning:
        print(warning)
    try:
        if args.cmd in ("dump", "extract"):
            if not bills.is_dir():   # check before asking for any password
                raise FileNotFoundError(f"找不到帳單資料夾：{bills}")
            run = run_dump if args.cmd == "dump" else run_extract
            run(bills, out, prompt_passwords(), words)
        else:
            run_analyze(out, default_rules(Path(args.rules), EXAMPLE_RULES))
    except (FileNotFoundError, ValueError) as e:
        sys.exit(str(e))


if __name__ == "__main__":
    main()
