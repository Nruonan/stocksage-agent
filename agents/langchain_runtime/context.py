"""Context trimming helpers for LangChain agents."""

from __future__ import annotations

from typing import Any, NamedTuple

from agents.text_truncation import estimate_tokens, truncate_at_natural_boundary


_TRIM_SUFFIX = "\n…（上下文已压缩）"


class ContextProfile(NamedTuple):
    """一次模型调用可用的上下文预算。

    按用途命名，调用点只引用档位名，不再各自写一套 max_messages/max_chars 数字。
    """

    max_messages: int
    max_chars: int
    max_tokens: int
    pinned_share: float = 0.6


CONTEXT_PROFILES: dict[str, ContextProfile] = {
    "planner": ContextProfile(max_messages=4, max_chars=2000, max_tokens=900),
    "standard": ContextProfile(max_messages=6, max_chars=3000, max_tokens=1400),
    "wide": ContextProfile(max_messages=6, max_chars=4500, max_tokens=2000),
}
DEFAULT_PROFILE = "standard"


def compact_history(
    history: list[Any] | None,
    *,
    profile: str = DEFAULT_PROFILE,
    max_messages: int | None = None,
    max_chars: int | None = None,
    max_tokens: int | None = None,
) -> list[Any]:
    """按预算裁剪历史，system 段与对话段各自分配额度。

    旧实现把 ``max_chars // len(kept)`` 等分给每一条消息：用户偏好、长期洞察、
    历史分析摘要这些 system 块会和 6 条对话一起平分，常见落到 300 字上下，
    上游按 4000 字构造的历史摘要会被砍掉九成。现在改为：

    1. system 段拿 ``max_chars * pinned_share`` 的独立预算，按原顺序装入，
       靠后的块才会被截断或丢弃；
    2. 对话段拿剩余额度，从最新消息往前装，保证最近一轮完整；
    3. 截断走自然边界，不从句子中间切断；
    4. 最后校验 token 上限，超了从最旧的对话开始丢，system 段不动。
    """
    if not history:
        return []

    spec = CONTEXT_PROFILES[profile]
    msg_limit = spec.max_messages if max_messages is None else max_messages
    char_limit = spec.max_chars if max_chars is None else max_chars
    token_limit = spec.max_tokens if max_tokens is None else max_tokens

    pinned: list[Any] = []
    dialogue: list[Any] = []
    for item in history:
        if _is_system(item):
            pinned.append(item)
        else:
            dialogue.append(item)

    dialogue = dialogue[-msg_limit:] if msg_limit > 0 else []

    packed_pinned, pinned_used = _pack_blocks(pinned, int(char_limit * spec.pinned_share))
    packed_dialogue, _ = _pack_blocks(
        dialogue,
        max(0, char_limit - pinned_used),
        newest_first=True,
    )
    return _enforce_token_budget(packed_pinned + packed_dialogue, token_limit)


def _pack_blocks(items: list[Any], budget: int, *, newest_first: bool = False) -> tuple[list[Any], int]:
    """在 budget 字符内依次装入消息，返回装入结果与实际占用字符数。"""
    ordered = list(reversed(items)) if newest_first else list(items)
    packed: list[Any] = []
    used = 0
    for item in ordered:
        remaining = budget - used
        if remaining <= 0:
            break
        if not isinstance(item, dict):
            packed.append(item)
            used += len(str(item))
            continue
        content = str(item.get("content") or "")
        if len(content) > remaining:
            content = truncate_at_natural_boundary(content, remaining, _TRIM_SUFFIX)
        if not content.strip():
            break
        packed.append({**item, "content": content})
        used += len(content)
    if newest_first:
        packed.reverse()
    return packed, used


def _enforce_token_budget(items: list[Any], max_tokens: int) -> list[Any]:
    """超过 token 上限时从最旧的对话丢起；system 段属于硬约束，不参与丢弃。"""
    kept = list(items)
    total = sum(_item_tokens(item) for item in kept)
    index = 0
    while total > max_tokens and index < len(kept):
        if _is_system(kept[index]):
            index += 1
            continue
        total -= _item_tokens(kept[index])
        kept.pop(index)
    return kept


def _item_tokens(item: Any) -> int:
    if isinstance(item, dict):
        return estimate_tokens(str(item.get("content") or ""))
    return estimate_tokens(str(item))


def _is_system(item: Any) -> bool:
    return isinstance(item, dict) and item.get("role") == "system"
