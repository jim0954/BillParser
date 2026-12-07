"""Generate synthetic encrypted statements for the exe smoke test.

  python -m tests.fixture <bills_dir>     (password: A123456789)
"""
import sys
from pathlib import Path

from tests.test_bills import FAKE_STATEMENT, make_pdf

PASSWORD = "A123456789"


def build(root: Path):
    for bank in ("銀行A", "銀行B"):
        (root / bank).mkdir(parents=True, exist_ok=True)
        make_pdf(root / bank / "2024-01.pdf", FAKE_STATEMENT.replace("範例銀行", bank), PASSWORD)


if __name__ == "__main__":
    build(Path(sys.argv[1]))
