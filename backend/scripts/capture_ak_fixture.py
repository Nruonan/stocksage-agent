#!/usr/bin/env python3
"""
抓取 akshare 数据集为 CSV fixture（DataFrame 级快照，替代妙想原始 JSON 回放）。

在项目根目录执行：

  set AK_CAPTURE_FIXTURES=1
  py backend/scripts/capture_ak_fixture.py spot_all
  py backend/scripts/capture_ak_fixture.py financial 600519
  py backend/scripts/capture_ak_fixture.py all 600519

抓取完成后设置 AK_REPLAY_FIXTURES=1 即可离线回放（不再访问东财/新浪接口）。
文件按 (source, args) 哈希命名，落在 backend/fixtures/akshare_csv/。
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

_BACKEND = Path(__file__).resolve().parent.parent
_ROOT = _BACKEND.parent
sys.path.insert(0, str(_BACKEND))
sys.path.insert(0, str(_ROOT))

from app.config import settings  # noqa: E402
from app.services import akshare_service  # noqa: E402
from app.utils import akshare_fixture  # noqa: E402


def _capture(name: str, fn, *args) -> None:
    """执行一次数据入口；AK_CAPTURE_FIXTURES=1 时 _call 自动落盘 CSV。"""
    try:
        result = fn(*args)
    except akshare_service.AkshareError as exc:
        print(f"[失败] {name}: {exc}")
        return
    if isinstance(result, tuple):
        rows = result[0] if result else []
    elif isinstance(result, list):
        rows = result
    elif isinstance(result, dict):
        rows = result.get("rows") or []
    else:
        rows = []
    print(f"[完成] {name}: {len(rows) if hasattr(rows, '__len__') else '?'} 行")


def main() -> None:
    parser = argparse.ArgumentParser(description="抓取 akshare CSV fixture")
    parser.add_argument("dataset", choices=("spot_all", "index", "sector", "financial", "profile", "holders", "hist", "news", "all"))
    parser.add_argument("code", nargs="?", default="600519", help="个股数据集用的股票代码")
    args = parser.parse_args()

    settings.AK_CAPTURE_FIXTURES = True
    print(f"抓取模式已开启，落盘目录: {settings.AK_FIXTURE_DIR}")

    if args.dataset in ("spot_all", "all"):
        _capture("spot_all", akshare_service.stock_spot_all)
    if args.dataset in ("index", "all"):
        _capture("index", akshare_service.index_spot_map)
    if args.dataset in ("sector", "all"):
        _capture("sector", akshare_service.sector_row, "银行")
    if args.dataset in ("financial", "all"):
        _capture("financial", akshare_service.stock_financial_latest, args.code)
    if args.dataset in ("profile", "all"):
        _capture("profile", akshare_service.stock_profile, args.code)
    if args.dataset in ("holders", "all"):
        _capture("holders", akshare_service.stock_holders, args.code)
    if args.dataset in ("hist", "all"):
        from datetime import date, timedelta

        end = date.today()
        start = end - timedelta(days=120)
        _capture("hist", akshare_service.stock_hist, args.code, start.strftime("%Y%m%d"), end.strftime("%Y%m%d"), "qfq")
    if args.dataset in ("news", "all"):
        _capture("news", akshare_service.stock_news, args.code)

    print(f"回放：环境变量 AK_REPLAY_FIXTURES=1（可选 AK_FIXTURE_DIR 指向目录），重启后端")


if __name__ == "__main__":
    main()
