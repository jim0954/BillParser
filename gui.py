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

from billtool.runner import default_rules, run_analyze, run_extract, sync_warning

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
    """Open an existing folder in the file manager; never creates folders from a typo."""
    if not path.is_dir():
        messagebox.showwarning(APP_TITLE, f"資料夾不存在：\n{path}")
        return
    try:
        if sys.platform == "win32":
            os.startfile(path)  # noqa: S606 - opens Explorer on a local folder
        else:
            subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", str(path)])
    except OSError as e:
        messagebox.showerror(APP_TITLE, f"無法開啟資料夾：\n{e}")


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title(APP_TITLE)
        self.geometry("820x640")
        self.minsize(680, 520)
        self.base = base_dir()
        self.passwords = []          # memory only; cleared after a run (optional) and on close
        self.msgs = queue.Queue()
        self.worker = None

        self.bills_var = tk.StringVar(value=str(self.base / "bills"))
        self.out_var = tk.StringVar(value=str(self.base / "output"))
        self.dump_var = tk.BooleanVar(value=False)
        self.clear_after_var = tk.BooleanVar(value=True)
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

        pw = ttk.LabelFrame(self, text="候選密碼（只放在記憶體中，不會寫入任何檔案）", padding=10)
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
        ttk.Checkbutton(pw, text="整理完成後自動清除密碼", variable=self.clear_after_var).grid(
            row=3, column=0, columnspan=4, sticky="w", pady=(4, 0))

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
                    try:
                        self._finish(*payload)
                    except Exception as e:  # keep the log pump alive whatever happens
                        self._write(f"錯誤：{type(e).__name__}: {e}")
        except queue.Empty:
            pass
        finally:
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
        if self.pw_entry.get():          # typed but not yet added: use it, and clear the box
            self._add_password()
        bills, out = Path(self.bills_var.get()), Path(self.out_var.get())
        if not bills.is_dir():
            messagebox.showwarning(APP_TITLE, f"找不到帳單資料夾：\n{bills}")
            return
        if not self.passwords and not messagebox.askyesno(
                APP_TITLE, "還沒有輸入任何密碼，只能處理未加密的帳單。要繼續嗎？"):
            return
        words = self.base / "redact_words.txt"
        rules = default_rules(self.base / "merchant_rules.csv", resource("merchant_rules.example.csv"))
        warning = sync_warning(self.base, bills, out, words if words.exists() else None)
        if warning:
            self._write(warning)
            if not messagebox.askyesno(APP_TITLE, warning + "\n\n仍要繼續嗎？", icon="warning"):
                return
        dump = self.dump_var.get()
        if dump and not messagebox.askyesno(APP_TITLE, (
                "版面文字是帳單整頁內容。程式會自動遮蔽身分證、卡號、電話、帳號、"
                "姓名／地址欄位，但無法保證完全遮乾淨。\n\n"
                + ("⚠ 尚未設定 redact_words.txt（自訂敏感詞，例如姓名、住址），遮蔽會更不完整。\n\n"
                   if not words.exists() else "")
                + "分享任何版面文字前，請逐行確認沒有個資。要繼續嗎？"), icon="warning"):
            return

        self.start_btn.configure(state="disabled")
        self.progress.start(12)
        self.status_var.set("處理中…")
        self._write("=" * 40)
        self._write(f"敏感詞檔：{'已使用 redact_words.txt' if words.exists() else '未設定（只套用內建規則）'}")
        self._write(f"分類規則：{rules.name}")
        args = (bills, out, list(self.passwords), words, rules, dump)
        self.worker = threading.Thread(target=self._work, args=args, daemon=True)
        self.worker.start()

    def _work(self, bills, out, passwords, words, rules, dump):
        try:
            result = run_extract(bills, out, passwords, words, log=self.log, dump=dump)
            if result["txn_count"]:
                self.log("\n========== 刷卡習慣分析 ==========")
                run_analyze(out, rules, log=self.log)
            self.msgs.put(("done", (result, None)))
        except Exception as e:  # report every failure in the window
            self.msgs.put(("done", (None, e)))
        finally:
            passwords.clear()

    def _finish(self, result, error):
        self.progress.stop()
        self.start_btn.configure(state="normal")
        if self.clear_after_var.get():
            self._clear_passwords()
            self._write("密碼已清除。")
        if error:
            self.status_var.set("發生錯誤")
            self._write(f"\n錯誤：{type(error).__name__}: {error}")
            messagebox.showerror(APP_TITLE, f"處理失敗：\n{error}")
            return
        if not result["found"]:
            self.status_var.set("沒有找到 PDF")
            messagebox.showwarning(APP_TITLE, f"帳單資料夾裡沒有 PDF：\n{self.bills_var.get()}\n\n請先把帳單放進去。")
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
        if self.worker and self.worker.is_alive() and not messagebox.askyesno(
                APP_TITLE, "還在整理中，確定要關閉嗎？\n（已寫出的檔案不會損毀，但這次的結果可能不完整）"):
            return
        self._clear_passwords()
        self.pw_entry.delete(0, "end")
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
