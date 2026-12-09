# BillParser：離線信用卡帳單整理器

在**本機離線**批次解密加密的信用卡電子帳單（PDF），抽出交易明細成為結構化 CSV，並核對帳單總額，再分析刷卡習慣（每月趨勢、類別、常去商店、固定扣繳）。

## 安全設計

- **完全離線**：不連網，不呼叫任何外部 API。
- **密碼不寫入檔案**：密碼只放在記憶體中（視窗版預設在整理完成後自動清除）。
- **不產生解密後的 PDF**：解密和抽字都在記憶體中完成。
- **只保留需要的欄位**：輸出只有日期、商店、金額、卡號末四碼等。商店說明欄和檔名都會再經過打碼：身分證／居留證、卡號（只留末四碼）、手機／市話、Email、10 碼以上的帳號或條碼、自訂敏感詞（不分大小寫，容許字間空白）。
- **版面文字額外遮蔽**：除錯用的版面文字另外遮蔽「持卡人／姓名／地址／信用額度」欄位和住址行，輸出前會跳出個資提醒。
- **Excel 安全**：CSV 中以 `= + - @` 開頭的文字會加上 `'`，避免 Excel 當成公式執行。
- **Git 防呆**：`.gitignore` 排除 `bills/`、`output/`、`dump/`、`analysis/`、所有 PDF／CSV、`redact_words.txt`、`merchant_rules.csv`。
- **雲端同步警告**：帳單、輸出或敏感詞檔位於 OneDrive／SharePoint／Google Drive（含「我的雲端硬碟」）／Dropbox／iCloud／Synology Drive／Nextcloud 等同步資料夾或網路磁碟時，會跳出警告。

### 已知限制

- Python 無法從記憶體中真正抹除字串，Windows 也可能把記憶體內容換頁到硬碟。密碼不會寫入任何檔案，但做不到「記憶體立即歸零」。
- 輸出的 CSV、報表和版面文字都是明文。建議開啟 BitLocker 磁碟加密，或用完後刪除 `output` 資料夾。
- 自動遮蔽無法保證完全乾淨。分享任何輸出內容前，請逐行確認。

## 一般使用：下載 exe，雙擊執行（不需安裝 Python）

