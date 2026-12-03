"""akshare DataFrame 级 fixture（CSV 快照）抓取与回放。

与妙想原始 JSON 回放（utils/mx_fixture.py，仅兜底通道）不同，本模块针对 akshare 主链路：
- 抓取：AK_CAPTURE_FIXTURES=1 时，akshare_service._call 每次成功返回的 DataFrame
  自动按 (source, args) 哈希落盘为 CSV（真实列名、真实行数据）。
- 回放：AK_REPLAY_FIXTURES=1 时，_call 命中 CSV 直接返回重建的 DataFrame，全程不联网。

抓取脚本见 backend/scripts/capture_ak_fixture.py。
"""

from __future__ import annotations

import csv
import hashlib
import json
import os
import tempfile
from pathlib import Path
from typing import Any, Optional

from app.config import settings


def _arg_signature(args: tuple, kwargs: dict) -> str:
    """把一次调用的参数规范化成稳定字符串（同一查询 → 同一文件）。"""
    parts = [str(a) for a in args]
    parts.extend(f"{k}={v}" for k, v in sorted(kwargs.items()))
    return json.dumps(parts, ensure_ascii=False)


def fixture_path(source: str, args: tuple, kwargs: dict) -> Path:
    sig = _arg_signature(args, kwargs)
    digest = hashlib.sha256(sig.encode("utf-8")).hexdigest()[:16]
    root: Path = settings.AK_FIXTURE_DIR
    return root / f"{source}_{digest}.csv"


def try_load_rows(source: str, args: tuple, kwargs: dict) -> Optional[list[dict]]:
    """回放模式且 CSV 存在时返回行数据（值均为字符串），否则 None。"""
    if not settings.AK_REPLAY_FIXTURES:
        return None
    path = fixture_path(source, args, kwargs)
    if not path.is_file():
        return None
    try:
        with path.open("r", encoding="utf-8-sig", newline="") as f:
            rows = [dict(row) for row in csv.DictReader(f)]
        return rows or None
    except Exception:
        return None


def save_rows(source: str, args: tuple, kwargs: dict, rows: list[dict]) -> Optional[Path]:
    """把一次成功调用的行数据写入 CSV（原子写，失败静默返回 None 不影响主链路）。"""
    if not rows:
        return None
    path = fixture_path(source, args, kwargs)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        columns: list[str] = []
        for row in rows:
            for key in row.keys():
                if key not in columns:
                    columns.append(key)
        fd, tmp_path = tempfile.mkstemp(dir=str(path.parent), suffix=".csv.tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8-sig", newline="") as f:
                writer = csv.DictWriter(f, fieldnames=columns, extrasaction="ignore")
                writer.writeheader()
                for row in rows:
                    writer.writerow({col: "" if row.get(col) is None else row.get(col) for col in columns})
            os.replace(tmp_path, path)
        except BaseException:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
            raise
        return path
    except Exception:
        return None


def fixture_frame(rows: list[dict]):
    """由 CSV 行重建 DataFrame（列名与抓取时一致；值由下游 _clean/pd.to_numeric 归一）。"""
    import pandas as pd

    return pd.DataFrame(rows)
