"""Self-check with synthetic data only. Run: python -m unittest -v"""
import csv
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

from billtool.analyze import analyze, find_recurring
from billtool.parse import (find_balances, find_statement_date, find_total, parse_amount, parse_statement,
                            reconcile, to_date)
from billtool.pdfio import DecryptError, PasswordBook, read_pdf
from billtool.redact import redact, redact_page

FAKE_STATEMENT = """\
範例銀行 信用卡帳單
持卡人 王小明 身分證 A123456789 手機 0912-345-678
帳單結帳日 113/01/20
卡號 4311-XXXX-XXXX-1234
消費日 入帳日 消費說明 新臺幣金額
12/28 12/30 全聯福利中心 1,234
01/03 01/05 NETFLIX.COM 390
01/05 01/06 AMAZON US USD 12.50 398
01/08 01/09 燦坤 3C 分期 02/12期 2,500
01/10 01/11 全聯福利中心退貨 200-
01/12 01/12 感謝您繳款 -15,000
01/15 01/15 國外交易手續費 6
卡號 ****-****-****-5678
01/18 01/19 台灣大哥大 0912345678 699
本期新增款項 5,027
本期應繳總額 5,027
"""


class RedactTest(unittest.TestCase):
    def test_builtin_patterns(self):
        out = redact("A123456789 0912-345-678 a.b@x.com 1234567890123 4311-1111-2222-1234")
        self.assertNotIn("A123456789", out)
        self.assertNotIn("0912", out)
        self.assertNotIn("a.b@x.com", out)
        self.assertNotIn("1234567890123", out)
        self.assertIn("****1234", out)            # card keeps last 4 only
        self.assertNotIn("4311", out)

    def test_amounts_and_dates_survive(self):
        text = "113/01/05 全聯 1,234,567 12.50"
        self.assertEqual(redact(text), text)

    def test_custom_words(self):
        self.assertEqual(redact("王小明 中山路", ["王小明", "中山路"]), "[REDACTED] [REDACTED]")


class ParseTest(unittest.TestCase):
    def setUp(self):
        self.txns, self.sdate, self.total, _ = parse_statement(
            FAKE_STATEMENT, bank="範例", source_file="範例/2024-01.pdf", words=["王小明"])

    def test_dates(self):
        self.assertEqual(to_date("113/01/05", None), date(2024, 1, 5))
        self.assertEqual(to_date("2024-01-05", None), date(2024, 1, 5))
        self.assertEqual(self.sdate, date(2024, 1, 20))
        self.assertEqual(self.txns[0].txn_date, "2023-12-28")   # year rollover

    def test_amounts(self):
        self.assertEqual(parse_amount("1,234"), 1234)
        self.assertEqual(parse_amount("200-"), -200)
        self.assertEqual(parse_amount("-15,000"), -15000)

    def test_fields(self):
        by = {t.description: t for t in self.txns}
        self.assertEqual(len(self.txns), 8)
        self.assertEqual(by["AMAZON US"].currency, "USD")
        self.assertEqual(by["AMAZON US"].foreign_amount, "12.50")
        self.assertEqual(by["AMAZON US"].amount, 398)
        self.assertEqual(by["燦坤 3C 分期 02/12期"].installment, "02/12期")
        self.assertEqual(by["全聯福利中心退貨"].kind, "refund")
        self.assertEqual(by["感謝您繳款"].kind, "payment")
        self.assertEqual(by["國外交易手續費"].kind, "fee")
        self.assertEqual(by["NETFLIX.COM"].card_last4, "1234")
        phone = [t for t in self.txns if t.description.startswith("台灣大哥大")][0]
        self.assertEqual(phone.card_last4, "5678")
        self.assertNotIn("0912345678", phone.description)

    def test_reconcile(self):
        self.assertEqual(reconcile(self.txns, self.total), ("OK", 5027))
        self.assertEqual(reconcile(self.txns[:-1], self.total)[0], "MISMATCH")
        self.assertEqual(reconcile(self.txns, None)[0], "NO_TOTAL")
        self.assertEqual(reconcile([], 100)[0], "NO_TXN")

    def test_no_personal_data_in_output(self):
        blob = " ".join(str(t.row()) for t in self.txns)
        for secret in ("王小明", "A123456789", "0912", "4311"):
            self.assertNotIn(secret, blob)


class RecurringTest(unittest.TestCase):
    def test_detects_monthly_subscription(self):
        rows = []
        for m in range(1, 7):
            rows.append({"description": "NETFLIX.COM", "amount": 390.0, "date": date(2024, m, 3)})
            rows.append({"description": f"全聯 {m}", "amount": 100.0 * m, "date": date(2024, m, 9)})
        names = [r["merchant"] for r in find_recurring(rows)]
        self.assertEqual(names, ["NETFLIX.COM"])

    def test_analyze_excludes_payments(self):
        rows = [
            {"description": "A", "amount": 100.0, "date": date(2024, 1, 1), "kind": "purchase",
             "bank": "b", "card_last4": "1", "currency": "TWD", "installment": ""},
            {"description": "繳款", "amount": -100.0, "date": date(2024, 1, 2), "kind": "payment",
             "bank": "b", "card_last4": "1", "currency": "TWD", "installment": ""},
        ]
        self.assertEqual(analyze(rows, [])["每月消費"], [("2024-01", 100.0)])

    def test_usd_account_not_added_to_twd(self):
        from billtool.analyze import format_report
        rows = [
            {"description": "A", "amount": 100.0, "date": date(2024, 1, 1), "kind": "purchase",
             "bank": "b", "card_last4": "1", "currency": "TWD", "installment": "", "billed_currency": "TWD"},
            {"description": "TAOBAO", "amount": 86.27, "date": date(2024, 1, 2), "kind": "purchase",
             "bank": "b", "card_last4": "2", "currency": "TWD", "installment": "", "billed_currency": "USD"},
        ]
        res = analyze(rows, [])
        self.assertEqual(res["每月消費"], [("2024-01", 100.0)])
        self.assertIn("86.27 USD", format_report(res))


