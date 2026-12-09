"""聯徵 credit report: card sections, watermark removal, checks. All data is made up."""
import csv
import tempfile
import unittest
from pathlib import Path

from billtool import jcic
from billtool.pdfio import PasswordBook, read_pdf
from tests.test_bills import FONT_CANDIDATES, _can_make_pdf

PAGE1 = """當事人綜合信用報告
報表編號:PLR0-0000000
身分證號： A100000000
截至印表時間（ 115/12/01 10:00:00 ）止，
二、信用卡資訊
表 K1 信用卡持卡紀錄
發卡機構 卡名 發卡日期 停卡日期 使用狀態
玉山銀行 JCB 晶緻卡 正卡 109/03/01 使用中
國泰世華銀行 VISA 簽帳卡 附卡 105/01/10 112/06/30 停用
說明：信用卡資料揭露期限，自停卡日期起揭露5年。
表 K2 信用卡戶帳款資訊
信用卡帳款總餘額 3,500元
本期 未到期 上期 是否 債權
結帳日 發卡機構 卡名 額度 債權結案
應付帳款 待付款 繳款狀況 預借現金 狀態
全額繳
115/11/20 玉山銀行 JCB 50,000元 3,000元 500元 清-無遲 無
延
全額繳
115/10/20 玉山銀行 JCB 50,000元 1,200元 0元 清-無遲 無
延
第 1 頁 ( 共 2 頁 )"""
PAGE2 = """當事人綜合信用報告
本期 未到期 上期 是否 債權
結帳日 發卡機構 卡名 額度 債權結案
應付帳款 待付款 繳款狀況 預借現金 狀態
全額繳
115/09/20 玉山銀行 JCB 50,000元 800元 0元 清-無遲 無
延
說明:
1. 信用卡戶帳款資料揭露期限，繳款資料自繳款截止日起揭露1年。
四、查詢紀錄
被查詢紀錄
第 2 頁 ( 共 2 頁 )"""


class JcicParseTest(unittest.TestCase):
    def test_cards_and_months(self):
        rep = jcic.parse([PAGE1, PAGE2])
        self.assertEqual(rep.report_date, "2026-12-01")
        self.assertEqual([(c["bank"], c["card_name"], c["card_type"], c["issue_date"], c["stop_date"],
                           c["status"]) for c in rep.cards], [
            ("玉山", "JCB 晶緻卡", "正卡", "2020-03-01", "", "使用中"),
            ("國泰世華", "VISA 簽帳卡", "附卡", "2016-01-10", "2023-06-30", "停用")])
        self.assertEqual([(m["statement_date"], m["credit_limit"], m["amount_due"], m["not_yet_due"],
                           m["last_payment"], m["cash_advance"]) for m in rep.months], [
            ("2026-11-20", 50000, 3000, 500, "全額繳清-無遲延", "無"),
            ("2026-10-20", 50000, 1200, 0, "全額繳清-無遲延", "無"),
            ("2026-09-20", 50000, 800, 0, "全額繳清-無遲延", "無")])   # across the page break
        self.assertEqual(rep.stated_total, 3500)
        self.assertEqual(rep.problems, [])

    def test_watermark_damage_is_reported(self):
        # What the report looks like when watermark digits get into the rows.
        noisy = (PAGE1.replace("3,000元", "3,0007元").replace("信用卡帳款總餘額 3,500元", "信用卡帳款總餘額 2 3,500元")
                 .replace("清-無遲 無\n延\n全額繳\n115/10/20", "清-無遲 無\n延\n全額繳\n115/10/20"))
        noisy = noisy.replace("115/10/20 玉山銀行 JCB 50,000元 1,200元 0元 清-無遲 無",
                              "115/10/20 玉山銀行 JCB 50,000元 1,200元 0元 清-無遲0無")
        rep = jcic.parse([noisy, PAGE2])
        text = "；".join(rep.problems)
        self.assertIn("amount_due 3,0007", text)
        self.assertIn("無法解析的帳款列：115/10/20", text)
        self.assertIn("找不到信用卡帳款總餘額", text)

    def test_total_mismatch_is_reported(self):
        rep = jcic.parse([PAGE1.replace("總餘額 3,500元", "總餘額 3,520元"), PAGE2])
        self.assertIn("帳款總餘額：報告寫 3520，明細算出 3500", rep.problems)

    def test_check_against_statements(self):
        rep = jcic.parse([PAGE1, PAGE2])
        jcic.check_against_statements(rep, [
            {"bank": "玉山", "statement_date": "2026-11-23", "amount_due": 3000.0},
            {"bank": "玉山", "statement_date": "2026-10-23", "amount_due": 1250.0},
            {"bank": "玉山", "statement_date": "2026-09-23", "amount_due": ""}])
        self.assertEqual([m["check"] for m in rep.months], ["一致", "不一致", "沒有帳單"])

    def test_not_a_report(self):
        self.assertFalse(jcic.is_report(["本期應繳總額 1,000"]))


