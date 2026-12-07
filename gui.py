"""BillParser window app. Packaged into BillParser.exe by PyInstaller."""
import os
import queue
import subprocess
import sys
import threading
import tkinter as tk
import tkinter.font as tkfont
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from tkinter.scrolledtext import ScrolledText

from billtool.pdfio import find_pdfs
from billtool.runner import run_analyze, run_dump, run_extract, sync_warning

APP_TITLE = "BillParser 離線信用卡帳單整理器"
MASKED = "●" * 8


def base_dir() -> Path:
    """Folder of the .exe when packaged, else of this script."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def resource(name: str) -> Path:
    """File bundled inside the .exe (PyInstaller --add-data), or next to the script."""
    return Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent)) / name


def open_folder(path: Path):
    path.mkdir(parents=True, exist_ok=True)
    if sys.platform == "win32":
        os.startfile(path)  # noqa: S606 - opens Explorer on a local folder
    else:
        subprocess.Popen(["xdg-open", str(path)])


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title(APP_TITLE)
        self.geometry("820x640")
        self.minsize(680, 520)
        self.base = base_dir()
        self.passwords = []          # memory only, cleared on close
        self.msgs = queue.Queue()
        self.worker = None

        self.bills_var = tk.StringVar(value=str(self.base / "bills"))
        self.out_var = tk.StringVar(value=str(self.base / "output"))
        self.dump_var = tk.BooleanVar(value=False)
        self.status_var = tk.StringVar(value="準備就緒")

        self._build()
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.after(100, self._drain)
        self._startup_messages()

    # ---------- layout ----------
    def _build(self):
        pad = {"padx": 8, "pady": 4}
        top = ttk.Frame(self, padding=10)
        top.pack(fill="x")
        top.columnconfigure(1, weight=1)

        ttk.Label(top, text="帳單資料夾").grid(row=0, column=0, sticky="w", **pad)
        ttk.Entry(top, textvariable=self.bills_var).grid(row=0, column=1, sticky="ew", **pad)
        ttk.Button(top, text="瀏覽…", command=lambda: self._browse(self.bills_var)).grid(row=0, column=2, **pad)

        ttk.Label(top, text="輸出資料夾").grid(row=1, column=0, sticky="w", **pad)
        ttk.Entry(top, textvariable=self.out_var).grid(row=1, column=1, sticky="ew", **pad)
        ttk.Button(top, text="瀏覽…", command=lambda: self._browse(self.out_var)).grid(row=1, column=2, **pad)

        pw = ttk.LabelFrame(self, text="候選密碼（只存在記憶體中，關閉程式即清除）", padding=10)
        pw.pack(fill="x", padx=10)
        pw.columnconfigure(0, weight=1)
        self.pw_entry = ttk.Entry(pw, show="●")
        self.pw_entry.grid(row=0, column=0, sticky="ew", padx=(0, 8))
        self.pw_entry.bind("<Return>", lambda e: self._add_password())
        ttk.Button(pw, text="加入", command=self._add_password).grid(row=0, column=1)
        ttk.Button(pw, text="移除選取", command=self._remove_password).grid(row=0, column=2, padx=4)
        ttk.Button(pw, text="全部清除", command=self._clear_passwords).grid(row=0, column=3)
        self.pw_list = tk.Listbox(pw, height=4, activestyle="none")
        self.pw_list.grid(row=1, column=0, columnspan=4, sticky="ew", pady=(8, 0))
        ttk.Label(pw, text="例如：身分證字號（大寫／小寫）、生日 YYYYMMDD 等，每輸入一組按 Enter。",
                  foreground="#666").grid(row=2, column=0, columnspan=4, sticky="w", pady=(4, 0))

        actions = ttk.Frame(self, padding=(10, 8))
        actions.pack(fill="x")
        self.start_btn = ttk.Button(actions, text="▶ 開始整理", command=self._start)
        self.start_btn.pack(side="left")
        ttk.Checkbutton(actions, text="同時輸出版面文字（解析失敗時除錯用）",
                        variable=self.dump_var).pack(side="left", padx=12)
        ttk.Button(actions, text="開啟輸出資料夾",
                   command=lambda: open_folder(Path(self.out_var.get()))).pack(side="right")
        ttk.Button(actions, text="開啟帳單資料夾",
                   command=lambda: open_folder(Path(self.bills_var.get()))).pack(side="right", padx=6)

        self.progress = ttk.Progressbar(self, mode="indeterminate")
        self.progress.pack(fill="x", padx=10)
        ttk.Label(self, textvariable=self.status_var).pack(anchor="w", padx=10, pady=(4, 0))

        self.log_box = ScrolledText(self, height=18, font=self._mono_font(), state="disabled")
        self.log_box.pack(fill="both", expand=True, padx=10, pady=(4, 10))

    def _mono_font(self):
        families = set(tkfont.families(self))
        for name in ("MingLiU", "細明體", "Noto Sans Mono CJK TC", "WenQuanYi Zen Hei Mono"):
            if name in families:
                return (name, 11)
        return ("Courier", 10)

    # ---------- helpers ----------
    def _browse(self, var):
        chosen = filedialog.askdirectory(initialdir=var.get() or str(self.base))
        if chosen:
            var.set(chosen)

    def _add_password(self):
        pw = self.pw_entry.get()
        self.pw_entry.delete(0, "end")
        if not pw or pw in self.passwords:
            return
        self.passwords.append(pw)
        self.pw_list.insert("end", f"密碼 {len(self.passwords)}   {MASKED}")

    def _remove_password(self):
        for i in reversed(self.pw_list.curselection()):
            del self.passwords[i]
        self._refresh_pw_list()

    def _clear_passwords(self):
        self.passwords.clear()
        self._refresh_pw_list()

    def _refresh_pw_list(self):
        self.pw_list.delete(0, "end")
        for i in range(len(self.passwords)):
            self.pw_list.insert("end", f"密碼 {i + 1}   {MASKED}")

    def log(self, text):
        """Thread-safe: worker threads put text on the queue."""
        self.msgs.put(("log", text))

    def _write(self, text):
        self.log_box.configure(state="normal")
        self.log_box.insert("end", text + "\n")
        self.log_box.see("end")
        self.log_box.configure(state="disabled")

    def _drain(self):
        try:
            while True:
                kind, payload = self.msgs.get_nowait()
                if kind == "log":
                    self._write(payload)
                elif kind == "done":
                    self._finish(*payload)
        except queue.Empty:
            pass
        self.after(100, self._drain)

    def _startup_messages(self):
        bills = Path(self.bills_var.get())
        if not bills.exists():
            bills.mkdir(parents=True, exist_ok=True)
            self._write(f"已建立帳單資料夾：{bills}")
        self._write("使用步驟：")
        self._write("  1. 把帳單 PDF 放進帳單資料夾，每家銀行一個子資料夾，例如 bills\\國泰\\2024-01.pdf")
        self._write("  2. 輸入所有可能的帳單密碼，每組按 Enter 加入")
        self._write("  3. 按「開始整理」")
        self._write("本程式完全離線，不會連網。\n")
        warning = sync_warning(self.base, bills, Path(self.out_var.get()))
        if warning:
            self._write(warning + "\n")

    # ---------- run ----------
    def _start(self):
        if self.worker and self.worker.is_alive():
            return
        bills, out = Path(self.bills_var.get()), Path(self.out_var.get())
        if not bills.is_dir() or not find_pdfs(bills):
            messagebox.showwarning(APP_TITLE, f"帳單資料夾裡沒有 PDF：\n{bills}\n\n請先把帳單放進去。")
            return
        if not self.passwords and not messagebox.askyesno(
                APP_TITLE, "還沒有輸入任何密碼，只能處理未加密的帳單。要繼續嗎？"):
            return
        words = self.base / "redact_words.txt"
        rules = self.base / "merchant_rules.csv"
        if not rules.exists():
            rules = resource("merchant_rules.example.csv")
        warning = sync_warning(bills, out)
        if warning:
            self._write(warning)

        self.start_btn.configure(state="disabled")
        self.progress.start(12)
        self.status_var.set("處理中…")
        self._write("=" * 40)
        self._write(f"敏感詞檔：{'使用 ' + str(words) if words.exists() else '未設定（只套用內建規則）'}")
        self._write(f"分類規則：{rules.name}")
        args = (bills, out, list(self.passwords), words, rules, self.dump_var.get())
        self.worker = threading.Thread(target=self._work, args=args, daemon=True)
        self.worker.start()

    def _work(self, bills, out, passwords, words, rules, dump):
        try:
            result = run_extract(bills, out, passwords, words, log=self.log)
            if dump:
                run_dump(bills, out, passwords, words, log=self.log)
            if result["txn_count"]:
                self.log("\n========== 刷卡習慣分析 ==========")
                run_analyze(out, rules, log=self.log)
            self.msgs.put(("done", (result, None)))
        except Exception as e:  # report every failure in the window
            self.msgs.put(("done", (None, e)))

    def _finish(self, result, error):
        self.progress.stop()
        self.start_btn.configure(state="normal")
        if error:
            self.status_var.set("發生錯誤")
            self._write(f"\n錯誤：{type(error).__name__}: {error}")
            messagebox.showerror(APP_TITLE, f"處理失敗：\n{error}")
            return
        ok = result["status"].get("OK", 0)
        total = sum(result["status"].values())
        self.status_var.set(f"完成：交易 {result['txn_count']} 筆，帳單核對 OK {ok}/{total}")
        msg = f"交易 {result['txn_count']} 筆\n帳單核對 OK：{ok} / {total} 份"
        if result["problems"]:
            msg += ("\n\n有帳單沒有核對成功，詳見視窗紀錄與 statements.csv。"
                    "\n可勾選「同時輸出版面文字」再執行一次，以檢查版面。")
        if messagebox.askyesno(APP_TITLE, msg + "\n\n要開啟輸出資料夾嗎？"):
            open_folder(Path(self.out_var.get()))

    def _on_close(self):
        self.passwords.clear()
        self.destroy()


def selftest(bills: Path, out: Path) -> int:
    """Headless check of the packaged exe, used by CI on synthetic PDFs only.

    The password comes from BILLPARSER_SELFTEST_PW. Writes out/selftest.log.
    """
    import traceback
    out.mkdir(parents=True, exist_ok=True)
    lines = []
    ok = False
    try:
        pw = os.environ.get("BILLPARSER_SELFTEST_PW", "")
        result = run_extract(bills, out, [pw], Path("__none__.txt"), log=lines.append)
        run_analyze(out, resource("merchant_rules.example.csv"), log=lines.append)
        ok = result["txn_count"] > 0 and not result["problems"]
        app = App()
        app.update()
        app.destroy()
        lines.append("GUI window: ok")
    except Exception:
        lines.append(traceback.format_exc())
        ok = False
    lines.append(f"SELFTEST {'PASS' if ok else 'FAIL'}")
    (out / "selftest.log").write_text("\n".join(lines), encoding="utf-8")
    return 0 if ok else 1


def main():
    # A windowed .exe has no console: give library warnings somewhere harmless to go.
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")
    if len(sys.argv) == 4 and sys.argv[1] == "--selftest":
        sys.exit(selftest(Path(sys.argv[2]), Path(sys.argv[3])))
    App().mainloop()


if __name__ == "__main__":
    main()