class RedactNamesTest(unittest.TestCase):
    def test_names_and_bank_masked_numbers(self):
        cases = ["王小明 先生", "親愛的小明卡友您好", "王○明", "銀行代表:009 1234-56-***789-01",
                 "115/12/08 12345xx6789x01 1,500", "聯絡電話為(091234****)、(02-234****)",
                 "聯邦銀行/12340X0X4X0X"]
        for text in cases:
            out = redact(text)
            self.assertIn("[REDACTED]", out, text)
            for leak in ("小明", "王", "1234", "6789", "091234", "02-234"):
                self.assertNotIn(leak, out, text)

    def test_page_learns_names(self):
        from billtool.redact import redact_page
        out = redact_page("王小明 君\n繳款人\n王小明\n王Ｏ明\n親愛的小明卡友\n電話為02-234XX8X8")
        for leak in ("小明", "王", "234"):
            self.assertNotIn(leak, out)

    def test_star_masked_name_and_phone_tail(self):
        from billtool.redact import redact_page
        out = redact_page("王＊明 先生啟\n王＊明\n手機後五碼為12345")
        for leak in ("王", "明", "12345"):
            self.assertNotIn(leak, out)

    def test_greeting_name_and_bill_number(self):
        from billtool.redact import redact_page
        out = redact_page("親愛的 王＊明 您好：\n王＊明\n代扣－台北水費11412-01-C012345678 TW 613\n親愛的客戶您好")
        for leak in ("王", "C012345678"):
            self.assertNotIn(leak, out)
        self.assertIn("親愛的客戶您好", out)

    def test_license_plates_keep_last_two(self):
        self.assertEqual(redact("ｅＴａｇ臨時停車－停管中心2833-H6 TWD 20".replace("ｅＴａｇ", "eTag")),
                         "eTag臨時停車－停管中心****-H6 TWD 20")
        self.assertEqual(redact("115年全期養管費 AWE-7252 05/06 1,030"), "115年全期養管費 ***-**52 05/06 1,030")
        self.assertEqual(redact("A- 四十張加油站 699 COVID-19"), "A- 四十張加油站 699 COVID-19")

    def test_keeps_cards_and_amounts(self):
        self.assertEqual(redact("My樂現金回饋卡****1111 287.00 親愛的客戶您好"),
                         "My樂現金回饋卡****1111 287.00 親愛的客戶您好")


class RedactRegressionTest(unittest.TestCase):
    """Leaks found in the security review (both reviewers), one assertion each."""

    LEAKS = {
        "new resident certificate": "統一證號 A800000014",
        "old resident certificate": "居留證 AC12345678",
        "AMEX card": "卡號 3712-345678-91234",
        "mobile with spaces": "0912 345 678",
        "mobile +886": "+886-912-345-678",
        "landline": "(02)2345-6789 02-23456789",
        "17+ digit number": "繳費條碼 12345678901234567",
        "hyphenated account": "帳號 012-345-678901 1234-5678-9012",
        "bare 16-digit account": "帳號 1234567890123456",
    }

    def test_all_masked(self):
        for name, text in self.LEAKS.items():
            out = redact(text)
            digits = [tok for tok in out.split() if sum(c.isdigit() for c in tok) >= 8]
            self.assertFalse(digits, f"{name}: {out}")

    def test_long_number_in_file_name(self):
        self.assertEqual(redact("2026-08-21_X_1099013b0000001000078.pdf"), "2026-08-21_X_1099013b[REDACTED].pdf")
        self.assertEqual(redact("1,234,567,890.50"), "1,234,567,890.50")

    def test_cards_keep_only_last4(self):
        self.assertEqual(redact("3712-345678-91234"), "****1234")
        self.assertEqual(redact("4311XXXXXXXX1234"), "****1234")

    def test_bare_16_digits_fully_masked(self):
        self.assertNotIn("3456", redact("1234567890123456"))

    def test_custom_words_case_and_spacing(self):
        self.assertEqual(redact("Cardholder: John Doe", ["JOHN DOE"]), "Cardholder: [REDACTED]")
        self.assertEqual(redact("持卡人 王 小 明", ["王小明"]), "持卡人 [REDACTED]")

    def test_transaction_data_survives(self):
        for text in ("113/01/05 113/01/07 全聯 1,234", "2024-01-05", "USD 12.50 398",
                     "分期 02/12期 2,500", "7-ELEVEN 100", "113-01-05 全聯 99"):
            self.assertEqual(redact(text), text)

    def test_page_dump_masks_labels_and_addresses(self):
        out = redact_page("持卡人：王大明\n104 台北市中山區南京東路三段 100 號 5 樓\n"
                          "信用額度 200,000\n01/05 01/06 全聯 100")
        self.assertNotIn("王大明", out)
        self.assertNotIn("南京東路", out)
        self.assertNotIn("200,000", out)
        self.assertIn("01/05 01/06 全聯 100", out)

    def test_page_dump_masks_birth_date(self):
        # 聯徵 reports list the date of birth next to the name
        for line in ("出生日期：075/03/12", "出生年月日 1986/03/12", "生日 1986-03-12"):
            self.assertNotIn("03", redact_page(line), line)


class ParseRegressionTest(unittest.TestCase):
    """Parser bugs found in the review, each reproduced first."""

    def one(self, line, header="帳單結帳日 113/01/20"):
        txns = parse_statement(f"{header}\n{line}", bank="b", source_file="f")[0]
        self.assertEqual(len(txns), 1, line)
        return txns[0]

    def test_total_same_line_only_not_phone(self):
        text = "本期新增款項將於次月帳單顯示\n客服電話 0800-123-456\n本期新增款項 5,027"
        self.assertEqual(find_total(text), 5027)
        self.assertIsNone(find_total("本期新增款項\n客服電話 0800-123-456"))

    def test_currency_whitelist(self):
        t = self.one("01/05 01/06 台北捷運 MRT 1 30")
        self.assertEqual((t.description, t.currency, t.amount), ("台北捷運 MRT 1", "TWD", 30))
        self.assertEqual(self.one("01/05 01/06 AMAZON JPY 1500 320").currency, "JPY")

    def test_positive_amount_never_flipped(self):
        t = self.one("01/06 01/06 飯店取消費 1,200")
        self.assertEqual((t.kind, t.amount), ("purchase", 1200))

    def test_fee_before_payment(self):
        self.assertEqual(self.one("01/07 01/07 繳款手續費 15").kind, "fee")
        self.assertEqual(self.one("01/12 01/12 感謝您繳款 -15,000").kind, "payment")

    def test_two_digit_years(self):
        self.assertEqual(to_date("24/01/05", None), date(2024, 1, 5))
        self.assertEqual(to_date("99/12/01", None), date(2010, 12, 1))     # ROC 99
        self.assertEqual(to_date("113/01/05", None), date(2024, 1, 5))

    def test_short_masked_card_line(self):
        self.assertEqual(self.one("01/08 01/08 全聯 100", header="帳單結帳日 113/01/20\n卡號 ****1234").card_last4,
                         "1234")
        self.assertEqual(self.one("01/08 01/08 全聯 100",
                                  header="帳單結帳日 113/01/20\n卡號 3712-XXXXXX-X5678").card_last4, "5678")

    def test_filename_month(self):
        self.assertIsNone(find_statement_date("", "invoice_1001234.pdf"))
        self.assertEqual(find_statement_date("", "2024-02.pdf"), date(2024, 2, 29))   # month end
        self.assertEqual(find_statement_date("", "國泰_11303.pdf"), date(2024, 3, 31))