def make_report_pdf(path: Path, pages, watermark=True):
    """A 聯徵-like PDF, optionally with a rotated and a stacked grey "R…" watermark."""
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.pdfgen import canvas
    font = next(f for f in FONT_CANDIDATES if Path(f).exists())
    pdfmetrics.registerFont(TTFont("CJK", font))
    c = canvas.Canvas(str(path))
    for text in pages:
        c.setFont("CJK", 10)
        c.setFillColorRGB(0, 0, 0)
        y = 800
        for line in text.splitlines():
            c.drawString(40, y, line)
            y -= 14
        if watermark:
            c.saveState()
            c.setFillColorRGB(0.85, 0.85, 0.85)
            c.setFont("CJK", 30)
            c.translate(300, 300)
            c.rotate(55)
            c.drawString(0, 0, "R115120100000R9")
            c.restoreState()
            c.setFillColorRGB(0.8, 0.8, 0.8)
            c.setFont("CJK", 9)
            for i, ch in enumerate("R115120100000R9" * 4):    # upright, one under another
                c.drawString(215, 812 - i * 14, ch)
        c.showPage()
    c.save()


@unittest.skipUnless(_can_make_pdf(), "needs reportlab and a CJK font")
class JcicPdfTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_watermark_removed(self):
        pdf = self.root / "r.pdf"
        make_report_pdf(pdf, [PAGE1, PAGE2])
        texts, _ = read_pdf(pdf, PasswordBook([]))
        rep = jcic.parse(texts)
        self.assertEqual(rep.problems, [])
        self.assertEqual([m["amount_due"] for m in rep.months], [3000, 1200, 800])
        self.assertIn("移除", texts.notes[0])

    def test_watermark_would_break_rows(self):
        # Without removal the stacked watermark lands inside the rows: the check must notice.
        import pdfplumber
        pdf = self.root / "r.pdf"
        make_report_pdf(pdf, [PAGE1, PAGE2])
        with pdfplumber.open(pdf) as doc:
            raw = [p.extract_text() for p in doc.pages]
        self.assertTrue(jcic.parse(raw).problems)

    def test_extract_writes_card_files(self):
        from billtool.runner import run_extract
        bills, out = self.root / "bills", self.root / "out"
        bills.mkdir()
        make_report_pdf(bills / "JCIC_王小明.pdf", [PAGE1, PAGE2])
        run_extract(bills, out, [], self.root / "none.txt", log=lambda s: None, dump=True)
        with (out / "statements.csv").open(encoding="utf-8-sig") as f:
            row = next(csv.DictReader(f))
        self.assertEqual((row["source_file"], row["bank"], row["status"]),
                         ("聯徵報告_2026-12-01.pdf", "聯徵", "OK"))
        with (out / "jcic_card_months.csv").open(encoding="utf-8-sig") as f:
            months = list(csv.DictReader(f))
        self.assertEqual([m["check"] for m in months], ["沒有帳單"] * 3)
        with (out / "jcic_cards.csv").open(encoding="utf-8-sig") as f:
            self.assertEqual(len(list(csv.DictReader(f))), 2)
        dump = out / "dump" / "聯徵報告_2026-12-01.txt"
        self.assertTrue(dump.exists())
        body = dump.read_text(encoding="utf-8")
        for secret in ("王小明", "A100000000", "PLR0-0000000"):
            self.assertNotIn(secret, body)
            for f in out.rglob("*"):
                self.assertNotIn(secret, f.name)
        self.assertIn("浮水印移除", body)
