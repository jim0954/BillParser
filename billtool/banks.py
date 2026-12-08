"""Work out which bank a statement is from, so PDFs can sit in one flat folder.

Order: sub-folder name (if the user made one) > file name > statement text.
"""
import re
from pathlib import Path

# (bank name, Chinese names found in statement text, codes found in file names)
BANKS = [
    ("國泰世華", ("國泰世華", "cathaybk", "CUBE App"), ("cathay", "cub")),
    ("中國信託", ("中國信託", "中信銀"), ("ctbc", "chinatrust")),
    ("台新", ("台新銀行", "台新國際"), ("taishin", "tsb")),
    ("玉山", ("玉山銀行", "玉山商業"), ("esun", "e.sun")),
    ("永豐", ("永豐銀行", "永豐商業"), ("sinopac",)),
    ("富邦", ("台北富邦", "富邦銀行", "富邦信用卡", "富邦J卡", "fubon.com"), ("fubon",)),
    ("聯邦", ("聯邦銀行", "聯邦商業"), ("ubot",)),
    ("第一銀行", ("第一銀行", "第一商業銀行"), ("firstbank",)),
    ("華南", ("華南銀行", "華南商業", "華南信用卡", "華銀", "hncb"), ("hncb",)),
    ("兆豐", ("兆豐銀行", "兆豐國際", "兆豐卡"), ("megabank", "mega")),
    ("合作金庫", ("合作金庫",), ("tcb", "tcbbank")),
    ("彰化銀行", ("彰化銀行", "彰化商業"), ("chb",)),
    ("土地銀行", ("土地銀行",), ("landbank",)),
    ("臺灣銀行", ("臺灣銀行", "台灣銀行"), ("bot",)),
    ("遠東商銀", ("遠東商銀", "遠東國際"), ("feib", "fareast")),
    ("新光", ("新光銀行", "台灣新光"), ("skbank",)),
    ("元大", ("元大銀行", "元大商業"), ("yuanta",)),
    ("凱基", ("凱基銀行", "凱基商業"), ("kgi",)),
    ("星展", ("星展銀行", "星展(台灣)"), ("dbs",)),
    ("滙豐", ("滙豐銀行", "匯豐銀行"), ("hsbc",)),
    ("渣打", ("渣打銀行", "渣打國際"), ("scb", "standardchartered")),
    ("樂天", ("樂天銀行", "樂天國際"), ("rakuten",)),
    ("永旺", ("永旺信用卡",), ("aeon",)),
    ("上海商銀", ("上海商業儲蓄",), ("scsb",)),
    ("安泰", ("安泰銀行",), ("entie",)),
    ("王道", ("王道銀行",), ("o-bank", "obank")),
]


def from_filename(name: str) -> str:
    """Match bank codes against whole tokens of the file name, plus Chinese names anywhere."""
    low = name.lower()
    if re.search(r"(?<![a-z])credita", low):
        return "華南"        # 華南's e-statements are named CREDITA<number>.pdf
    tokens = set(re.split(r"[^a-z0-9.]+", low)) | set(re.split(r"[^a-z0-9]+", low))
    for bank, zh_names, codes in BANKS:
        if any(z in name for z in zh_names) or bank in name:
            return bank
        if any(c in tokens for c in codes):
            return bank
    return ""


def from_text(text: str) -> str:
    """The bank named most often in the statement (its own name repeats in headers/footers)."""
    best, best_count = "", 0
    for bank, zh_names, _ in BANKS:
        count = sum(text.count(z) for z in zh_names)
        if count > best_count:
            best, best_count = bank, count
    return best


def detect(pdf: Path, root: Path, text: str = "") -> str:
    rel = pdf.relative_to(root)
    if len(rel.parts) > 1:
        return rel.parts[0]          # the user's own folder name wins
    return from_filename(pdf.name) or (from_text(text) if text else "") or "unknown"