class BankLayoutTest(unittest.TestCase):
    """Layouts seen in real statements, rebuilt with made-up numbers."""

    DBS = """您本期的消費明細如下 000001-2 / 2
消費日 入帳起息日 消費明細（含消費地） 外幣折算日 幣別金額/幣別 新台幣金額
2026/08/06 2026/08/07 銀行自動扣繳 -2,000
以下為星展ECO永續極簡卡(悠遊卡) 正卡（卡號末4碼 9999）新增消費小計 800
2026/07/20 2026/07/21 全聯商城ＡＰＰ / TWN TAIPEI CITY 500
2026/07/25 2026/07/26 ＵＢＥＲ ＥＡＴＳ / TWN TAIPEI 300
"""

    def test_dbs(self):
        from billtool.analyze import merchant_key
        txns, _, total, _ = parse_statement(self.DBS, bank="星展", source_file="x.pdf")
        self.assertEqual([(t.kind, t.amount, t.card_last4) for t in txns],
                         [("payment", -2000, ""), ("purchase", 500, "9999"), ("purchase", 300, "9999")])
        self.assertEqual(txns[1].description, "全聯商城APP / TWN TAIPEI CITY")   # full-width normalized
        self.assertEqual(merchant_key(txns[1].description), "全聯商城APP")      # location dropped
        self.assertEqual(reconcile(txns, total), ("OK", 800))

    SINOPAC = """消費日 入帳 卡號 帳單說明 臺幣金額 外幣 外幣 總費用 分期未到期
起息日 末四碼 折算日 金額 年百分率 金額
09/07 09/07 永豐自扣已入帳，謝謝！ -20,000
09/01 09/01 1111 大戶 PL 消費回饋入帳戶－任務 100 元 0
09/05 09/08 1111 GOOGLE *YouTubePremium SINGAPORE SG 200
09/05 09/08 1111 GOOGLE *YouTubePremium 國外交易服務費 3
09/19 09/23 2222 24-13 期：中華電信股份有限公司 12345678 500 6,000
08/20 08/25 2222 A- Ｌａｌａｐｏｒｔ 南港 1,000
09/01 09/04 2222 A- TAOBAO 125 LONDON WAGB 300
04/22 09/11 3333 6-5 期：１１５牌照稅 123456789012 1,500 1,500
09/01 09/01 4444 保倍卡保費現金回饋 -100
09/01 09/01 5555 三井卡特選通路加碼 -5
您的正卡，本期應繳金額合計 3,398
本期帳單應繳總金額扣除最低應繳金額後為2,800元
"""

    ESUN = """消費日 入帳日 消費明細 消費地 外幣折算日 幣別 金額 繳款幣別 金額 行動支付
上期應繳金額： TWD 1,000
10/12 感謝您辦理自動轉帳繳款！ TWD -1,000
本期回饋／費用明細：
10/21 10/21 ＪＣＢ悠遊卡加值回饋金 TWD -50
本期消費明細：
卡號：3566-XXXX-XXXX-1111（晶緻卡－正卡）
09/15 09/29 ｅＴａｇ臨時停車－高雄市停管中心2833-H6 TWD 20
09/26 10/02 悠遊卡自動加值金額─全聯福利中心 TWD 500
卡號：5589-XXXX-XXXX-2222（UBear卡－正卡）
09/29 10/01 ANTHROPIC* CLAUDE SUB US SAN FRANCISCO 10/01 退貨 USD -1.00 TWD -32
本期合計： TWD 438
本期應繳總金額： TWD 438
"""

    # Two-line description cells: pdfplumber puts the date/amount line between them.
    TAISHIN = """消費日 入帳起息日 消費明細 新臺幣金額 外幣折算日 消費地 幣別 外幣金額
台新銀行帳戶自動轉帳扣繳台新信用
115/10/12 115/10/12 -400
卡款
Richart卡(原@GoGo悠遊御璽) (卡號末四碼:1111)
樂購蝦皮－聯強國際股份有限公司
115/09/27 115/09/30 10,000 TW
TAIPEI
115/09/28 115/09/30 樂購蝦皮－蝦皮直營生活超市TAIPEI 400 TW
樂購蝦皮－聯強國際股份有限公司
115/09/30 115/10/01 -10,000 TW
TAIPEI
ANTHROPIC* CLAUDE SUBO0880
115/10/04 115/10/06 637 1005 US USD 20.00
ANTHRO
115/10/04 115/10/06 國外交易服務費－637.00 9
街口商務卡 (卡號末四碼:0002)
街口電支－台灣電力股份有限公司
115/09/24 115/09/29 1,000 TW
TAIPEI
本期新增款項 2,046
"""

    def test_sinopac(self):
        txns, _, total, _ = parse_statement(self.SINOPAC, bank="永豐",
                                            source_file="2026-09-24_永豐銀行信用卡帳單.pdf")
        by = {t.description: t for t in txns}
        self.assertEqual(by["永豐自扣已入帳,謝謝!"].kind, "payment")
        tel = by["24-13 期:中華電信股份有限公司 12345678"]
        self.assertEqual((tel.amount, tel.card_last4, tel.installment), (500, "2222", "24/13期"))
        self.assertEqual(by["6-5 期:115牌照稅 [REDACTED]"].amount, 1500)
        self.assertEqual(by["6-5 期:115牌照稅 [REDACTED]"].txn_date, "2026-04-22")
        self.assertEqual(by["A- TAOBAO 125 LONDON WAGB"].amount, 300)
        self.assertEqual(by["GOOGLE *YouTubePremium 國外交易服務費"].kind, "fee")
        self.assertFalse([t for t in txns if t.amount == 0], "zero-amount notices are skipped")
        self.assertEqual(reconcile(txns, total), ("OK", 3398))

    def test_esun(self):
        txns, _, total, _ = parse_statement(self.ESUN, bank="玉山", source_file="2026-10-23_ESUN.pdf")
        self.assertEqual(txns[0].kind, "payment")
        refund = [t for t in txns if t.description.startswith("ANTHROPIC")][0]
        self.assertEqual((refund.amount, refund.currency, refund.foreign_amount, refund.card_last4),
                         (-32, "USD", "-1.00", "2222"))
        self.assertNotIn("TWD", " ".join(t.description for t in txns))
        self.assertEqual(reconcile(txns, total), ("OK", 438))

    def test_taishin(self):
        txns, _, total, _ = parse_statement(self.TAISHIN, bank="台新", source_file="2026-10-29_TSB.pdf")
        self.assertEqual([t.description for t in txns], [
            "台新銀行帳戶自動轉帳扣繳台新信用卡款",
            "樂購蝦皮-聯強國際股份有限公司 TAIPEI",
            "樂購蝦皮-蝦皮直營生活超市TAIPEI",
            "樂購蝦皮-聯強國際股份有限公司 TAIPEI",
            "ANTHROPIC* CLAUDE SUBO0880 ANTHRO",
            "國外交易服務費-637.00",
            "街口電支-台灣電力股份有限公司 TAIPEI",
        ])
        self.assertEqual(txns[0].kind, "payment")
        fx = txns[4]
        self.assertEqual((fx.amount, fx.currency, fx.foreign_amount, fx.card_last4), (637, "USD", "20.00", "1111"))
        self.assertEqual((txns[1].txn_date, txns[1].post_date), ("2026-09-27", "2026-09-30"))
        self.assertEqual(txns[-1].card_last4, "0002")
        self.assertEqual(reconcile(txns, total), ("OK", 2046))

    # 聯邦: posting date first, card line "...正卡 1234", "總計" closes the list.
    UBOT = """入帳日 消費日 消費明細 結匯日 幣別 外幣金額 新臺幣金額
上期金額 9,000
上期付款金額已收到，謝謝！ -9,000
想分就分專案
11/07 07/02 １１５年全期養管費 2833-H6 05/06 1,000
聯邦Ｍ卡一卡通鈦商卡－正卡 1111
11/10 11/04 台灣產險－平安保險科 TW 2,000
11/15 11/15 刷卡現金回饋－聯邦Ｍ保險加碼１０ -7
聯邦綠卡虛擬御璽卡 －正卡 2222
11/15 11/15 刷卡現金回饋－聯邦綠卡生活代扣繳回饋 -40
總計 2,953
"""

    # 中信: the Chinese text is drawn as images, only numbers and Latin text come out.
    CTBC = """115/11/22 4,000 1,500 0 4,000 0 +1,500
115/11/09 -4,000
115/10/27 115/10/27 CHT Y08XX42 999 1111
115/10/27 115/10/27 CHT 2226XX18 77 1111
115/11/07 115/11/10 362 2222 TW
115/11/09 115/11/12 62 2222 TW
eToro
115/12/08 99990xx0000x00 1,500
"""

    # 彰化: labels on one row, numbers on the next; cash back is outside 本期新增金額.
    CHB = """結帳日 繳款截止日
您已辦理自動扣款，請勿重複繳款，
2026/11/30 2026/12/18 請於繳款截止日前一日將款項存入。
上期應繳總額 上期繳款金額(註) 退款及調整金額 本期新增金額
700 - 700 - 16 + 710
本期應繳總額 最低應繳金額 本期現金回饋 本月循環利率
= 694 694 16 4.26%
入帳日 消費日 消費摘要 地區 外幣折算日 簽帳金額(原幣) 新台幣金額
11/19 11/18 ACH自動扣款 TW -700.00
11/30 11/30 My樂卡基本現金回饋 TW -4.00
11/30 11/30 My樂卡國內加碼回饋 TW -12.00
Mastercard My樂現金回饋卡****1111
11/05 11/02 台灣大哥大 TW TWD 287.00 287.00
11/23 11/19 代繳遠傳帳單 TW TWD 423.00 423.00
"""

    def test_ubot(self):
        txns, d, total, _ = parse_statement(self.UBOT, bank="聯邦", source_file="2026-11-24_UBOT_Estatement_11511.pdf")
        self.assertEqual([(t.kind, t.amount, t.card_last4) for t in txns], [
            ("purchase", 1000, ""), ("purchase", 2000, "1111"),
            ("refund", -7, "1111"), ("refund", -40, "2222")])     # cash back, not a payment
        self.assertEqual((txns[0].txn_date, txns[0].post_date), ("2026-07-02", "2026-11-07"))
        self.assertEqual(reconcile(txns, total), ("OK", 2953))

    def test_ctbc(self):
        txns, d, total, _ = parse_statement(self.CTBC, bank="中國信託", source_file="CTBC_11511.pdf")
        self.assertEqual(d.isoformat(), "2026-11-22")
        self.assertEqual([(t.kind, t.amount, t.card_last4, t.description) for t in txns], [
            ("payment", -4000, "", ""),
            ("purchase", 999, "1111", "CHT Y08XX42"),
            ("purchase", 77, "1111", "CHT [REDACTED]"),
            ("purchase", 362, "2222", ""),
            ("purchase", 62, "2222", ""),            # "eToro" below is a notice, not this row
        ])                                           # payment slip line after the statement date skipped
        self.assertEqual(reconcile(txns, total), ("OK", 1500))

    def test_chb(self):
        txns, d, total, _ = parse_statement(self.CHB, bank="彰化銀行",
                                            source_file="2026-12-02_彰化銀行2026年11月份信用卡對帳單.pdf")
        self.assertEqual(d.isoformat(), "2026-11-30")
        self.assertEqual([(t.kind, t.amount) for t in txns], [
            ("payment", -700), ("refund", -4), ("refund", -12), ("purchase", 287), ("purchase", 423)])
        self.assertEqual(txns[3].description, "台灣大哥大 TW")
        self.assertEqual(reconcile(txns, total), ("OK", 694))

    CATHAY = """114/01/21 300,000
上期帳單總額 700
01/08 01/08 本行自動扣繳 -700
繳款小計 -700
12/21 12/23 全聯線上購－ＰＸＰａｙ 400 1111 TW TWD
01/19 01/20 全聯線上購－ＰＸＰａｙ 500 1111 TW TWD
正卡本期消費 900
本期應繳總額 900
"""

    MEGA = """幣別 上期待繳總額 已繳金額 本期調整金額 本期新增金額 本期待繳總額 最低應繳金額 繳款截止日
台幣 0.00 + 0.00 + 0.00 + 1,900.00 = 1,900.00 1,900.00 114/02/10
上期待繳總額（負數代表溢繳金額） 0.00
****1111 本期交易明細
114/01/04114/01/08 綠界科技(自動分期 6000)分 3期第 1期 TAIPEI TWD 2,000.00 2,000.00
小 計 2,000.00
114/01/21 e秒刷/e秒通網路2.5% TWD -100.00 -100.00
本期總應繳款 1,900.00
"""

    HNCB = """帳單結帳日 繳款截止日 信用額度
113/12/23 114/01/07 100,000
上期應繳總額 - 繳款金額 - 調整/退貨金額 + 本期新增款項 = 本期應繳總額 本期最低應繳金額
1,000 1,000 0 1,500 1,450 1,000
113/12/23 上期應繳總額： 1,000
113/12/10 113/12/10 您上期繳款已入帳－ＡＣＨ自扣 -1,000
113/12/23 113/12/23 ｉ網購生活卡網路消費現金回饋 -50
113/12/23 上期溢繳款項小計 -50
ｉ網購生活卡彩繪繽紛： ****1111
113/11/20 113/11/25 ｉ－連加＊博客來 1,500 TW
＊＊＊消費小計＊＊＊ 1,500
本期應繳總額： 1,450
"""

    FUBON = """前期應繳總額 - 繳(退)金額 - 本期調整金額 + 本期新增 = 本期應繳總額(註三) 最低應繳金額 結帳日循環信用本金(註二)
-200 50 0 500 250 250 0
前期應繳總額 -200
115/05/18 刷卡金入帳－ＪＣＢ悠遊卡回饋 115/05/18 -50
JCB晶緻正卡末４碼1111
115/04/20 悠遊卡自動加值－全家便利商店 115/04/23 TWD 500
本期應繳金額 250
為保護您的權益，提醒您帳單結帳日如遇連續假日，本行將提前至該連續假日首日結算。
【卡友信貸限時申辦】115年06月21日前申辦
"""

    def test_cathay(self):
        txns, _, total, _ = parse_statement(self.CATHAY, bank="國泰世華", source_file="x_11401.pdf")
        self.assertEqual([(t.kind, t.amount, t.card_last4) for t in txns],
                         [("payment", -700, ""), ("purchase", 400, "1111"), ("purchase", 500, "1111")])
        self.assertEqual(txns[1].txn_date, "2024-12-21")
        self.assertEqual(reconcile(txns, total), ("OK", 900))       # not the 300,000 credit limit

    def test_mega(self):
        txns, _, total, _ = parse_statement(self.MEGA, bank="兆豐", source_file="MEGA_ebill_11401.pdf")
        self.assertEqual([(t.txn_date, t.post_date, t.amount, t.installment) for t in txns][0],
                         ("2025-01-04", "2025-01-08", 2000, "3/1期"))
        self.assertEqual(reconcile(txns, total), ("OK", 1900))

    def test_hncb(self):
        txns, d, total, _ = parse_statement(self.HNCB, bank="華南", source_file="CREDITA.pdf")
        self.assertEqual(d.isoformat(), "2024-12-23")
        self.assertEqual([(t.kind, t.amount) for t in txns],
                         [("payment", -1000), ("refund", -50), ("purchase", 1500)])
        self.assertEqual(reconcile(txns, total), ("OK", 1450))

    def test_fubon(self):
        txns, d, total, _ = parse_statement(self.FUBON, bank="富邦",
                                            source_file="2026-05-25_2026年5月信用卡帳單.pdf")
        self.assertEqual(d.isoformat(), "2026-05-31")        # not the 06/21 in a notice
        self.assertEqual([(t.description, t.post_date, t.amount) for t in txns], [
            ("刷卡金入帳-JCB悠遊卡回饋", "2026-05-18", -50),
            ("悠遊卡自動加值-全家便利商店", "2026-04-23", 500)])
        self.assertEqual(reconcile(txns, total), ("OK", 450))
        # statements.csv also lists what the bank asks for, which includes the old balance
        self.assertEqual(find_balances(self.FUBON), (-200, 250))

    def test_balances(self):
        self.assertEqual(find_balances(self.HNCB), (1000, 1450))
        self.assertEqual(find_balances(self.SINOPAC_USD), (1000, 1510))   # TWD row, not USD
        self.assertEqual(find_balances(self.UBOT), (9000, 2953))
        self.assertEqual(find_balances("沒有金額"), (None, None))

    # 永豐: currency column in the summary table, a separate USD account, JPY after a date.
    SINOPAC_USD = """您的結帳日2026/01/25 您的繳款截止日2026/02/09
幣別 上期應繳總金額 - 已繳款金額（註一） + 本期新增款項 + 循環利息 + 違約金 = 本期應繳總金額 本期最低應繳金額
臺幣 1,000 990 1,500 0 0 1,510 1,000
美元 26.07 26.07 228.30 0.00 0.00 228.30 25.86
臺幣
01/08 01/08 永豐自扣已入帳，謝謝！ -990
02/25 03/03 6403 REKU OKINAWA CHATAN SPA 1,000 02/25 JPY5,000.000
02/25 03/03 6403 連加＊欣樂早午餐 500
您的正卡，本期應繳金額合計 1,510
美元
01/08 01/08 永豐自扣已入帳，謝謝！ -26.07
12/26 01/02 6500 TAOBAO 125 LONDON WAGB 86.27 12/25 GB TWD 2,707.00
12/26 01/02 6500 TAOBAO 1 國外交易服務費 1.29
您的正卡，本期應繳金額合計 228.30
"""

    def test_sinopac_usd_account(self):
        txns, d, total, _ = parse_statement(self.SINOPAC_USD, bank="永豐", source_file="x.pdf")
        jp = txns[1]
        self.assertEqual((jp.amount, jp.currency, jp.foreign_amount), (1000, "JPY", "5,000.000"))
        self.assertEqual(txns[2].description, "連加*欣樂早午餐")             # "*" is not a masked name
        usd = [t for t in txns if t.billed_currency == "USD"]
        self.assertEqual([(t.amount, t.currency) for t in usd],
                         [(-26.07, "USD"), (86.27, "TWD"), (1.29, "USD")])
        self.assertEqual(reconcile(txns, total), ("OK", 1500))     # USD lines not added to TWD

    def test_esun_mobile_pay_code(self):
        text = """上期應繳金額： TWD 1,000
08/07 感謝您辦理自動轉帳繳款 TWD -1,000
卡號：****1111（U Bear卡－正卡）
07/27 07/31 高鐵智慧型手機ＩＰｈｏｎｅ TWD 1,980 A
08/03 08/04 國外交易服務費 TWD 9
本期合計： TWD 1,989
"""
        txns, _, total, _ = parse_statement(text, bank="玉山", source_file="ESUN_Estatement_11507.pdf")
        self.assertEqual(reconcile(txns, total), ("OK", 1989))

    def test_ubot_overpaid_previous(self):
        text = """入帳日 消費日 消費明細 結匯日 幣別 外幣金額 新臺幣金額
上期金額 -45
聯邦綠卡虛擬御璽卡 －正卡 1111
01/23 01/23 代扣－台電電費 TW 2,000
02/15 02/15 刷卡現金回饋－聯邦綠卡生活代扣繳回饋 -29
總計 1,926
"""
        txns, _, total, _ = parse_statement(text, bank="聯邦", source_file="UBOT_Estatement_11502.pdf")
        self.assertEqual(reconcile(txns, total), ("OK", 1971))

    def test_account_line_is_not_a_card(self):
        text = """轉帳扣繳：台端於永豐商業銀行，帳號****9999將自動扣繳382元
2026/09/07 2026/09/08 銀行自動扣繳 -435
以下為星展ECO永續極簡卡(悠遊卡) 正卡（卡號末4碼 1111）新增消費小計 362
2026/08/19 2026/08/20 全聯商城ＡＰＰ / TWN TAIPEI CITY 362
"""
        txns, _, total, _ = parse_statement(text, bank="星展", source_file="2026-09-22_CBGCC.pdf")
        self.assertEqual([t.card_last4 for t in txns], ["", "1111"])

    def test_quiet_month_is_ok(self):
        txns, _, total, _ = parse_statement("本期應繳總額： 0\n", bank="華南", source_file="CREDITA.pdf")
        self.assertEqual(reconcile(txns, total), ("OK", 0))
        self.assertEqual(reconcile([], None), ("NO_TXN", 0))

    def test_fee_after_original_twd_amount(self):
        text = """上期金額 1,000
12/10 12/05 GOOGLE*YOUTUBEPREMIUM G.CO/HELPPAY US 12/04 TWD 399.00 399
12/10 12/05 國外交易手續費 399.00 TWD 6
總計 405
"""
        txns, _, total, _ = parse_statement(text, bank="聯邦", source_file="UBOT_Estatement_11312.pdf")
        self.assertEqual([t.amount for t in txns], [399, 6])
        self.assertEqual(reconcile(txns, total), ("OK", 405))

    def test_esun_installment_total_then_charge(self):
        text = """卡號：****1111（晶緻卡－正卡）
07/11 07/21 １１４年全期燃料費 2833-H6 分03期之第01期 TWD 6,180 TWD 2,060
07/11 07/21 (未到期金額4120元 應付總費用年百分率0%)
本期合計： TWD 2,060
"""
        txns, _, total, _ = parse_statement(text, bank="玉山", source_file="ESUN_Estatement_11406.pdf")
        self.assertEqual([(t.amount, t.installment) for t in txns], [(2060, "03/01期")])
        self.assertEqual(reconcile(txns, total), ("OK", 2060))

    def test_mega_payment_without_space_and_quiet_month(self):
        text = """上期待繳總額（負數代表溢繳金額） 1,000.00
114/04/08已繳款金額-本行帳戶扣款 -1,000.00
本期無應繳款 謝謝您（負數代表:溢繳金額） 0.00
"""
        txns, _, total, _ = parse_statement(text, bank="兆豐", source_file="MEGA_ebill_11404.pdf")
        self.assertEqual([(t.kind, t.amount) for t in txns], [("payment", -1000)])
        self.assertEqual(reconcile(txns, total), ("OK", 0))

    def test_row_names_its_card(self):
        text = "****1111 本期交易明細\n114/06/20 ****2222年費 TWD 2,400.00 2,400.00\n"
        txns = parse_statement(text, bank="兆豐", source_file="MEGA_ebill_11406.pdf")[0]
        self.assertEqual(txns[0].card_last4, "2222")

    def test_dbs_nothing_due(self):
        text = """2025/01/19 無需繳款 202,000 20,200/202,000 9.99%至2025/02
2025/01/06 2025/01/07 銀行自動扣繳 -382
"""
        txns, _, total, _ = parse_statement(text, bank="星展", source_file="2025-01-21_CBGCC.pdf")
        self.assertEqual(reconcile(txns, total), ("OK", 0))

    def test_long_numbers_are_not_amounts(self):
        txns = parse_statement("帳單結帳日 113/01/20\n01/05 01/05 停車費 1816330000000\n01/06 01/06 超商 120",
                               bank="b", source_file="f")[0]
        self.assertEqual([t.amount for t in txns], [120])

    def test_positive_auto_debit_is_a_purchase(self):
        t = parse_statement("帳單結帳日 113/01/20\n01/05 01/05 電信費自動扣繳 699",
                            bank="b", source_file="f")[0][0]
        self.assertEqual(t.kind, "purchase")


