"""数据源限流/降级提示（历史上仅妙想额度类，现已收敛为通用降级语义）。

两条独立链路：
1. 妙想（MX）兜底通道额度用尽 / 接口失败 → 缓存降级提示（mx_data / mx_search / mx_xuangu）。
2. akshare 主链路限流（push2 等）→ 限流语义提示，不再借用"额度"话术。
"""

from __future__ import annotations

# 妙想兜底通道降级提示（额度用尽或接口失败时的统一话术，语义收敛为"限流/降级"）
MX_QUOTA_HINT = (
    "数据源调用受限（妙想兜底额度用尽），以下为缓存数据（若有）；"
    "升级或次日重置后可获取最新数据。"
)

# akshare 主链路限流提示（push2 等被限流且无过期快照时使用）
RATE_LIMITED_HINT = (
    "数据源限流（东财接口触发限流），当前无法获取实时数据；"
    "请稍后重试，或查看历史缓存数据。"
)


def quota_exhausted_no_cache_message(upstream_error: str | None) -> str:
    """妙想兜底不可用且无进程内缓存时的提示（附上游原文，便于核对 Key 是否生效）"""
    base = MX_QUOTA_HINT + "（暂无可用缓存）"
    u = (upstream_error or "").strip()
    if not u:
        return base
    return f"{base} 上游提示：{u}"


def rate_limited_no_cache_message(upstream_error: str | None) -> str:
    """akshare 主链路限流且无可用缓存时的提示"""
    base = RATE_LIMITED_HINT + "（暂无可用缓存）"
    u = (upstream_error or "").strip()
    if not u:
        return base
    return f"{base} 上游提示：{u}"


def is_mx_quota_exhausted(error_text: str | None) -> bool:
    """判断是否命中免费版日限额（状态码 113 等）"""
    if not error_text:
        return False
    s = str(error_text)
    if "状态码 113" in s:
        return True
    if "调用次数已达到上限" in s:
        return True
    if "今日调用次数已达到上限" in s:
        return True
    # 避免宽泛匹配：仅当同时涉及「免费版 + 上限」且明显与调用次数相关时才视为额度类
    if "免费版" in s and "上限" in s:
        if any(k in s for k in ("调用", "次数", "配额", "限额", "Skills")):
            return True
    return False
