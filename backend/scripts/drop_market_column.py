"""一次性迁移：删除标的实体表的 market 列，唯一约束回落为 (user_id, code)。

背景：港股 / 美股能力已整体下线，`market` 列固定写 `cn`、不再承载任何语义，
仅因唯一约束 `(user_id, market, code)` 而保留。本脚本把该列彻底删除。

项目无 alembic，建表靠 ``Base.metadata.create_all``（只建新表、不改已有表），
因此存量库需要本脚本手动迁移一次：

1. 检测 `(user_id, code)` 是否已存在重复（原约束含 market，理论上可能有同码跨市场两行）；
2. 有重复则中止并列出明细，不自动删数据；
3. 删除旧唯一约束与 market 列；
4. 重建 `(user_id, code)` 唯一约束。

脚本幂等：使用 IF EXISTS / IF NOT EXISTS，可重复执行。
运行：python backend/scripts/drop_market_column.py
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

_BACKEND_DIR = Path(__file__).parent.parent
sys.path.insert(0, str(_BACKEND_DIR))

from sqlalchemy import text  # noqa: E402

from app.models.database import engine  # noqa: E402

# 带唯一约束的两张表：(表名, 旧约束名, 新约束名)
_UNIQUE_TABLES = (
    ("watchlist_items", "uq_watchlist_user_market_code", "uq_watchlist_user_code"),
    ("simulation_positions", "uq_simulation_position_user_market_code", "uq_simulation_position_user_code"),
)

# 仅需删列、无唯一约束的表
_PLAIN_TABLES = ("simulation_orders", "simulation_trades")


async def _assert_no_duplicates(conn) -> None:
    """删列后 `(user_id, code)` 必须唯一，否则新约束会创建失败。"""
    conflicts: list[str] = []
    for table, _old, _new in _UNIQUE_TABLES:
        rows = (
            await conn.execute(
                text(
                    f"SELECT user_id, code, COUNT(*) AS n FROM {table} "
                    "GROUP BY user_id, code HAVING COUNT(*) > 1"
                )
            )
        ).all()
        for user_id, code, n in rows:
            conflicts.append(f"{table}: user_id={user_id} code={code} 共 {n} 行")
    if conflicts:
        raise SystemExit(
            "检测到 (user_id, code) 重复，删列会破坏唯一性，已中止。请先人工合并以下数据：\n  "
            + "\n  ".join(conflicts)
        )


async def _run() -> None:
    async with engine.begin() as conn:
        await _assert_no_duplicates(conn)
        print("OK: (user_id, code) 无重复")

        for table, old_name, new_name in _UNIQUE_TABLES:
            for name in (old_name, new_name):
                sql = f"ALTER TABLE {table} DROP CONSTRAINT IF EXISTS {name}"
                await conn.execute(text(sql))
                print(f"OK: {sql}")

        for table in [t for t, _, _ in _UNIQUE_TABLES] + list(_PLAIN_TABLES):
            sql = f"ALTER TABLE {table} DROP COLUMN IF EXISTS market"
            await conn.execute(text(sql))
            print(f"OK: {sql}")

        for table, _old, new_name in _UNIQUE_TABLES:
            sql = f"ALTER TABLE {table} ADD CONSTRAINT {new_name} UNIQUE (user_id, code)"
            await conn.execute(text(sql))
            print(f"OK: {sql}")


if __name__ == "__main__":
    asyncio.run(_run())