class BankDetectTest(unittest.TestCase):
    def test_from_filename(self):
        from billtool.banks import from_filename
        cases = {
            "2026-09-24_永豐銀行信用卡帳單.pdf": "永豐",
            "2026-10-23_ESUN_Estatement_11509.pdf": "玉山",
            "2026-10-29_TSB_Creditcard_Estatement_202610.pdf": "台新",
            "CTBC_202401.pdf": "中國信託",
            "2026-06-24_CREDITA0123456789.pdf": "華南",
            "2026-08-21_CBGCC-DAILYSTMT_1.pdf": "",
            "robot_2024.pdf": "",          # "bot" only as a whole token
            "Statement.pdf": "",
        }
        for name, bank in cases.items():
            self.assertEqual(from_filename(name), bank, name)

    def test_from_text_prefers_most_mentioned(self):
        from billtool.banks import from_text
        self.assertEqual(from_text("玉山銀行 帳單\n可至台新銀行ATM繳款\n玉山銀行客服"), "玉山")

    def test_subfolder_wins_then_filename_then_text(self):
        from billtool.banks import detect
        root = Path("/b")
        self.assertEqual(detect(Path("/b/我的卡/ESUN.pdf"), root), "我的卡")
        self.assertEqual(detect(Path("/b/ESUN.pdf"), root, "台新銀行"), "玉山")
        self.assertEqual(detect(Path("/b/x.pdf"), root, "台新銀行 帳單"), "台新")
        self.assertEqual(detect(Path("/b/x.pdf"), root), "unknown")


