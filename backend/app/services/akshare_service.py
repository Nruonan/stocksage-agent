"""akShare 数据服务 — 统一限流、重试、缓存与字段规范化。

akshare 直连东方财富 push2 / datacenter 接口，同一 IP 有严格频率限制：
连续快速调用会直接返回 Push2RateLimitError 并锁定数分钟。因此本模块：

- 所有远端调用串行经过进程级限速器（按接口分组设定最小间隔）；
- 限流类错误不重试，立即向上抛出（快速暴露，避免把 IP 锁得更久）；
- 网络类错误重试有限次数；
- 结果按数据集分级缓存，并在此处把 DataFrame 转成 plain dict，
  使上层（market_service / quality_service）不接触 pandas 对象。

上层只看到 ``list[dict]`` / ``dict``，字段名统一为前端已认识的中文列名。
"""

from __future__ import annotations

import json
import logging
import math
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeoutError
from datetime import date, datetime
from pathlib import Path
from typing import Any, Callable, Optional

from app.config import settings
from app.services.mx_timed_cache import get_mx_timed_cache
from app.services.redis_cache import get_redis_cache
from app.utils import akshare_fixture

logger = logging.getLogger(__name__)

# 数据集缓存 TTL（秒）：行情类要短，财报/股东类可长
TTL_SPOT = 240.0
TTL_INDEX = 300.0
TTL_SECTOR = 300.0
TTL_FINANCIAL = 6 * 3600.0
TTL_PROFILE = 24 * 3600.0
TTL_HOLDERS = 24 * 3600.0
TTL_CODE_LIST = 24 * 3600.0
TTL_HIST = 3600.0
# 个股日K：盘中当日 K 线仍在变化，取 5 分钟；指数日线沿用 TTL_HIST
TTL_HIST_STOCK = 300.0

# 日K缓存按全量区间落一份，调用方的区间差异由上层切片消化
_FULL_HIST_START = "19900101"
TTL_NEWS = 600.0
TTL_NOTICE = 3600.0
TTL_RESEARCH = 3600.0
TTL_CONS = 24 * 3600.0
TTL_FUND = 6 * 3600.0

# 接口分组与最小调用间隔（秒）。push2 系列限制最严。
_GROUP_INTERVAL: dict[str, float] = {
    "push2": 2.0,
    # 历史行情/资金流走 push2his，与实时快照 push2 是不同域名与限流池，单独排队
    "push2his": 2.0,
    "datacenter": 0.6,
    "default": 0.6,
}

_RETRYABLE_MARKERS = (
    "timed out",
    "timeout",
    "connection",
    "remote end closed",
    "temporarily",
    "502",
    "503",
    "504",
)

# akshare 远端调用专用线程池与超时：让限速 sleep 与网络等待都发生在有界池内，
# 不再占用 FastAPI 默认 to_thread 线程池；排队过长直接拒绝，避免线程被 sleep 占满。
_AKSHARE_MAX_WORKERS = max(2, int(os.getenv("AKSHARE_MAX_WORKERS", "4")))
_AKSHARE_CALL_TIMEOUT = max(5.0, float(os.getenv("AKSHARE_CALL_TIMEOUT", "45")))
_THROTTLE_MAX_WAIT = max(1.0, float(os.getenv("AKSHARE_THROTTLE_MAX_WAIT", "30")))
_ak_executor = ThreadPoolExecutor(max_workers=_AKSHARE_MAX_WORKERS, thread_name_prefix="akshare")

# 慢速全量快照（逐页爬取数百页，单次远超调用方超时）隔离到独立小池：
# 主池超时后 future 无法取消，爬虫会继续霸占线程；连续几次请求就能把主池线程占满。
# 这里单独放少量 worker，并用准入 + 冷却熔断保证同一慢源同时只跑一份。
# 当前 A 股链路没有慢源（原港美全市场快照已下线），机制保留给后续新增的逐页爬取接口。
_SLOW_SOURCES: frozenset[str] = frozenset()
_SLOW_MAX_WORKERS = max(1, int(os.getenv("AKSHARE_SLOW_MAX_WORKERS", "2")))
_SLOW_BREAKER_SECONDS = max(60.0, float(os.getenv("AKSHARE_SLOW_BREAKER_SECONDS", "900")))
_slow_executor = ThreadPoolExecutor(max_workers=_SLOW_MAX_WORKERS, thread_name_prefix="akshare-slow")
_slow_lock = threading.Lock()
_slow_running: dict[str, float] = {}
_slow_blocked_until: dict[str, float] = {}


class AkshareError(RuntimeError):
    """akshare 调用失败。

    kind 取值：
      - rate_limited：东财限流（不可重试，需等待）
      - not_found：接口正常但无该标的/无数据
      - network：网络类错误（已重试仍失败）
      - parse：返回结构不符合预期
    """

    def __init__(self, message: str, *, kind: str = "network", source: str = "") -> None:
        super().__init__(message)
        self.kind = kind
        self.source = source


