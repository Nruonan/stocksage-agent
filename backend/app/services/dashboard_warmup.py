"""
仪表盘数据预热

启动时通过 MemoryService 三线程并行获取指数、自选、热点资讯，
将结果写入 MXTimedCache，首屏请求即可命中缓存。
"""
from __future__ import annotations

import logging
import threading

logger = logging.getLogger(__name__)

DASHBOARD_INDEX_NAMES: tuple[str, ...] = (
    "上证指数",
    "深证成指",
    "创业板指",
    "沪深300",
)


def warm_dashboard_cache() -> None:
    """启动时预热仪表盘缓存（全市场快照 + 指数 + 热点资讯）"""
    try:
        from app.services import akshare_service

        # 全市场快照冷启动偏慢（腾讯源约 16s），提前拉一次，避免首屏个股行情等它
        akshare_service.stock_spot_all()
    except Exception as exc:
        logger.warning("全市场快照预热失败（可忽略）: %s", exc)

    # 代码/名称表冷启动要 ~11s（akshare stock_info_a_code_name 翻 18 页），
    # 单独起线程预热，别拖慢上面的快照与仪表盘预热
    def _warm_code_list() -> None:
        try:
            from app.services import akshare_service

            akshare_service.stock_code_list()
            logger.info("股票代码表预热完成")
        except Exception as exc:
            logger.warning("股票代码表预热失败（可忽略）: %s", exc)

    threading.Thread(target=_warm_code_list, daemon=True).start()

    # 港股 / 美股名称索引：只能靠东财全市场快照（数十秒且易限流），放后台串行预热
    def _warm_market_names() -> None:
        try:
            from app.services import market_name_index

            market_name_index.warm_in_background()
        except Exception as exc:
            logger.warning("港股/美股名称索引预热失败（可忽略）: %s", exc)

    threading.Thread(target=_warm_market_names, daemon=True).start()

    try:
        from app.services.memory_service import get_memory_service

        mem = get_memory_service()

        if mem.should_refresh():
            logger.info("仪表盘预热: 触发三线程并行获取...")
            mem.parallel_fetch()
            logger.info("仪表盘预热: 完成 (indices=%d, watchlist=%d)",
                         len(mem.get_indices()), mem.get_stats().get("watchlist_count", 0))
        else:
            logger.info("仪表盘预热: 今日已缓存，跳过刷新")
    except Exception as exc:
        logger.warning("仪表盘预热失败（可忽略）: %s", exc)