class OutputSafetyTest(unittest.TestCase):
    def test_csv_formula_injection_guard(self):
        from billtool.fileio import csv_safe, csv_unsafe
        for v in ("=HYPERLINK(\"x\")", "+SUM(A1)", "-ABC STORE", "@SUM(A1)", " =1"):
            self.assertTrue(csv_safe(v).startswith("'"), v)
            self.assertEqual(csv_unsafe(csv_safe(v)), v)
        self.assertEqual(csv_safe(-15000.0), -15000.0)        # numbers untouched
        self.assertEqual(csv_safe("-1.00"), "-1.00")           # numeric text too: no stray apostrophe
        self.assertEqual(csv_safe("-1,234"), "-1,234")
        self.assertEqual(csv_safe("全聯"), "全聯")

    def test_analyze_reads_excel_resaved_csv(self):
        """Excel re-saves dates as 2024/1/5, in cp950, and drops leading zeros."""
        from billtool.analyze import load_transactions
        from billtool.parse import Transaction
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "transactions.csv"
            row = {c: "" for c in Transaction.columns()}
            row.update(bank="國泰", card_last4="12", txn_date="2024/1/5", description="'=X",
                       amount="1,234", kind="purchase", currency="TWD")
            with path.open("w", encoding="cp950", newline="") as f:
                w = csv.DictWriter(f, fieldnames=Transaction.columns())
                w.writeheader()
                w.writerow(row)
            r = load_transactions(path)[0]
            self.assertEqual((r["date"], r["amount"], r["card_last4"], r["description"]),
                             (date(2024, 1, 5), 1234.0, "0012", "=X"))

    def test_merchant_rules_tolerant(self):
        from billtool.analyze import load_rules
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "rules.csv"
            path.write_text("keyword,category\n全聯, 超市\nBROKEN\n,空\n", encoding="utf-8")
            self.assertEqual(load_rules(path), [("全聯", "超市")])

    def test_sync_warning_markers(self):
        from billtool.runner import sync_warning
        for p in ("G:/My Drive/bills", "/x/我的雲端硬碟/bills", "/x/SynologyDrive/b", "/x/OneDrive - Corp/b"):
            self.assertTrue(sync_warning(Path(p)), p)
        self.assertEqual(sync_warning(Path("/home/user/bills")), "")


