"""market_code 解析单元测试。"""

import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))
BACKEND_DIR = PROJECT_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.services.market_code import parse_market_code  # noqa: E402


@pytest.mark.parametrize(
    ("raw", "market", "symbol", "storage_code"),
    [
        ("600519", "cn", "600519", "600519"),
        ("hk00700", "hk", "00700", "hk00700"),
        ("HK00700", "hk", "00700", "hk00700"),
        ("usAAPL", "us", "AAPL", "usAAPL"),
        ("usbrk.b", "us", "BRK.B", "usBRK.B"),
        ("AAPL", "us", "AAPL", "usAAPL"),
        ("BRK.B", "us", "BRK.B", "usBRK.B"),
        ("105.AAPL", "us", "105.AAPL", "us105.AAPL"),
        # 5 位裸码无法自动判定市场，保持 cn 原样，由前端加前缀
        ("00700", "cn", "00700", "00700"),
    ],
)
def test_parse_market_code(raw, market, symbol, storage_code):
    mc = parse_market_code(raw)
    assert mc.market == market
    assert mc.symbol == symbol
    assert mc.storage_code == storage_code


def test_parse_market_code_empty():
    with pytest.raises(ValueError):
        parse_market_code("")
