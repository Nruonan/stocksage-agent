"""一次性迁移：为标的实体表加 market 列并重建唯一约束。

项目无 alembic，建表靠 ``Base.metadata.create_all``（只建新表、不给已有表加列），
因此需要本脚本对存量库做一次手动迁移：

- watchlist_items / simulation_positions / simulation_orders / simulation_trades 加 market 列；
- 存量数据回填 market='cn'；
- 唯一约束从 (user_id, code) 升级为 (user_id, market, code)。

脚本幂等：使用 IF NOT EXISTS / IF EXISTS，可重复执行。
运行：python backend/scripts/migrate_market_column.py
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

_BACKEND_DIR = Path(__file__).parent.parent
sys.path.insert(0, str(_BACKEND_DIR))

from sqlalchemy import text  # noqa: E402

from app.models.database import engine  # noqa: E402

_TABLES = (
    "watchlist_items",
    "simulation_positions",
    "simulation_orders",
    "simulation_trades",
)

_STATEMENTS = [
    *[f"ALTER TABLE {t} ADD COLUMN IF NOT EXISTS market VARCHAR(8) NOT NULL DEFAULT 'cn'" for t in _TABLES],
    *[f"UPDATE {t} SET market = 'cn' WHERE market IS NULL OR market = ''" for t in _TABLES],
    "ALTER TABLE watchlist_items DROP CONSTRAINT IF EXISTS uq_watchlist_user_code",
    "ALTER TABLE watchlist_items ADD CONSTRAINT uq_watchlist_user_market_code UNIQUE (user_id, market, code)",
    "ALTER TABLE simulation_positions DROP CONSTRAINT IF EXISTS uq_simulation_position_user_code",
    "ALTER TABLE simulation_positions ADD CONSTRAINT uq_simulation_position_user_market_code UNIQUE (user_id, market, code)",
]


async def _run() -> None:
    async with engine.begin() as conn:
        for sql in _STATEMENTS:
            await conn.execute(text(sql))
            print(f"OK: {sql}")


if __name__ == "__main__":
    asyncio.run(_run())