FONT_CANDIDATES = [
    "C:/Windows/Fonts/msjh.ttc", "C:/Windows/Fonts/mingliu.ttc", "C:/Windows/Fonts/kaiu.ttf",
    "C:/Windows/Fonts/msyh.ttc", "C:/Windows/Fonts/simsun.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
]


def make_pdf(path: Path, text: str, password: str):
    """Encrypted PDF with real Chinese text (needs reportlab + a CJK TTF font)."""
    from reportlab.lib.pdfencrypt import StandardEncryption
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.pdfgen import canvas
    font = next(f for f in FONT_CANDIDATES if Path(f).exists())
    pdfmetrics.registerFont(TTFont("CJK", font))
    enc = StandardEncryption(password, strength=128) if password else None
    c = canvas.Canvas(str(path), encrypt=enc)
    c.setFont("CJK", 10)
    y = 800
    for line in text.splitlines():
        c.drawString(40, y, line)
        y -= 14
    c.save()


def _can_make_pdf():
    try:
        import reportlab  # noqa: F401
    except ImportError:
        return False
    return any(Path(f).exists() for f in FONT_CANDIDATES)


@unittest.skipUnless(_can_make_pdf(), "needs reportlab and a CJK font")
class PdfEndToEndTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "bills" / "銀行A").mkdir(parents=True)
        (self.root / "bills" / "銀行B").mkdir(parents=True)
        make_pdf(self.root / "bills" / "銀行A" / "2024-01.pdf", FAKE_STATEMENT, "A123456789")
        make_pdf(self.root / "bills" / "銀行A" / "copy.pdf", FAKE_STATEMENT, "A123456789")
        make_pdf(self.root / "bills" / "銀行B" / "2024-01.pdf",
                 FAKE_STATEMENT.replace("範例銀行", "乙銀行"), "19800101")
        make_pdf(self.root / "bills" / "銀行B" / "locked.pdf", "x", "unknown-pw")

    def tearDown(self):
        self.tmp.cleanup()

    def test_multi_password_decrypt(self):
        book = PasswordBook(["wrong", "19800101", "A123456789"])
        texts, _ = read_pdf(self.root / "bills" / "銀行A" / "2024-01.pdf", book)
        self.assertIn("全聯福利中心", texts[0])
        with self.assertRaises(DecryptError):
            read_pdf(self.root / "bills" / "銀行B" / "locked.pdf", book)

    def test_extract_cli(self):
        import bills
        out = self.root / "output"
        with mock.patch("billtool.pdfio.getpass.getpass", side_effect=["19800101", "A123456789", ""]):
            bills.main(["--bills", str(self.root / "bills"), "--out", str(out),
                        "--words", str(self.root / "none.txt"), "extract"])
        with (out / "statements.csv").open(encoding="utf-8-sig") as f:
            status = {r["source_file"].replace("\\", "/"): r["status"] for r in csv.DictReader(f)}
        self.assertEqual(status, {"銀行A/2024-01.pdf": "OK", "銀行B/2024-01.pdf": "OK",
                                  "銀行B/locked.pdf": "DECRYPT_FAIL"})   # copy.pdf skipped as duplicate
        self.assertFalse(list(out.rglob("*.pdf")), "no decrypted PDF may be written")
        with (out / "transactions.csv").open(encoding="utf-8-sig") as f:
            rows = list(csv.DictReader(f))
        self.assertEqual(len(rows), 16)
        self.assertNotIn("A123456789", (out / "transactions.csv").read_text(encoding="utf-8-sig"))

    def test_flat_folder_detects_banks(self):
        from billtool.runner import run_extract
        flat = self.root / "flat"
        flat.mkdir()
        make_pdf(flat / "2024-01_ESUN_Estatement.pdf", FAKE_STATEMENT, "A123456789")
        make_pdf(flat / "statement.pdf", FAKE_STATEMENT.replace("範例銀行", "台新銀行"), "19800101")
        out = self.root / "out_flat"
        run_extract(flat, out, ["19800101", "A123456789"], self.root / "none.txt", log=lambda m: None)
        with (out / "statements.csv").open(encoding="utf-8-sig") as f:
            banks = {r["source_file"]: r["bank"] for r in csv.DictReader(f)}
        self.assertEqual(banks, {"2024-01_ESUN_Estatement.pdf": "玉山", "statement.pdf": "台新"})
        with (out / "transactions.csv").open(encoding="utf-8-sig") as f:
            self.assertEqual({r["card_last4"] for r in csv.DictReader(f)}, {"****1234", "****5678"})
        with (out / "transactions.csv").open(encoding="utf-8-sig") as f:
            self.assertEqual({r["bank"] for r in csv.DictReader(f)}, {"玉山", "台新"})

    def test_payment_slip_is_ok(self):
        from billtool.runner import run_extract
        d = self.root / "slips"
        d.mkdir()
        make_pdf(d / "2026-11-30_TSB_PaymentSlip_202611.pdf", "台新銀行 信用卡繳款單 應繳金額 1,000", "A123456789")
        make_pdf(d / "2026-11-30_TSB_Creditcard_Estatement_202611.pdf", "台新銀行 版面無法辨識", "A123456789")
        out = self.root / "out_slip"
        res = run_extract(d, out, ["A123456789"], self.root / "none.txt", log=lambda m: None)
        with (out / "statements.csv").open(encoding="utf-8-sig") as f:
            rows = {r["source_file"]: (r["status"], r["note"]) for r in csv.DictReader(f)}
        self.assertEqual(rows["2026-11-30_TSB_PaymentSlip_202611.pdf"][0], "OK")
        self.assertTrue(rows["2026-11-30_TSB_PaymentSlip_202611.pdf"][1])
        # A statement that yields nothing is still flagged, whatever its text says.
        self.assertEqual(rows["2026-11-30_TSB_Creditcard_Estatement_202611.pdf"], ("NO_TXN", ""))
        self.assertEqual([p[0] for p in res["problems"]], ["NO_TXN"])

    def test_bad_files_do_not_stop_batch_and_names_are_redacted(self):
        from billtool.runner import run_extract
        bills = self.root / "bills"
        (bills / "銀行A" / "broken.pdf").write_bytes(b"not a pdf")
        (bills / "銀行A" / "empty.pdf").write_bytes(b"")
        make_pdf(bills / "銀行A" / "A123456789_202402.pdf",
                 FAKE_STATEMENT.replace("範例銀行", "丙銀行"), "A123456789")
        out = self.root / "out2"
        logs = []
        res = run_extract(bills, out, ["A123456789", "19800101"], self.root / "none.txt",
                          log=logs.append, dump=True)
        with (out / "statements.csv").open(encoding="utf-8-sig") as f:
            status = {r["source_file"].replace("\\", "/"): r["status"] for r in csv.DictReader(f)}
        self.assertEqual(status["銀行A/broken.pdf"], "READ_ERROR")
        self.assertEqual(status["銀行A/empty.pdf"], "READ_ERROR")
        self.assertEqual(status["銀行A/[REDACTED]_202402.pdf"], "OK")
        self.assertEqual(res["txn_count"], 24)
        everything = "\n".join(logs) + "".join(
            f.read_text(encoding="utf-8-sig") for f in out.rglob("*") if f.is_file())
        names = " ".join(str(f) for f in out.rglob("*"))
        for secret in ("A123456789", "王小明", "0912", "4311"):
            self.assertNotIn(secret, everything)
            self.assertNotIn(secret, names)
        self.assertTrue(list((out / "dump").rglob("*.txt")))
        self.assertFalse(list(out.rglob("*.tmp")), "no temp files left behind")