1. 到 [Releases](https://github.com/jim0954/BillParser/releases) 下載最新版的 `BillParser.zip`（固定連結，永遠是最新版：<https://github.com/jim0954/BillParser/releases/latest/download/BillParser.zip>），解壓縮到一個**非雲端同步**的資料夾，例如 `D:\BillParser\`。
   - 直接下載 `BillParser.exe` 也可以，但 Edge / Chrome 會因為程式沒有付費簽章而多問兩次「保留」；下載 zip 不會。
   - （建議）核對檔案沒被調包：在 PowerShell 執行 `Get-FileHash BillParser.exe`，結果應與同一個 Release 的 `BillParser.exe.sha256` 相同。
2. 雙擊 `BillParser.exe`。第一次執行若出現「Windows 已保護您的電腦」，點「其他資訊」→「仍要執行」（程式沒有付費的程式碼簽章）。
3. 程式會在 exe 旁邊建立 `bills` 資料夾。把帳單 PDF **全部直接放進去**即可，不用分類：程式會依檔名（例如 `ESUN`、`TSB`、`永豐`）和帳單內容自動判斷銀行。若自己建了子資料夾，則以資料夾名稱為準。
4. 在視窗中輸入所有可能的帳單密碼（每組按 Enter），按「▶ 開始整理」。
5. 完成後，結果在 exe 旁邊的 `output` 資料夾：
   - `transactions.csv`：所有交易，可用 Excel 開啟（用 Excel 存檔過也能再分析）
   - `statements.csv`：每份帳單的核對結果
   - `analysis\report.txt`：刷卡習慣分析報表
   - `analysis\recurring.csv`：固定扣繳候選清單

（選用）在 exe 旁邊放 `redact_words.txt`（自訂敏感詞）或 `merchant_rules.csv`（自訂商店分類），格式參考 Releases 中的範例檔。

## 進階：用 Python 執行命令列版

```powershell
git clone https://github.com/jim0954/BillParser.git
cd BillParser
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

> 請在 **PowerShell 或 cmd** 執行。Git Bash（mintty）下 `getpass` 可能會顯示輸入的字元或卡住。

## 使用方式

1. 把帳單 PDF 全部放進 `bills/`，不用分類。銀行由檔名（例如 `ESUN`、`TSB`、`永豐`）或帳單內容自動判斷；若有子資料夾，則以資料夾名稱為準。
2. （選用）複製 `redact_words.example.txt` 為 `redact_words.txt`，填入姓名、地址等。
3. （選用）複製 `merchant_rules.example.csv` 為 `merchant_rules.csv`，自訂商店分類。
4. 執行：

```powershell
python gui.py             # 視窗版（同 exe）
python bills.py extract   # 解析交易 → output/transactions.csv、output/statements.csv
python bills.py analyze   # 分析報表 → 終端機 + output/analysis/
python bills.py dump      # 輸出打碼後的頁面文字 → output/dump/（解析有問題時用）
```

## 帳單核對（重要）

`extract` 會把解析出的「新增款項」加總（不含繳款），和帳單上的「本期新增款項」比對，結果寫在 `output/statements.csv`：

| status | 意義 |
|---|---|
| `OK` | 加總吻合（誤差 ≤ 1 元）。檔名含 PaymentSlip / 繳款單的繳款單也是 OK，note 欄會註明 |
| `MISMATCH` | 有交易漏抽或多抽 |
| `NO_TOTAL` | 找不到帳單總額欄位，無法核對 |
| `NO_TXN` | 一筆交易都沒抽到，版面不支援 |
| `DECRYPT_FAIL` | 所有候選密碼都打不開 |

`statement_total` 是「本期新增款項」，不是要繳的錢。帳單上的前期應繳和本期應繳另外列在 `previous_balance`、`amount_due` 兩欄：上期沒繳完的錢會滾進本期應繳，所以 `amount_due` 可能比 `statement_total` 大（例：前期 253 未扣款 + 本期新增 408 = 本期應繳 661）。要和自己記的「每月繳多少」對照，請看 `amount_due`。

非 `OK` 的帳單，請在視窗版勾選「同時輸出版面文字」再執行一次（命令列版執行 `dump`），打開 `output/dump/` 下對應的 txt 檢查版面，再把**已手動確認無個資**的交易明細片段提供給開發者，新增該銀行的專屬解析器（`billtool/parse.py` 的 `PARSERS`）。

## 聯徵信用報告（只取信用卡部分）

把聯徵中心網路申請的「當事人綜合信用報告」PDF 放進帳單資料夾，和帳單一起整理即可。程式只讀信用卡兩張表，貸款、查詢紀錄、信用評分都不讀：

| 輸出 | 內容 |
|---|---|
| `jcic_cards.csv` | 表 K1 持卡紀錄：發卡機構、卡名、正附卡、發卡日、停卡日、使用狀態 |
| `jcic_card_months.csv` | 表 K2 每月帳款：結帳日、額度、本期應付帳款、未到期待付款、上期繳款狀況、預借現金、債權狀態 |

- `jcic_card_months.csv` 的 `check` 欄把每月「本期應付帳款」和同銀行、同月份帳單的 `amount_due` 對照：`一致`、`不一致`，或 `沒有帳單`（那個月的帳單沒放進來）。
- 報告上的數字浮水印（R 和數字）會被 pdfplumber 混進表格，例如把 `0元` 讀成 `20元`。程式會先移除浮水印，再用報告的「信用卡帳款總餘額」核對明細，對不上就在 `statements.csv` 標 `MISMATCH`，note 欄寫原因。
- 報告的檔名常含本人姓名，所以輸出和版面文字一律改稱 `聯徵報告_<印表日期>`。姓名、身分證號、報表編號在版面文字裡都會遮掉。

## 目前支援的版面

內建的通用解析器支援「一筆交易一行，開頭為消費日（可再接入帳日），結尾為新臺幣金額」的常見格式，涵蓋：

- 民國／西元日期，以及 `MM/DD` 跨年推算
- 外幣（`USD 12.50 398`）
- 分期（`02/12期`）
- 退款（負數或 `200-`）
- 繳款、手續費／利息的分類
- 依「卡號」行判斷卡片末四碼

各銀行的實際版面差異很大，尚未用真實帳單驗證過，請以 `statements.csv` 的核對結果為準。

## 測試

```powershell
pip install --require-hashes -r requirements-test.lock
python -m unittest -v
```

測試只使用程式產生的假帳單。端對端 PDF 測試需要 `reportlab` 和中文字型（Windows 會自動使用微軟正黑體）。

## 發布新版 exe（維護者）

**一鍵發布（建議）**

1. 打開 [Actions → Build Windows exe](https://github.com/jim0954/BillParser/actions/workflows/build-exe.yml)。
2. 按右側的 **Run workflow**，分支選 `main`，在「要發布的版本號」填入新版本（3 或 4 段數字，例如 `26.12.8.1` 或 `0.2.0`），按綠色的 **Run workflow**。
3. 約 5–10 分鐘後，GitHub 會自動完成測試、打包、自我測試，並建立 Release（例如 `v26.12.8.1`），附上 `BillParser.zip`（含 exe、SHA-256 與範例檔）以及單獨的 `BillParser.exe`。

版本號格式錯誤、不是從 `main` 分支執行，或該版本已經存在時，會直接失敗，不會發布。版本號留空則只測試和打包，不發布。

**手動發布（備用）**：在 Releases → **Draft a new release** 自己建立 tag 並 **Publish release**，GitHub 會自動把 exe 和校驗碼附加上去。

平常推送到 `main` 只會測試和打包（exe 放在該次 Actions 執行的 Artifacts），不會發布。

### 套件版本鎖定

所有建置和測試用的套件都鎖定版本與雜湊值（`requirements-build.lock`、`requirements-test.lock`），CI 以 `--require-hashes` 安裝。要更新套件時：

```powershell
uv pip compile requirements-build.in --python-platform windows --python-version 3.12 --generate-hashes -o requirements-build.lock
uv pip compile requirements-test.in --python-platform windows --python-version 3.12 --generate-hashes -o requirements-test.lock
```