class _Throttle:
    """进程级串行限速器。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._last: dict[str, float] = {}

    def wait(self, group: str) -> None:
        """占位式限速：锁内计算并预约时间，锁外 sleep；排队过长直接拒绝保护线程池。"""
        interval = _GROUP_INTERVAL.get(group, _GROUP_INTERVAL["default"])
        with self._lock:
            now = time.monotonic()
            last = self._last.get(group, 0.0)
            wait_for = max(0.0, interval - (now - last))
            if wait_for > _THROTTLE_MAX_WAIT:
                raise AkshareError(
                    f"{group} 请求排队过长（预计等待 {wait_for:.1f}s），已拒绝以保护线程池",
                    kind="rate_limited",
                    source=group,
                )
            self._last[group] = now + wait_for
        if wait_for > 0:
            time.sleep(wait_for)


_throttle = _Throttle()

# 限流熔断：东财限流后一段时间内直接跳过该分组，让调用方立刻走备用源，
# 不必每次请求都先等一次东财超时（实测能省 3s 左右）
_BREAKER_SECONDS = 300.0
_breaker: dict[str, float] = {}


def _breaker_check(source: str) -> None:
    """按接口名判定熔断：东财限流阈值是按接口（ut/fields）独立的，
    日K被限流不该连带熔断资金流/快照，否则一个接口限流会让整份报告缺章。"""
    until = _breaker.get(source, 0.0)
    if until > time.monotonic():
        raise AkshareError(
            f"{source} 处于限流熔断期（剩余 {int(until - time.monotonic())}s），直接使用备用源",
            kind="rate_limited",
            source=source,
        )


def _is_rate_limited(exc: Exception) -> bool:
    text = f"{type(exc).__name__} {exc}"
    return "RateLimit" in text or "频率" in text or "限流" in text


def _is_retryable(exc: Exception) -> bool:
    text = str(exc).lower()
    return any(marker in text for marker in _RETRYABLE_MARKERS)


def _slow_begin(source: str) -> None:
    """慢源准入：同一源同时只允许一份全量爬取，冷却期内直接拒绝。"""
    now = time.monotonic()
    with _slow_lock:
        blocked_until = _slow_blocked_until.get(source, 0.0)
        if blocked_until > now:
            raise AkshareError(
                f"{source} 处于慢速快照冷却期（剩余 {int(blocked_until - now)}s），直接使用备用源",
                kind="rate_limited",
                source=source,
            )
        started = _slow_running.get(source)
        if started is not None:
            raise AkshareError(
                f"{source} 全量快照正在拉取中（已 {int(now - started)}s），不再重复发起",
                kind="rate_limited",
                source=source,
            )
        _slow_running[source] = now


def _slow_finish(source: str) -> None:
    """慢源结束：清理在跑标记并进入冷却。

    慢源单次耗时远超调用方超时，结果本身用不上，冷却期内重复发起只会不断浪费线程。
    """
    with _slow_lock:
        _slow_running.pop(source, None)
        _slow_blocked_until[source] = time.monotonic() + _SLOW_BREAKER_SECONDS


def _slow_throttled_call(source: str, group: str, fn: Callable[..., Any], args: tuple, kwargs: dict) -> Any:
    """慢源任务包装：无论成功、失败还是长时间运行结束，都必须释放准入标记。"""
    try:
        return _throttled_call(group, fn, args, kwargs)
    finally:
        _slow_finish(source)


def _throttled_call(group: str, fn: Callable[..., Any], args: tuple, kwargs: dict) -> Any:
    """在 akshare 专用线程池里先限速再执行远端调用。"""
    _throttle.wait(group)
    return fn(*args, **kwargs)


def _maybe_capture_fixture(source: str, args: tuple, kwargs: dict, result: Any) -> None:
    """AK_CAPTURE_FIXTURES=1 时把成功结果按行落盘为 CSV（失败不影响主链路）。"""
    if not settings.AK_CAPTURE_FIXTURES:
        return
    try:
        is_frame = getattr(result, "columns", None) is not None
        if is_frame:
            records = result.to_dict("records")
        elif isinstance(result, list) and result and isinstance(result[0], dict):
            records = result
        else:
            return
        path = akshare_fixture.save_rows(source, args, kwargs, records)
        if path:
            logger.info("fixture 已落盘: %s (%d 行)", path.name, len(records))
    except Exception as exc:
        logger.debug("fixture 落盘失败（忽略）: %s", exc)

def _call(
    group: str,
    source: str,
    fn: Callable[..., Any],
    *args: Any,
    retries: int = 1,
    **kwargs: Any,
) -> Any:
    """执行一次受控的 akshare 调用：专用池限速执行 + 超时 + 限流分类。
 
    慢速全量快照走独立小池，超时后爬虫只会占用慢池，不再牵连主池的其它接口。
    AK_REPLAY_FIXTURES=1 时优先回放本地 CSV 快照（不联网）；AK_CAPTURE_FIXTURES=1 时
    成功结果自动落盘为 CSV，供后续回放。
    """
    replay_rows = akshare_fixture.try_load_rows(source, args, kwargs)
    if replay_rows is not None:
        return akshare_fixture.fixture_frame(replay_rows)
 
    slow = source in _SLOW_SOURCES
    if slow:
        retries = 0  # 慢源失败即进入冷却，重试只会再拉一次全量快照
    admitted = False
    attempt = 0
    while True:
        _breaker_check(source)
        if slow:
            if not admitted:
                _slow_begin(source)
                admitted = True
            try:
                future = _slow_executor.submit(_slow_throttled_call, source, group, fn, args, kwargs)
            except BaseException:
                _slow_finish(source)
                raise
        else:
            future = _ak_executor.submit(_throttled_call, group, fn, args, kwargs)
        try:
            result = future.result(timeout=_AKSHARE_CALL_TIMEOUT)
            _maybe_capture_fixture(source, args, kwargs, result)
            return result
        except FutureTimeoutError:
            future.cancel()
            raise AkshareError(
                f"{source} 调用超时（>{_AKSHARE_CALL_TIMEOUT:.0f}s）",
                kind="network",
                source=source,
            )
        except AkshareError:
            raise
        except Exception as exc:  # akshare 内部异常类型不稳定，统一在此归类
            if _is_rate_limited(exc):
                # 熔断：限流后一段时间内跳过该接口，避免每次请求都先等东财超时
                _breaker[source] = time.monotonic() + _BREAKER_SECONDS
                raise AkshareError(
                    f"{source} 触发东方财富限流，请稍后重试：{exc}",
                    kind="rate_limited",
                    source=source,
                ) from exc
            if attempt < retries and _is_retryable(exc):
                attempt += 1
                logger.warning("%s 网络错误，第 %d 次重试：%s", source, attempt, exc)
                time.sleep(1.0 * attempt)
                continue
            raise AkshareError(f"{source} 调用失败：{exc}", kind="network", source=source) from exc


def _clean(value: Any) -> Any:
    """把 numpy/pandas 标量转为可 JSON 序列化的 python 原生值。"""
    if value is None:
        return None
    if isinstance(value, float):
        return None if not math.isfinite(value) else value
    if isinstance(value, (str, bool, int)):
        return value
    text = str(value).strip()
    if text in ("nan", "NaN", "NaT", "None", "--", ""):
        return None
    return text


def _records(df: Any) -> list[dict]:
    """DataFrame -> list[dict]，键与值均为可序列化原生类型。"""
    if df is None:
        return []
    columns = getattr(df, "columns", None)
    if columns is None:
        raise AkshareError("接口未返回表格数据", kind="parse")
    records: list[dict] = []
    for raw in df.to_dict("records"):
        records.append({str(k): _clean(v) for k, v in raw.items()})
    return records


def _pick(row: dict, *names: str) -> Any:
    """按候选列名取第一个非空值。"""
    for name in names:
        if name in row:
            value = row[name]
            if value is not None and str(value).strip() not in ("", "--"):
                return value
    return None


def _cache_get(dataset: str, key: str, ttl: float) -> Any:
    ck = _cache_key(dataset, key)
    cached = get_mx_timed_cache().get_fresh(ck, ttl)
    if cached is not None:
        return cached
    l2 = get_redis_cache()
    if l2 is None:
        return None
    payload = l2.get(ck)
    if payload is not None:
        get_mx_timed_cache().set(ck, payload)  # 回填 L1，后续请求不再走 Redis
    return payload


def _cache_set(dataset: str, key: str, payload: Any, ttl: float) -> None:
    ck = _cache_key(dataset, key)
    get_mx_timed_cache().set(ck, payload)
    if ttl <= 0:
        return
    l2 = get_redis_cache()
    if l2 is not None:
        l2.set(ck, payload, ttl)


# 缓存 key 的 schema 版本：字段口径变更时递增，一次性让旧结构失效，避免新旧混读
_CACHE_SCHEMA_VERSION = "v1"


def _cache_key(dataset: str, key: str) -> str:
    return get_mx_timed_cache().make_key(f"ak:{dataset}:{_CACHE_SCHEMA_VERSION}", key)


def _merge_series(base: list[dict], new: list[dict], field: str) -> list[dict]:
    """按时间字段合并增量：新值覆盖同日期旧值，结果按时间升序。

    日期格式统一为 ``YYYY-MM-DD``（日K）或 ``YYYY-MM-DD HH:MM:SS``（分钟线），
    字典序与时间序一致，故直接 ``sorted`` 即可。
    """
    if not base:
        return new
    merged: dict[str, dict] = {}
    for row in base:
        merged[str(row.get(field) or "")] = row
    for row in new:
        merged[str(row.get(field) or "")] = row
    merged.pop("", None)
    return [merged[k] for k in sorted(merged)]


# =============================================================================
# 全市场实时行情
# =============================================================================


def _cache_stale(dataset: str, key: str) -> Any:
    """读取过期快照（限流降级用，不按 TTL 判断）。"""
    return get_mx_timed_cache().get_stale(_cache_key(dataset, key))



def _cached_single_flight(dataset: str, key: str, ttl: float, loader: Callable[[], Any]) -> Any:
    """TTL 缓存命中直接返回；未命中走单飞合并，避免同 key 并发穿透远端。"""
    cached = _cache_get(dataset, key, ttl)
    if cached is not None:
        return cached
    return _single_flight(f"{dataset}:{key}", loader)

# 全市场快照落盘缓存：进程重启后先给磁盘快照，避免首屏干等十几秒
_SPOT_DISK_MAX_AGE = 3600.0
_spot_refresh_lock = threading.Lock()
_spot_refreshing = False


def _spot_cache_file() -> Path:
    return Path(settings.DATA_DIR) / "cache" / "spot_all.json"


def _load_spot_disk() -> Optional[tuple[list[dict], float]]:
    path = _spot_cache_file()
    if not path.is_file():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        rows = payload.get("rows")
        saved_at = float(payload.get("saved_at") or 0)
        if isinstance(rows, list) and rows:
            return rows, saved_at
    except Exception as exc:
        logger.warning("读取全市场快照缓存失败：%s", exc)
    return None


def _save_spot_disk(rows: list[dict]) -> None:
    path = _spot_cache_file()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps({"saved_at": time.time(), "rows": rows}, ensure_ascii=False),
            encoding="utf-8",
        )
    except Exception as exc:
        logger.warning("写入全市场快照缓存失败：%s", exc)


def _fresh_meta(source: str) -> dict:
    return {"from_cache": False, "stale_seconds": 0.0, "source": source}


def _stale_meta(age: Optional[float], source: str) -> dict:
    return {"from_cache": True, "stale_seconds": round(float(age or 0.0), 1), "source": source}


def _fetch_spot_live() -> tuple[list[dict], dict]:
    """真实拉取全市场快照：东财 → 腾讯 → 过期快照；同时返回数据来源新鲜度。"""
    try:
        import akshare as ak

        rows = _records(_call("push2", "stock_zh_a_spot_em", ak.stock_zh_a_spot_em))
        if rows:
            return rows, _fresh_meta("akshare:stock_zh_a_spot_em")
        raise AkshareError(
            "stock_zh_a_spot_em 返回空数据", kind="parse", source="stock_zh_a_spot_em"
        )
    except AkshareError as exc:
        logger.warning("stock_zh_a_spot_em 不可用（%s），回退腾讯快照", exc)

    fallback = _tx_spot_rows()
    if fallback:
        return fallback, _fresh_meta("akshare:stock_zh_a_spot_tx")
    stale = _cache_stale("spot_all", "a_share")
    if stale:
        logger.warning("腾讯快照也不可用，退回全市场过期快照")
        age = get_mx_timed_cache().get_stale_age(_cache_key("spot_all", "a_share"))
        return stale, _stale_meta(age, "akshare:stale_snapshot")
    raise AkshareError("东财与腾讯全市场快照均不可用", kind="network", source="stock_zh_a_spot_em")


def _refresh_spot_bg() -> None:
    """后台刷新快照；同一时刻只允许一个刷新任务。"""
    global _spot_refreshing
    with _spot_refresh_lock:
        if _spot_refreshing:
            return
        _spot_refreshing = True
    try:
        rows, _meta = _fetch_spot_live()
        _cache_set("spot_all", "a_share", rows, TTL_SPOT)
        _save_spot_disk(rows)
        logger.info("全市场快照后台刷新完成：%d 行", len(rows))
    except Exception as exc:
        logger.warning("全市场快照后台刷新失败：%s", exc)
    finally:
        with _spot_refresh_lock:
            _spot_refreshing = False


def stock_spot_all() -> list[dict]:
    """全市场 A 股实时快照（仅返回行；需要新鲜度见 stock_spot_all_with_meta）。"""
    return stock_spot_all_with_meta()[0]


def stock_spot_all_with_meta() -> tuple[list[dict], dict]:
    """全市场 A 股实时快照 + 来源新鲜度 meta。

    三级缓存：内存（TTL_SPOT）→ 磁盘快照（1 小时内直接返回并后台异步刷新）
    → 现场拉取；并发请求用单飞合并，避免首屏多个请求各拉一份。
    """
    cached = _cache_get("spot_all", "a_share", TTL_SPOT)
    if cached is not None:
        return cached, _fresh_meta("akshare:spot_all")
    return _single_flight("spot_all", _load_spot_all_miss)


def _load_spot_all_miss() -> tuple[list[dict], dict]:
    snapshot = _load_spot_disk()
    if snapshot is not None:
        rows, saved_at = snapshot
        age = time.time() - saved_at
        if age <= _SPOT_DISK_MAX_AGE:
            # 不写入 TTL 缓存：磁盘快照最长 1 小时，写入 TTL 会把陈旧数据标成新鲜
            threading.Thread(target=_refresh_spot_bg, daemon=True).start()
            return rows, _stale_meta(age, "akshare:spot_disk_snapshot")

    rows, meta = _fetch_spot_live()
    _cache_set("spot_all", "a_share", rows, TTL_SPOT)
    _save_spot_disk(rows)
    return rows, meta


def stock_quote_row(code: str) -> dict:
    """从全市场快照中取单只个股的行情行。"""
    target = (code or "").strip().upper()
    if not target:
        raise AkshareError("股票代码不能为空", kind="not_found", source="stock_zh_a_spot_em")

    for row in stock_spot_all():
        if str(row.get("代码") or "").strip().upper() == target:
            return row
    raise AkshareError(f"未找到股票代码 {target} 的实时行情", kind="not_found", source="stock_zh_a_spot_em")


def index_spot_map() -> dict[str, dict]:
    """沪深重要指数实时行情，按指数名称索引（仅返回映射）。"""
    return index_spot_map_with_meta()[0]


def index_spot_map_with_meta() -> tuple[dict[str, dict], dict]:
    """沪深重要指数实时行情 + 来源新鲜度 meta（5min 缓存 + 并发单飞）。"""
    cached = _cache_get("index_spot", "important", TTL_INDEX)
    if cached is not None:
        return cached, _fresh_meta("akshare:index_spot")
    return _single_flight("index_spot", _load_index_spot_miss)


def _load_index_spot_miss() -> tuple[dict[str, dict], dict]:
    try:
        import akshare as ak

        rows = _records(
            _call(
                "push2",
                "index_zh_spot_em",
                ak.index_zh_spot_em,
                symbol="沪深重要指数",
                retries=0,
            )
        )
        mapping: dict[str, dict] = {}
        for row in rows:
            name = str(row.get("名称") or "").strip()
            if name:
                mapping[name] = row
        if not mapping:
            raise AkshareError(
                "index_zh_spot_em 未返回指数数据", kind="parse", source="index_zh_spot_em"
            )
    except AkshareError as exc:
        # 新浪指数约 1.5s 且列名与东财一致，优先于过期快照
        logger.warning("index_zh_spot_em 不可用（%s），回退新浪指数", exc)
        fallback = _sina_index_rows()
        if fallback:
            _cache_set("index_spot", "important", fallback, TTL_INDEX)
            return fallback, _fresh_meta("akshare:index_zh_spot_sina")
        stale = _cache_stale("index_spot", "important")
        if stale is None:
            raise
        logger.warning("新浪指数也不可用，退回指数过期快照")
        age = get_mx_timed_cache().get_stale_age(_cache_key("index_spot", "important"))
        return stale, _stale_meta(age, "akshare:stale_index_snapshot")

    _cache_set("index_spot", "important", mapping, TTL_INDEX)
    return mapping, _fresh_meta("akshare:index_zh_spot_em")


def index_row(name: str) -> dict:
    """按名称取指数行情行，支持「沪深300」等简称。"""
    label = (name or "").strip()
    if not label:
        raise AkshareError("指数名称不能为空", kind="not_found", source="index_zh_spot_em")

    mapping = index_spot_map()
    if label in mapping:
        return mapping[label]
    for full_name, row in mapping.items():
        if label in full_name or full_name in label:
            return row
    raise AkshareError(f"未找到指数 {label} 的实时行情", kind="not_found", source="index_zh_spot_em")


# =============================================================================
# 财务 / 概况 / 股东
# =============================================================================


def stock_financial_latest(code: str) -> dict:
    """最新报告期的财务指标（指标名 -> 值），6h 缓存。

    akshare ``stock_financial_abstract`` 返回「指标 × 报告期」宽表，
    这里取最近一期转成「一行多指标」，与前端财务卡片结构一致。
    """
    target = (code or "").strip()
    if not target:
        raise AkshareError("股票代码不能为空", kind="not_found", source="stock_financial_abstract")

    def miss() -> dict:
        import akshare as ak

        df = _call(
            "datacenter",
            "stock_financial_abstract",
            ak.stock_financial_abstract,
            symbol=target,
            retries=1,
        )
        rows = _records(df)
        if not rows:
            raise AkshareError(
                f"未获取到 {target} 的财务摘要", kind="not_found", source="stock_financial_abstract"
            )

        period_columns = sorted(
            (key for key in rows[0].keys() if key.isdigit() and len(key) == 8),
            reverse=True,
        )
        today = date.today().strftime("%Y%m%d")
        period = next((p for p in period_columns if p <= today), period_columns[0] if period_columns else "")
        if not period:
            raise AkshareError(
                f"{target} 财务摘要缺少报告期列", kind="parse", source="stock_financial_abstract"
            )

        metrics: dict[str, Any] = {}
        for row in rows:
            name = str(_pick(row, "指标") or "").strip()
            if not name or name in metrics:
                continue
            value = row.get(period)
            if value is None:
                continue
            metrics[name] = value
        if not metrics:
            raise AkshareError(
                f"{target} 在报告期 {period} 无财务指标", kind="not_found", source="stock_financial_abstract"
            )

        payload = {"period": period, "metrics": metrics}
        _cache_set("financial", target, payload, TTL_FINANCIAL)
        return payload

    return _cached_single_flight("financial", target, TTL_FINANCIAL, miss)


def stock_profile(code: str) -> dict:
    """公司概况（item/value 长表转 dict），24h 缓存。"""
    target = (code or "").strip()
    if not target:
        raise AkshareError("股票代码不能为空", kind="not_found", source="stock_individual_info_em")

    def miss() -> dict:
        import akshare as ak

        df = _call(
            "push2",
            "stock_individual_info_em",
            ak.stock_individual_info_em,
            symbol=target,
            retries=1,
        )
        rows = _records(df)
        profile: dict[str, Any] = {}
        for row in rows:
            key = _pick(row, "item", "ITEM", "项目")
            value = _pick(row, "value", "VALUE", "值")
            if key is None:
                continue
            profile[str(key).strip()] = value
        if not profile:
            raise AkshareError(
                f"未获取到 {target} 的公司概况", kind="not_found", source="stock_individual_info_em"
            )
        _cache_set("profile", target, profile, TTL_PROFILE)
        return profile

    return _cached_single_flight("profile", target, TTL_PROFILE, miss)

def _recent_report_periods(limit: int = 3) -> list[str]:
    """最近的若干个已过季末报告期（yyyymmdd），用于股东数据回退。"""
    today = date.today()
    periods: list[str] = []
    year = today.year
    for _ in range(limit + 4):
        for month_day in ("1231", "0930", "0630", "0331"):
            candidate = f"{year}{month_day}"
            if candidate <= today.strftime("%Y%m%d"):
                periods.append(candidate)
        if len(periods) >= limit:
            break
        year -= 1
    return periods[:limit]


def _market_prefixed(code: str) -> str:
    """akshare 股东接口需要 sh/sz 前缀。"""
    target = (code or "").strip().lower()
    if target.startswith(("sh", "sz", "bj")):
        return target
    if target.startswith(("6", "9")):
        return f"sh{target}"
    if target.startswith(("4", "8")):
        return f"bj{target}"
    return f"sz{target}"


def stock_holders(code: str) -> list[dict]:
    """十大股东，按最近可用报告期取数，24h 缓存。"""
    target = (code or "").strip()
    if not target:
        raise AkshareError("股票代码不能为空", kind="not_found", source="stock_gdfx_top_10_em")

    def miss() -> list[dict]:
        import akshare as ak

        symbol = _market_prefixed(target)
        last_error: Optional[AkshareError] = None
        for period in _recent_report_periods(limit=3):
            try:
                df = _call(
                    "datacenter",
                    "stock_gdfx_top_10_em",
                    ak.stock_gdfx_top_10_em,
                    symbol=symbol,
                    date=period,
                    retries=0,
                )
            except AkshareError as exc:
                if exc.kind == "rate_limited":
                    raise
                last_error = exc
                continue
            rows = _records(df)
            if rows:
                _cache_set("holders", target, rows, TTL_HOLDERS)
                return rows

        if last_error is not None:
            raise AkshareError(
                f"未获取到 {target} 的十大股东：{last_error}", kind="not_found", source="stock_gdfx_top_10_em"
            )
        raise AkshareError(
            f"未获取到 {target} 的十大股东（最近报告期均无数据）",
            kind="not_found",
            source="stock_gdfx_top_10_em",
        )

    return _cached_single_flight("holders", target, TTL_HOLDERS, miss)


# =============================================================================
# 板块
# =============================================================================


def sector_row(name: str) -> dict:
    """行业板块行情行（按名称匹配），5min 缓存。"""
    label = (name or "").strip().replace("板块", "").replace("行业", "")
    if not label:
        raise AkshareError("板块名称不能为空", kind="not_found", source="stock_board_industry_name_em")

    cached = _cache_get("sector_all", "industry", TTL_SECTOR)
    if cached is None:
        import akshare as ak

        df = _call(
            "push2",
            "stock_board_industry_name_em",
            ak.stock_board_industry_name_em,
            retries=1,
        )
        rows = _records(df)
        if not rows:
            raise AkshareError(
                "stock_board_industry_name_em 返回空数据",
                kind="parse",
                source="stock_board_industry_name_em",
            )
        cached = rows
        _cache_set("sector_all", "industry", rows, TTL_SECTOR)

    for row in cached:
        board_name = str(row.get("板块名称") or "").strip()
        if board_name == label or label in board_name or board_name in label:
            return row
    raise AkshareError(f"未找到板块 {label} 的行情", kind="not_found", source="stock_board_industry_name_em")


# =============================================================================
# 代码表（供实体解析使用）
# =============================================================================


def stock_code_list() -> list[dict]:
    """全市场 A 股代码/名称表，24h 缓存。"""
    cached = _cache_get("code_list", "a_share", TTL_CODE_LIST)
    if cached is not None:
        return cached

    import akshare as ak

    df = _call("default", "stock_info_a_code_name", ak.stock_info_a_code_name, retries=1)
    rows = _records(df)
    if not rows:
        raise AkshareError("stock_info_a_code_name 返回空数据", kind="parse", source="stock_info_a_code_name")
    _cache_set("code_list", "a_share", rows, TTL_CODE_LIST)
    return rows


def now_text() -> str:
    """抓取时间戳，写入响应 meta 便于判断数据新鲜度。"""
    return datetime.now().isoformat(timespec="seconds")


# =============================================================================
# 历史行情 / 资讯 / 成分股 / 基金 / 市场宽度
# =============================================================================


def _num(value: Any) -> Optional[float]:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        f = float(value)
        return f if math.isfinite(f) else None
    text = str(value).replace(",", "").replace("%", "").strip()
    if not text or text in ("--", "-"):
        return None
    try:
        f = float(text)
    except ValueError:
        return None
    return f if math.isfinite(f) else None


def stock_hist(code: str, start_date: str = "", end_date: str = "", adjust: str = "") -> list[dict]:
    """个股历史日线（前复权需 adjust="qfq"），5min 缓存，返回区间内的全部交易日。

    主源是东财 stock_zh_a_hist_em（走 push2，限流最严）；被限流时回退腾讯
    stock_zh_a_hist_tx，两条链路字段不同，统一在 _tx_hist_rows 映射成中文列名。

    缓存按「代码 + 复权口径」只存一份全量历史，不把 start/end 放进 key：调用方的
    ``days`` 差异由上层切片消化，避免 days=30/60/250 各生成一个 key、各打一次远端。
    因此本函数忽略 ``start_date``，始终拉取 ``_FULL_HIST_START`` 至今。
    """
    target = (code or "").strip()
    if not target:
        raise AkshareError("股票代码不能为空", kind="not_found", source="stock_zh_a_hist_em")
    start = _FULL_HIST_START
    end = (end_date or date.today().strftime("%Y%m%d")).replace("-", "")
    cache_key = f"{target}:{adjust or 'none'}"

    cached = _cache_get("hist", cache_key, TTL_HIST_STOCK)
    if cached is not None:
        return cached

    # 缓存过期后做增量：以过期快照的最后一个交易日为起点重拉（含该日，覆盖盘中变动），
    # 避免每 5 分钟重拉数千行。快照不存在（首次 / 进程重启且 Redis 已过期）时退回全量。
    base = _cache_stale("hist", cache_key) or []
    last_day = str(base[-1].get("日期") or "").replace("-", "") if base else ""
    if last_day:
        start = last_day

    import akshare as ak

    try:
        rows = _records(
            _call(
                "push2his",
                "stock_zh_a_hist_em",
                ak.stock_zh_a_hist_em,
                symbol=target,
                period="daily",
                start_date=start,
                end_date=end,
                adjust=adjust,
                retries=0,
            )
        )
        if not rows:
            raise AkshareError(
                f"未获取到 {target} 的历史行情", kind="not_found", source="stock_zh_a_hist_em"
            )
    except AkshareError as exc:
        if exc.kind == "not_found":
            raise
        logger.warning("东财日K不可用（%s），回退腾讯行情", exc)
        rows = _tx_hist_rows(target, start, end, adjust)
        if not rows:
            raise AkshareError(
                f"东财与腾讯均未返回 {target} 的日K：{exc}",
                kind="network",
                source="stock_zh_a_hist_tx",
            ) from exc

    rows = _merge_series(base, rows, "日期")
    _cache_set("hist", cache_key, rows, TTL_HIST_STOCK)
    return rows


def stock_news(code: str) -> list[dict]:
    """个股新闻（东财），10min 缓存。"""
    target = (code or "").strip()
    if not target:
        raise AkshareError("股票代码不能为空", kind="not_found", source="stock_news_em")

    cached = _cache_get("news", target, TTL_NEWS)
    if cached is not None:
        return cached

    import akshare as ak

    rows = _records(_call("default", "stock_news_em", ak.stock_news_em, symbol=target, retries=1))
    _cache_set("news", target, rows, TTL_NEWS)
    return rows


def stock_notices(code: str, days: int = 365) -> list[dict]:
    """个股公告（东财），1h 缓存。"""
    target = (code or "").strip()
    if not target:
        raise AkshareError("股票代码不能为空", kind="not_found", source="stock_individual_notice_report")

    cached = _cache_get("notice", f"{target}:{days}", TTL_NOTICE)
    if cached is not None:
        return cached

    import akshare as ak

    end = date.today()
    start = end.fromordinal(end.toordinal() - days)
    rows = _records(
        _call(
            "datacenter",
            "stock_individual_notice_report",
            ak.stock_individual_notice_report,
            symbol=target,
            indicator="全部",
            start_date=start.strftime("%Y%m%d"),
            end_date=end.strftime("%Y%m%d"),
            retries=0,
        )
    )
    _cache_set("notice", f"{target}:{days}", rows, TTL_NOTICE)
    return rows


def stock_research(code: str) -> list[dict]:
    """个股研报（东财），1h 缓存。"""
    target = (code or "").strip()
    if not target:
        raise AkshareError("股票代码不能为空", kind="not_found", source="stock_research_report_em")

    cached = _cache_get("research", target, TTL_RESEARCH)
    if cached is not None:
        return cached

    import akshare as ak

    rows = _records(
        _call(
            "datacenter",
            "stock_research_report_em",
            ak.stock_research_report_em,
            symbol=target,
            retries=0,
        )
    )
    _cache_set("research", target, rows, TTL_RESEARCH)
    return rows


def market_news() -> list[dict]:
    """市场级财经要闻（财新主要新闻），10min 缓存。"""
    cached = _cache_get("market_news", "cx", TTL_NEWS)
    if cached is not None:
        return cached

    import akshare as ak

    rows = _records(_call("default", "stock_news_main_cx", ak.stock_news_main_cx, retries=0))
    if not rows:
        raise AkshareError("stock_news_main_cx 未返回新闻", kind="not_found", source="stock_news_main_cx")
    _cache_set("market_news", "cx", rows, TTL_NEWS)
    return rows


def industry_cons(name: str) -> list[dict]:
    """行业板块成分股，24h 缓存。"""
    label = (name or "").strip().replace("板块", "").replace("行业", "")
    if not label:
        raise AkshareError("板块名称不能为空", kind="not_found", source="stock_board_industry_cons_em")

    cached = _cache_get("industry_cons", label, TTL_CONS)
    if cached is not None:
        return cached

    import akshare as ak

    rows = _records(
        _call(
            "push2",
            "stock_board_industry_cons_em",
            ak.stock_board_industry_cons_em,
            symbol=label,
            retries=0,
        )
    )
    if not rows:
        raise AkshareError(f"未找到板块 {label} 的成分股", kind="not_found", source="stock_board_industry_cons_em")
    _cache_set("industry_cons", label, rows, TTL_CONS)
    return rows


def index_cons(symbol: str) -> list[dict]:
    """指数成分股（如 000300 沪深300），24h 缓存。"""
    target = (symbol or "").strip()
    if not target:
        raise AkshareError("指数代码不能为空", kind="not_found", source="index_stock_cons")

    cached = _cache_get("index_cons", target, TTL_CONS)
    if cached is not None:
        return cached

    import akshare as ak

    rows = _records(_call("default", "index_stock_cons", ak.index_stock_cons, symbol=target, retries=0))
    if not rows:
        raise AkshareError(f"未找到指数 {target} 的成分股", kind="not_found", source="index_stock_cons")
    _cache_set("index_cons", target, rows, TTL_CONS)
    return rows


def fund_nav(code: str, indicator: str = "单位净值走势") -> list[dict]:
    """开放式基金净值走势，6h 缓存。"""
    target = (code or "").strip()
    if not target:
        raise AkshareError("基金代码不能为空", kind="not_found", source="fund_open_fund_info_em")

    cached = _cache_get("fund_nav", f"{target}:{indicator}", TTL_FUND)
    if cached is not None:
        return cached

    import akshare as ak

    rows = _records(
        _call(
            "datacenter",
            "fund_open_fund_info_em",
            ak.fund_open_fund_info_em,
            symbol=target,
            indicator=indicator,
            retries=0,
        )
    )
    if not rows:
        raise AkshareError(f"未获取到基金 {target} 的净值", kind="not_found", source="fund_open_fund_info_em")
    _cache_set("fund_nav", f"{target}:{indicator}", rows, TTL_FUND)
    return rows


 # =============================================================================
# 指数估值 / 成分权重 / 板块资讯（脱妙想能力补齐）
# =============================================================================

_INDEX_VALUATION_ALIASES = {
    "沪深300": "沪深300",
    "上证50": "上证50",
    "中证500": "中证500",
    "中证1000": "中证1000",
    "上证180": "上证180",
    "上证380": "上证380",
    "创业板50": "创业板50",
    "深证红利": "深证红利",
    "深证100": "深证100",
    "上证红利": "上证红利",
    "中证100": "中证100",
    "中证800": "中证800",
}


def index_valuation(name: str) -> dict:
    """指数估值（PE/PB + 中位数与分位，乐咕乐股），1h 缓存。

    仅支持 _INDEX_VALUATION_ALIASES 内的主要指数；不支持的指数抛 not_found，
    由调用方明确降级，不静默给空数据。
    """
    label = (name or "").strip()
    symbol = _INDEX_VALUATION_ALIASES.get(label)
    # 带后缀的常见写法（沪深300指数 / 上证50ETF）也做一次包含匹配
    if symbol is None:
         for alias, target in _INDEX_VALUATION_ALIASES.items():
             if alias in label or label in alias:
                 symbol = target
                 break
    if symbol is None:
         raise AkshareError(
             f"暂不支持指数 {label} 的估值查询，支持：{', '.join(_INDEX_VALUATION_ALIASES)}",
             kind="not_found",
             source="stock_index_pe_lg",
         )

    cached = _cache_get("index_valuation", symbol, 3600.0)
    if cached is not None:
         return cached

    import akshare as ak

    pe_rows = _records(_call("default", "stock_index_pe_lg", ak.stock_index_pe_lg, symbol=symbol, retries=0))
    pb_rows = _records(_call("default", "stock_index_pb_lg", ak.stock_index_pb_lg, symbol=symbol, retries=0))
    if not pe_rows:
         raise AkshareError(f"未获取到指数 {symbol} 的市盈率", kind="not_found", source="stock_index_pe_lg")
    latest_pe = pe_rows[-1]
    latest_pb = pb_rows[-1] if pb_rows else {}
    payload = {
         "index_name": symbol,
         "date": str(latest_pe.get("日期") or ""),
         "index_value": _num(latest_pe.get("指数")),
         "pe": _num(latest_pe.get("滚动市盈率")),
         "pe_median": _num(latest_pe.get("滚动市盈率中位数")),
         "pe_equal_weight": _num(latest_pe.get("等权滚动市盈率")),
         "pb": _num(latest_pb.get("市净率")),
         "pb_median": _num(latest_pb.get("市净率中位数")),
         "pb_equal_weight": _num(latest_pb.get("等权市净率")),
    }
    _cache_set("index_valuation", symbol, payload, 3600.0)
    return payload


def index_cons_weight(symbol: str, top: int = 20) -> dict:
    """指数成分权重（中证官网，000 开头指数），24h 缓存。

    深交所指数（399 开头）无公开权重接口，抛 not_found 由调用方降级为成分列表。
    """
    target = (symbol or "").strip()
    if not target:
         raise AkshareError("指数代码不能为空", kind="not_found", source="index_stock_cons_weight_csindex")

    cached = _cache_get("index_cons_weight", target, TTL_CONS)
    if cached is not None:
         return cached

    import akshare as ak

    rows = _records(
         _call("default", "index_stock_cons_weight_csindex", ak.index_stock_cons_weight_csindex, symbol=target, retries=0)
    )
    if not rows:
         raise AkshareError(
             f"未获取到指数 {target} 的成分权重（深交所指数暂不支持）",
             kind="not_found",
             source="index_stock_cons_weight_csindex",
         )

    index_name = str(rows[0].get("指数名称") or target)
    as_of = str(rows[0].get("日期") or "")
    parsed = [
         {
             "code": str(row.get("成分券代码") or "").strip(),
             "name": str(row.get("成分券名称") or "").strip(),
             "weight": _num(row.get("权重")),
         }
         for row in rows
    ]
    parsed = [item for item in parsed if item["code"]]
    parsed.sort(key=lambda item: item["weight"] or 0.0, reverse=True)
    payload = {
         "index_code": target,
         "index_name": index_name,
         "as_of": as_of,
         "total": len(parsed),
         "total_weight": round(sum(item["weight"] or 0.0 for item in parsed), 2),
         "items": parsed[: max(1, min(int(top or 20), 50))],
    }
    _cache_set("index_cons_weight", target, payload, TTL_CONS)
    return payload


def board_summary() -> list[dict]:
    """行业板块日度汇总（涨跌/资金/领涨股，同花顺），10min 缓存 — 板块资讯数据源。"""
    cached = _cache_get("board_summary", "ths", TTL_NEWS)
    if cached is not None:
         return cached

    import akshare as ak

    rows = _records(_call("default", "stock_board_industry_summary_ths", ak.stock_board_industry_summary_ths, retries=0))
    if not rows:
         raise AkshareError("未获取到板块汇总", kind="not_found", source="stock_board_industry_summary_ths")
    _cache_set("board_summary", "ths", rows, TTL_NEWS)
    return rows


def market_breadth() -> dict:
    """全市场涨跌家数与成交额（基于实时快照统计，不额外发请求）。"""
    return market_breadth_with_meta()[0]


def market_breadth_with_meta() -> tuple[dict, dict]:
    """全市场涨跌家数与成交额 + 来源新鲜度 meta。"""
    rows, meta = stock_spot_all_with_meta()
    up = down = flat = 0
    amount = 0.0
    for row in rows:
        change = _num(row.get("涨跌幅"))
        if change is None:
            continue
        if change > 0:
            up += 1
        elif change < 0:
            down += 1
        else:
            flat += 1
        value = _num(row.get("成交额"))
        if value:
            amount += value
    return {
        "total": len(rows),
        "up": up,
        "down": down,
        "flat": flat,
        "amount": round(amount, 2),
    }, meta


# 分钟线缓存 TTL：分时图刷新频率最高，2 分钟兼顾实时性与请求量
TTL_MIN = 120.0

# 宏观数据 TTL：统计局按月/季发布，24h 足够
TTL_MACRO = 24 * 3600.0


def macro_snapshot() -> dict:
    """宏观环境快照：CPI / PPI / 制造业 PMI / M2 同比，各取最近 6 期。

    单指标失败只记入 missing，不抛整体异常——宏观仅用于报告「周期定位」章节，
    缺一项不应拖垮整份报告。
    """
    specs = (
        ("cpi", "CPI同比", "macro_china_cpi", "月份", "全国-同比增长"),
        ("ppi", "PPI同比", "macro_china_ppi", "月份", "当月同比增长"),
        ("pmi", "制造业PMI", "macro_china_pmi", "月份", "制造业-指数"),
    )

    def miss() -> dict:
        import akshare as ak

        out: dict[str, Any] = {"indicators": {}, "missing": []}
        for key, label, source, period_key, value_key in specs:
            try:
                rows = _records(_call("datacenter", source, getattr(ak, source), retries=1))
            except Exception as exc:
                logger.warning("宏观指标 %s 采集失败: %s", label, exc)
                out["missing"].append(label)
                continue
            series = [
                {"period": str(row.get(period_key) or ""), "value": _num(row.get(value_key))}
                for row in rows[-6:]
                if _num(row.get(value_key)) is not None
            ]
            if series:
                out["indicators"][key] = {"label": label, "latest": series[-1], "series": series}
            else:
                out["missing"].append(label)

        # M2 走新浪源，按年月倒序返回，取最近 6 个非空值
        try:
            rows = _records(_call("datacenter", "macro_china_money_supply_sina", ak.macro_china_money_supply_sina, retries=1))
            key = "货币和准货币（广义货币M2）同比增长"
            series = [
                {"period": str(row.get("统计时间") or ""), "value": _num(row.get(key))}
                for row in rows
                if _num(row.get(key)) is not None
            ][:6]
            if series:
                out["indicators"]["m2"] = {"label": "M2同比", "latest": series[0], "series": series}
            else:
                out["missing"].append("M2同比")
        except Exception as exc:
            logger.warning("宏观指标 M2 采集失败: %s", exc)
            out["missing"].append("M2同比")
        return out

    return _cached_single_flight("macro", "cn", TTL_MACRO, miss)


def industry_peer_stats(industry: str, code: str) -> dict:
    """行业同业对比：成分股 PE/PB/涨跌幅分布 + 本股分位。

    成分股名单走 industry_cons（24h 缓存），行情复用进程级全市场快照，
    不额外发请求；行业名缺失或成分股为空时抛错由上层降级。
    """
    target = (code or "").strip()
    cons = industry_cons(industry)
    symbols = {str(row.get("代码") or "").strip() for row in cons}
    if not symbols:
        raise AkshareError(f"行业 {industry} 成分股为空", kind="not_found", source="stock_board_industry_cons_em")

    spot = {str(row.get("代码") or "").strip(): row for row in stock_spot_all()}
    peers = []
    for symbol in symbols:
        row = spot.get(symbol)
        if not row:
            continue
        peers.append(
            {
                "代码": symbol,
                "名称": row.get("名称"),
                "最新价": _num(row.get("最新价")),
                "涨跌幅": _num(row.get("涨跌幅")),
                "市盈率-动态": _num(row.get("市盈率-动态")),
                "市净率": _num(row.get("市净率")),
                "总市值": _num(row.get("总市值")),
            }
        )
    if not peers:
        raise AkshareError(f"行业 {industry} 无可用行情行", kind="network", source="stock_zh_a_spot_em")

    def _quantile(values: list[float], q: float) -> float:
        ordered = sorted(values)
        pos = (len(ordered) - 1) * q
        low, high = int(pos), min(int(pos) + 1, len(ordered) - 1)
        return ordered[low] + (ordered[high] - ordered[low]) * (pos - low)

    pe_values = [p["市盈率-动态"] for p in peers if p["市盈率-动态"] and p["市盈率-动态"] > 0]
    pb_values = [p["市净率"] for p in peers if p["市净率"] and p["市净率"] > 0]
    self_pe = next((p["市盈率-动态"] for p in peers if p["代码"] == target), None)
    stats: dict[str, Any] = {"count": len(peers)}
    if pe_values:
        stats["pe_median"] = round(_quantile(pe_values, 0.5), 2)
        stats["pe_p25"] = round(_quantile(pe_values, 0.25), 2)
        stats["pe_p75"] = round(_quantile(pe_values, 0.75), 2)
        if self_pe and self_pe > 0:
            below = sum(1 for v in pe_values if v < self_pe)
            stats["self_pe_percentile"] = round(below / len(pe_values) * 100, 1)
    if pb_values:
        stats["pb_median"] = round(_quantile(pb_values, 0.5), 2)

    # 按总市值取前 10 家做「可比公司」展示
    ranked = sorted((p for p in peers if p["总市值"]), key=lambda p: p["总市值"], reverse=True)[:10]
    return {"industry": industry, "stats": stats, "peers": ranked}


def stock_hist_min(code: str, period: str = "1", adjust: str = "", days: int = 1) -> list[dict]:
    """个股分钟线（period: 1/5/15/30/60），10min 缓存。

    主源东财 stock_zh_a_hist_min_em（push2）；被限流时回退新浪当日分时，
    tick 先聚合成 1 分钟、再按周期聚合，避免分时图整块空白。
    """
    target = (code or "").strip()
    if not target:
        raise AkshareError("股票代码不能为空", kind="not_found", source="stock_zh_a_hist_min_em")
    if period not in ("1", "5", "15", "30", "60"):
        raise AkshareError(
            f"不支持的分钟周期 {period}（可选 1/5/15/30/60）",
            kind="not_found",
            source="stock_zh_a_hist_min_em",
        )

    cache_key = f"{target}:{period}:{adjust}:{days}"
    cached = _cache_get("hist_min", cache_key, TTL_MIN)
    if cached is not None:
        return cached

    import akshare as ak

    end = date.today()
    start = end.fromordinal(end.toordinal() - max(1, days))
    # 过期后增量：从快照最后一根 K 线的时间开始重拉（含该根，覆盖盘中变动）。
    # 增量失败或返回空时静默退回全量，不让优化路径影响可用性。
    base = _cache_stale("hist_min", cache_key) or []
    last_time = str(base[-1].get("时间") or "") if base else ""
    if last_time:
        try:
            tail = _records(
                _call(
                    "push2",
                    "stock_zh_a_hist_min_em",
                    ak.stock_zh_a_hist_min_em,
                    symbol=target,
                    start_date=last_time,
                    end_date=f"{end.strftime('%Y-%m-%d')} 15:30:00",
                    period=period,
                    adjust=adjust,
                    retries=0,
                )
            )
            if tail:
                rows = _merge_series(base, tail, "时间")
                _cache_set("hist_min", cache_key, rows, TTL_MIN)
                return rows
            logger.debug("%s 分钟线增量为空，退回全量", target)
        except AkshareError as exc:
            logger.debug("%s 分钟线增量失败（%s），退回全量", target, exc)

    try:
        rows = _records(
            _call(
                "push2",
                "stock_zh_a_hist_min_em",
                ak.stock_zh_a_hist_min_em,
                symbol=target,
                start_date=f"{start.strftime('%Y-%m-%d')} 09:00:00",
                end_date=f"{end.strftime('%Y-%m-%d')} 15:30:00",
                period=period,
                adjust=adjust,
                retries=0,
            )
        )
        if not rows:
            raise AkshareError(
                f"未获取到 {target} 的分钟线数据",
                kind="not_found",
                source="stock_zh_a_hist_min_em",
            )
    except AkshareError as exc:
        if exc.kind == "not_found":
            raise
        logger.warning("东财分钟线不可用（%s），回退新浪分时", exc)
        rows = _sina_minute_rows(target, period, days)
        if not rows:
            raise AkshareError(
                f"东财与新浪均未返回 {target} 的分钟数据：{exc}",
                kind="network",
                source="stock_intraday_sina",
            ) from exc

    _cache_set("hist_min", cache_key, rows, TTL_MIN)
    return rows


# =============================================================================
# 非东财备用源（东财 push2 限流时的兜底）
# =============================================================================


def _tx_hist_rows(code: str, start: str, end: str, adjust: str) -> list[dict]:
    """腾讯日K（date/open/close/high/low/volume/turnover/amount）-> 东财中文列名。"""
    import akshare as ak

    try:
        rows = _records(
            _call(
                "default",
                "stock_zh_a_hist_tx",
                ak.stock_zh_a_hist_tx,
                symbol=_market_prefixed(code),
                start_date=start,
                end_date=end,
                adjust=adjust,
                retries=1,
            )
        )
    except AkshareError as exc:
        logger.warning("腾讯日K也不可用：%s", exc)
        return []

    out: list[dict] = []
    prev_close: Optional[float] = None
    for row in rows:
        close = _num(row.get("close"))
        high = _num(row.get("high"))
        low = _num(row.get("low"))
        turnover = _num(row.get("turnover"))
        change = None if (close is None or not prev_close) else round(close - prev_close, 3)
        change_pct = None if change is None else round(change / prev_close * 100, 3)
        amplitude = (
            None
            if (high is None or low is None or not prev_close)
            else round((high - low) / prev_close * 100, 3)
        )
        out.append(
            {
                "日期": str(row.get("date") or "")[:10],
                "开盘": _num(row.get("open")),
                "收盘": close,
                "最高": high,
                "最低": low,
                "成交量": _num(row.get("volume")),
                "成交额": _num(row.get("amount")),
                "振幅": amplitude,
                "涨跌幅": change_pct,
                "涨跌额": change,
                "换手率": None if turnover is None else round(turnover * 100, 3),
            }
        )
        if close is not None:
            prev_close = close
    return out


def _sina_minute_rows(code: str, period: str, days: int) -> list[dict]:
    """新浪分钟 K 线（day/open/high/low/close/volume/amount）-> 东财中文列名。

    一次请求即返回该周期约 1970 根，故按 days 截取；新浪成交量单位是「股」，
    东财是「手」，这里 /100 对齐口径。相比新浪 tick 分时（单日 12~20s），
    该接口约 0.5s，是分钟线的首选备用源。
    """
    import akshare as ak

    try:
        rows = _records(
            _call(
                "default",
                "stock_zh_a_hist_min_sina",
                ak.stock_zh_a_hist_min_sina,
                symbol=_market_prefixed(code),
                period=period,
                adjust="",
                retries=0,
            )
        )
    except AkshareError as exc:
        logger.warning("新浪分钟线不可用：%s", exc)
        return []

    out: list[dict] = []
    for row in rows:
        volume = _num(row.get("volume"))
        out.append(
            {
                "时间": str(row.get("day") or ""),
                "开盘": _num(row.get("open")),
                "收盘": _num(row.get("close")),
                "最高": _num(row.get("high")),
                "最低": _num(row.get("low")),
                "成交量": None if volume is None else round(volume / 100, 2),
                "成交额": _num(row.get("amount")),
            }
        )

    if out and days > 0:
        today = date.today()
        cutoff = today.fromordinal(today.toordinal() - max(1, days)).strftime("%Y-%m-%d")
        out = [item for item in out if item["时间"][:10] >= cutoff]
    return out


# 腾讯全市场快照（拼音列）-> 东财中文核心列
_TX_SPOT_ALIASES = (
    ("名称", ("name",), False),
    ("最新价", ("zxj",), True),
    ("涨跌幅", ("zdf",), True),
    ("涨跌额", ("zd",), True),
    ("成交量", ("volume",), True),
    ("换手率", ("hsl",), True),
    ("量比", ("lb",), True),
    ("市盈率-动态", ("pe_ttm",), True),
    ("市净率", ("pn",), True),
    ("振幅", ("zf",), True),
    ("60日涨跌幅", ("zdf_d60",), True),
)


def _tx_spot_rows() -> list[dict]:
    """腾讯全市场快照 -> 中文核心列。

    只映射口径确定的字段（价格/涨跌幅/换手率/量比/PE/PB）；腾讯侧的市值与
    成交额单位不明确，这里不映射，避免把错误量级展示给用户。
    """
    import akshare as ak

    try:
        rows = _records(_call("default", "stock_zh_a_spot_tx", ak.stock_zh_a_spot_tx, retries=0))
    except AkshareError as exc:
        logger.warning("腾讯全市场快照不可用：%s", exc)
        return []

    out: list[dict] = []
    for row in rows:
        raw_code = str(row.get("code") or "").strip().lower()
        code = raw_code[-6:] if len(raw_code) >= 6 else raw_code
        if not code:
            continue
        item: dict = {"代码": code}
        for target, sources, numeric in _TX_SPOT_ALIASES:
            for src in sources:
                value = row.get(src)
                if value is None or str(value).strip() == "":
                    continue
                item[target] = _num(value) if numeric else str(value)
                break
        out.append(item)
    return out


def _sina_index_rows() -> dict[str, dict]:
    """新浪指数行情（列名与东财一致），按名称索引。"""
    import akshare as ak

    try:
        rows = _records(_call("default", "index_zh_spot_sina", ak.index_zh_spot_sina, retries=0))
    except AkshareError as exc:
        logger.warning("新浪指数不可用：%s", exc)
        return {}

    mapping: dict[str, dict] = {}
    for row in rows:
        name = str(row.get("名称") or "").strip()
        if name:
            mapping[name] = row
    return mapping


# =============================================================================
# 并发单飞：同一数据集同时只让一个请求去拉，其余等待并复用结果
# =============================================================================

_flight_lock = threading.Lock()
_flight_events: dict[str, threading.Event] = {}
_flight_results: dict[str, Any] = {}
_flight_errors: dict[str, BaseException] = {}
_FLIGHT_WAIT = 40.0


def _single_flight(key: str, loader: Callable[[], Any]) -> Any:
    """同一 key 的并发加载只执行一次；等待者复用结果或收到同样的异常。"""
    with _flight_lock:
        event = _flight_events.get(key)
        if event is None:
            event = threading.Event()
            _flight_events[key] = event
            _flight_results.pop(key, None)
            _flight_errors.pop(key, None)
            leader = True
        else:
            leader = False

    if not leader:
        if not event.wait(_FLIGHT_WAIT):
            raise AkshareError(f"{key} 等待并发加载超时", kind="network", source=key)
        with _flight_lock:
            error = _flight_errors.get(key)
            result = _flight_results.get(key)
        if error is not None:
            raise error
        if result is None:
            raise AkshareError(f"{key} 并发加载未返回结果", kind="network", source=key)
        return result

    try:
        result = loader()
    except BaseException as exc:
        with _flight_lock:
            _flight_events.pop(key, None)
            _flight_errors[key] = exc
        event.set()
        raise

    with _flight_lock:
        _flight_events.pop(key, None)
        _flight_results[key] = result
    event.set()
    return result


def index_rows_for(names: list[str]) -> list[dict]:
    """按名称列表批量取指数行情：一次取快照，逐个匹配，避免 N 次请求。"""
    mapping = index_spot_map()
    out: list[dict] = []
    for raw_name in names:
        label = (raw_name or "").strip()
        if not label:
            continue
        row = mapping.get(label)
        if row is None:
            for full_name, candidate in mapping.items():
                if label in full_name or full_name in label:
                    row = candidate
                    break
        if row is not None:
            out.append({"name": label, "row": row})
    return out


# 首页行情图只展示顶部四个指数：名称 -> 新浪指数代码
INDEX_CHART_SYMBOLS = {
    "上证指数": "sh000001",
    "深证成指": "sz399001",
    "创业板指": "sz399006",
    "沪深300": "sh000300",
}


def _index_chart_symbol(name: str) -> str:
    label = (name or "").strip()
    symbol = INDEX_CHART_SYMBOLS.get(label)
    if symbol is None:
        raise AkshareError(
            f"不支持的指数「{label}」，仅支持 {'/'.join(INDEX_CHART_SYMBOLS)}",
            kind="not_found",
            source="index_zh_daily_sina",
        )
    return symbol


def index_daily(name: str, days: int = 30) -> list[dict]:
    """指数日线（新浪 index_zh_daily_sina，1h 缓存），返回前端已识别的中文列。"""
    symbol = _index_chart_symbol(name)
    rows = _cache_get("index_daily", symbol, TTL_HIST)
    if rows is None:
        import akshare as ak

        raw = _records(
            _call("default", "index_zh_daily_sina", ak.index_zh_daily_sina, symbol=symbol, retries=0)
        )
        rows = [
            {
                "日期": str(row.get("date") or ""),
                "开盘": _num(row.get("open")),
                "收盘": _num(row.get("close")),
                "最高": _num(row.get("high")),
                "最低": _num(row.get("low")),
                "成交量": _num(row.get("volume")),
            }
            for row in raw
        ]
        rows = [row for row in rows if row["日期"]]
        if not rows:
            raise AkshareError(f"{name} 日线返回空数据", kind="parse", source="index_zh_daily_sina")
        _cache_set("index_daily", symbol, rows, TTL_HIST)
    return rows[-max(1, days) :]


def index_minute(name: str, period: str = "1", days: int = 1) -> list[dict]:
    """指数分钟线（新浪 stock_zh_a_hist_min_sina，10min 缓存），按交易日截取尾部。"""
    symbol = _index_chart_symbol(name)
    if period not in ("1", "5", "15", "30", "60"):
        raise AkshareError(
            f"不支持的分钟周期 {period}（可选 1/5/15/30/60）",
            kind="not_found",
            source="stock_zh_a_hist_min_sina",
        )
    cache_key = f"{symbol}:{period}"
    rows = _cache_get("index_min", cache_key, TTL_MIN)
    if rows is None:
        import akshare as ak

        raw = _records(
            _call(
                "default",
                "stock_zh_a_hist_min_sina",
                ak.stock_zh_a_hist_min_sina,
                symbol=symbol,
                period=period,
                retries=0,
            )
        )
        rows = [
            {
                "时间": str(row.get("day") or ""),
                "开盘": _num(row.get("open")),
                "收盘": _num(row.get("close")),
                "最高": _num(row.get("high")),
                "最低": _num(row.get("low")),
                "成交量": _num(row.get("volume")),
            }
            for row in raw
        ]
        rows = [row for row in rows if row["时间"]]
        if not rows:
            raise AkshareError(
                f"{name} 分钟线返回空数据", kind="parse", source="stock_zh_a_hist_min_sina"
            )
        _cache_set("index_min", cache_key, rows, TTL_MIN)
    bars_per_day = max(1, 240 // int(period))
    return rows[-bars_per_day * max(1, days) :]
# =============================================================================
# 深度报告数据接口（#32~#35）：三大报表 / 业绩预告 / 资金 / 股权 / 机构 / 主营
# 全部走既有 _call 限速与缓存，上层只看到 list[dict] / dict。
# =============================================================================

TTL_STATEMENT = 12 * 3600.0
TTL_EARNINGS = 6 * 3600.0
TTL_FUND_FLOW = 3600.0
TTL_LHB = 1800.0
TTL_MARGIN = 6 * 3600.0
TTL_DIVIDEND = 12 * 3600.0
TTL_RESTRICTED = 12 * 3600.0
TTL_HOLD_CHANGE = 6 * 3600.0
TTL_INSTITUTE = 1800.0
TTL_FUND_HOLD = 12 * 3600.0
TTL_MAIN_BIZ = 12 * 3600.0

def _sina_prefixed(code: str) -> str:
    """新浪三大报表接口需要 sh/sz/bj 前缀。"""
    target = (code or "").strip().lower()
    if target.startswith(("sh", "sz", "bj")):
        return target
    if target.startswith(("6", "9")):
        return f"sh{target}"
    if target.startswith(("4", "8")):
        return f"bj{target}"
    return f"sz{target}"


def stock_financial_statement(code: str, indicator: str = "资产负债表") -> list[dict]:
    """新浪三大报表（资产负债表/利润表/现金流量表），按报告日倒序，12h 缓存。"""
    target = (code or "").strip()
    if not target:
        raise AkshareError("股票代码不能为空", kind="not_found", source="stock_financial_report_sina")
    if indicator not in ("资产负债表", "利润表", "现金流量表"):
        raise AkshareError(
            f"不支持的报表类型 {indicator}（可选 资产负债表/利润表/现金流量表）",
            kind="not_found",
            source="stock_financial_report_sina",
        )

    def miss() -> list[dict]:
        import akshare as ak

        df = _call(
            "default",
            "stock_financial_report_sina",
            ak.stock_financial_report_sina,
            symbol=_sina_prefixed(target),
            indicator=indicator,
            retries=1,
        )
        rows = _records(df)
        if not rows:
            raise AkshareError(
                f"未获取到 {target} 的{indicator}", kind="not_found", source="stock_financial_report_sina"
            )
        return rows

    return _cached_single_flight("statement", f"{target}:{indicator}", TTL_STATEMENT, miss)


def _report_period_candidates(count: int = 4) -> list[str]:
    """最近的若干报告期（含当前未披露完的），供业绩预告/快报按期回退。"""
    today = date.today()
    periods: list[str] = []
    year = today.year
    while len(periods) < count:
        for month_day in ("1231", "0930", "0630", "0331"):
            periods.append(f"{year}{month_day}")
        year -= 1
    return periods[:count]


def _filter_by_code(rows: list[dict], code: str) -> list[dict]:
    """批量接口按代码过滤（兼容 股票代码/证券代码/公司代码 三种列名）。"""
    return [
        row
        for row in rows
        if str(row.get("股票代码") or row.get("证券代码") or row.get("公司代码") or "") == code
    ]


def stock_earnings_forecast(code: str) -> list[dict]:
    """业绩预告（东财 stock_yjyg_em），按最近 4 个报告期回退，6h 缓存。

    接口按报告期返回全市场数据，本地按代码过滤；无预告时返回空列表（非错误）。
    """
    target = (code or "").strip()
    if not target:
        raise AkshareError("股票代码不能为空", kind="not_found", source="stock_yjyg_em")

    def miss() -> list[dict]:
        import akshare as ak

        last_error: Optional[AkshareError] = None
        for period in _report_period_candidates(4):
            try:
                rows = _records(
                    _call("datacenter", "stock_yjyg_em", ak.stock_yjyg_em, date=period, retries=0)
                )
            except AkshareError as exc:
                if exc.kind == "rate_limited":
                    raise
                last_error = exc
                continue
            matched = _filter_by_code(rows, target)
            if matched:
                return matched
        if last_error is not None and last_error.kind != "not_found":
            raise AkshareError(
                f"未获取到 {target} 的业绩预告：{last_error}", kind="network", source="stock_yjyg_em"
            ) from last_error
        return []

    return _cached_single_flight("earnings_forecast", target, TTL_EARNINGS, miss)


def stock_earnings_express(code: str) -> list[dict]:
    """业绩快报（东财 stock_yjkb_em），按最近 4 个报告期回退，6h 缓存。

    快报披露率低，报告期无记录时东财返回 ``result: null``，akshare 会在
    ``data_json["result"]["pages"]`` 处抛 TypeError。该空态按"本期无快报"处理，
    整体无记录时返回空列表并缓存，避免每次报告都重试 4 个报告期。
    """
    target = (code or "").strip()
    if not target:
        raise AkshareError("股票代码不能为空", kind="not_found", source="stock_yjkb_em")

    def miss() -> list[dict]:
        import akshare as ak

        last_error: Optional[AkshareError] = None
        for period in _report_period_candidates(4):
            try:
                rows = _records(
                    _call("datacenter", "stock_yjkb_em", ak.stock_yjkb_em, date=period, retries=0)
                )
            except AkshareError as exc:
                if exc.kind == "rate_limited":
                    raise
                last_error = exc
                continue
            matched = _filter_by_code(rows, target)
            if matched:
                _cache_set("earnings_express", target, matched, TTL_EARNINGS)
                return matched
        if last_error is not None:
            logger.info("业绩快报 %s 近 4 个报告期无记录（末次异常：%s）", target, last_error)
        _cache_set("earnings_express", target, [], TTL_EARNINGS)
        return []

    return _cached_single_flight("earnings_express", target, TTL_EARNINGS, miss)


def stock_fund_flow(code: str, days: int = 30) -> list[dict]:
    """个股资金流向（东财 hist，按 market 参数取沪/深），1h 缓存，返回最近 days 条。"""
    target = (code or "").strip()
    if not target:
        raise AkshareError("股票代码不能为空", kind="not_found", source="stock_fund_flow_individual_hist_em")
    market = "sh" if target.startswith(("6", "9")) else ("bj" if target.startswith(("4", "8")) else "sz")

    def miss() -> list[dict]:
        import akshare as ak

        rows = _records(
            _call(
                "push2his",
                "stock_fund_flow_individual_hist_em",
                ak.stock_fund_flow_individual_hist_em,
                symbol=target,
                market=market,
                retries=1,
            )
        )
        if not rows:
            raise AkshareError(
                f"未获取到 {target} 的资金流向", kind="not_found", source="stock_fund_flow_individual_hist_em"
            )
        return rows

    rows = _cached_single_flight("fund_flow", target, TTL_FUND_FLOW, miss)
    return rows[-max(1, int(days)) :]


def stock_lhb_detail(code: str, days: int = 90) -> list[dict]:
    """龙虎榜明细（东财），近 days 日历日内按代码过滤，30min 缓存；未上榜返回空列表。"""
    target = (code or "").strip()
    if not target:
        raise AkshareError("股票代码不能为空", kind="not_found", source="stock_lhb_detail_em")
    end = date.today()
    start = end.fromordinal(end.toordinal() - max(1, int(days)))

    def miss() -> list[dict]:
        import akshare as ak

        rows = _records(
            _call(
                "datacenter",
                "stock_lhb_detail_em",
                ak.stock_lhb_detail_em,
                start_date=start.strftime("%Y%m%d"),
                end_date=end.strftime("%Y%m%d"),
                retries=0,
            )
        )
        return [row for row in rows if str(row.get("代码") or "") == target]

    return _cached_single_flight("lhb", f"{target}:{days}", TTL_LHB, miss)


def stock_margin_detail(code: str) -> dict:
    """融资融券明细（沪深交易所按日全量 + 本地过滤），6h 缓存。

    交易所数据 T+1 且当日未必披露，按最近 5 个自然日逐日回退；无记录返回 rows=[]。
    """
    target = (code or "").strip()
    if not target:
        raise AkshareError("股票代码不能为空", kind="not_found", source="stock_margin_detail")

    def miss() -> dict:
        import akshare as ak

        last_error: Optional[AkshareError] = None
        offset = 1
        while offset <= 5:
            d = date.today().fromordinal(date.today().toordinal() - offset).strftime("%Y%m%d")
            try:
                if target.startswith(("6", "9")):
                    rows = _records(
                        _call("datacenter", "stock_margin_detail_sse", ak.stock_margin_detail_sse, date=d, retries=0)
                    )
                    code_col = "标的证券代码"
                else:
                    rows = _records(
                        _call("datacenter", "stock_margin_detail_szse", ak.stock_margin_detail_szse, date=d, retries=0)
                    )
                    code_col = "证券代码"
            except AkshareError as exc:
                if exc.kind == "rate_limited":
                    raise
                last_error = exc
                offset += 1
                continue
            matched = [row for row in rows if str(row.get(code_col) or "") == target]
            if matched:
                return {"date": d, "rows": matched}
            offset += 1
        if last_error is not None:
            raise AkshareError(
                f"未获取到 {target} 的融资融券明细：{last_error}", kind="network", source="stock_margin_detail"
            ) from last_error
        return {"date": "", "rows": []}

    return _cached_single_flight("margin", target, TTL_MARGIN, miss)


def stock_dividend_detail(code: str) -> list[dict]:
    """分红送转历史（东财 datacenter），12h 缓存，按公告日期倒序。"""
    target = (code or "").strip()
    if not target:
        raise AkshareError("股票代码不能为空", kind="not_found", source="stock_history_dividend_detail")

    def miss() -> list[dict]:
        import akshare as ak

        return _records(
            _call(
                "datacenter",
                "stock_history_dividend_detail",
                ak.stock_history_dividend_detail,
                symbol=target,
                indicator="分红",
                retries=1,
            )
        )

    return _cached_single_flight("dividend", target, TTL_DIVIDEND, miss)


def stock_restricted_release(code: str) -> list[dict]:
    """限售解禁队列（东财），12h 缓存；无记录返回空列表。"""
    target = (code or "").strip()
    if not target:
        raise AkshareError("股票代码不能为空", kind="not_found", source="stock_restricted_release_queue_em")

    def miss() -> list[dict]:
        import akshare as ak

        return _records(
            _call(
                "push2",
                "stock_restricted_release_queue_em",
                ak.stock_restricted_release_queue_em,
                symbol=target,
                retries=1,
            )
        )

    return _cached_single_flight("restricted", target, TTL_RESTRICTED, miss)


def stock_hold_change(code: str) -> list[dict]:
    """董监高持股变动（交易所按市场分接口），6h 缓存；无变动返回空列表。

    深交所接口历史版本偶发列缺失崩溃，失败按空数据处理（不阻断报告生成）。
    """
    target = (code or "").strip()
    if not target:
        raise AkshareError("股票代码不能为空", kind="not_found", source="stock_share_hold_change")

    def miss() -> list[dict]:
        import akshare as ak

        if target.startswith(("6", "9")):
            return _records(
                _call(
                    "datacenter",
                    "stock_share_hold_change_sse",
                    ak.stock_share_hold_change_sse,
                    symbol=target,
                    retries=0,
                )
            )
        try:
            rows = _records(
                _call(
                    "datacenter",
                    "stock_share_hold_change_szse",
                    ak.stock_share_hold_change_szse,
                    symbol=target,
                    retries=0,
                )
            )
        except AkshareError as exc:
            logger.warning("深交所高管持股变动不可用（%s），按空数据处理", exc)
            return []
        return [row for row in rows if str(row.get("证券代码") or "") == target]

    return _cached_single_flight("hold_change", target, TTL_HOLD_CHANGE, miss)


def stock_institute_recommend(code: str) -> list[dict]:
    """机构评级（东财全量最新评级 + 本地按代码过滤），30min 缓存。"""
    target = (code or "").strip()
    if not target:
        raise AkshareError("股票代码不能为空", kind="not_found", source="stock_institute_recommend")

    def miss() -> list[dict]:
        import akshare as ak

        rows = _records(
            _call(
                "datacenter",
                "stock_institute_recommend",
                ak.stock_institute_recommend,
                symbol="最新投资评级",
                retries=1,
            )
        )
        return [row for row in rows if str(row.get("股票代码") or "") == target]

    return _cached_single_flight("institute", target, TTL_INSTITUTE, miss)


def stock_fund_hold(code: str) -> list[dict]:
    """基金持仓（东财按最新报告期全量 + 本地过滤），12h 缓存；无记录返回空列表。"""
    target = (code or "").strip()
    if not target:
        raise AkshareError("股票代码不能为空", kind="not_found", source="stock_report_fund_hold")

    def miss() -> list[dict]:
        import akshare as ak

        last_error: Optional[AkshareError] = None
        for period in _report_period_candidates(3):
            try:
                rows = _records(
                    _call(
                        "datacenter",
                        "stock_report_fund_hold",
                        ak.stock_report_fund_hold,
                        symbol="基金持仓",
                        date=period,
                        retries=0,
                    )
                )
            except AkshareError as exc:
                if exc.kind == "rate_limited":
                    raise
                last_error = exc
                continue
            matched = _filter_by_code(rows, target)
            if matched:
                return matched
        if last_error is not None and last_error.kind != "not_found":
            raise AkshareError(
                f"未获取到 {target} 的基金持仓：{last_error}", kind="network", source="stock_report_fund_hold"
            ) from last_error
        return []

    return _cached_single_flight("fund_hold", target, TTL_FUND_HOLD, miss)


def stock_main_business(code: str) -> list[dict]:
    """主营构成（东财，SH/SZ 前缀），12h 缓存。"""
    target = (code or "").strip()
    if not target:
        raise AkshareError("股票代码不能为空", kind="not_found", source="stock_zygc_em")

    def miss() -> list[dict]:
        import akshare as ak

        prefix = "SH" if target.startswith(("6", "9")) else ("BJ" if target.startswith(("4", "8")) else "SZ")
        return _records(
            _call("push2", "stock_zygc_em", ak.stock_zygc_em, symbol=f"{prefix}{target}", retries=1)
        )

    return _cached_single_flight("main_biz", target, TTL_MAIN_BIZ, miss)