@unittest.skipUnless(_can_make_pdf(), "needs reportlab and a CJK font")
class GuiTest(unittest.TestCase):
    """Drive the GUI worker on synthetic PDFs. Skips when no display / tkinter."""

    def setUp(self):
        try:
            import tkinter
        except ImportError:
            self.skipTest("tkinter not installed")
        import gui
        try:
            self.app = gui.App()
        except tkinter.TclError as e:
            self.skipTest(f"no display: {e}")
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        (root / "bills" / "銀行A").mkdir(parents=True)
        make_pdf(root / "bills" / "銀行A" / "2024-01.pdf", FAKE_STATEMENT, "A123456789")
        self.app.bills_var.set(str(root / "bills"))
        self.app.out_var.set(str(root / "output"))
        self.out = root / "output"

    def tearDown(self):
        self.app.destroy()
        self.tmp.cleanup()

    def test_passwords_masked_and_worker_runs(self):
        import gui
        for pw in ("wrong", "A123456789", "A123456789"):
            self.app.pw_entry.insert(0, pw)
            self.app._add_password()
        self.assertEqual(self.app.passwords, ["wrong", "A123456789"])          # deduped
        shown = " ".join(self.app.pw_list.get(0, "end"))
        self.assertNotIn("A123456789", shown)

        self.app._work(Path(self.app.bills_var.get()), self.out, self.app.passwords,
                       Path("none.txt"), gui.resource("merchant_rules.example.csv"), True)
        msgs = []
        while not self.app.msgs.empty():
            msgs.append(self.app.msgs.get())
        result, error = msgs[-1][1]
        self.assertIsNone(error)
        self.assertEqual(result["txn_count"], 8)
        self.assertTrue((self.out / "analysis" / "report.txt").exists())
        self.assertTrue((self.out / "dump" / "銀行A" / "2024-01.txt").exists())
        self.assertIn("固定扣繳候選", " ".join(m[1] for m in msgs if m[0] == "log"))


if __name__ == "__main__":
    unittest.main()
