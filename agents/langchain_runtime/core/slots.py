"""证据槽位模型 — planner 声明"要哪几类证据"，工具计划按优先级裁剪，证据按槽位归因。

槽位是规划器与工具计划之间唯一的契约：
- `must`：缺了就无法回答，必须执行；
- `if_ok`：有预算就补，受 tool_plan 的预算上限约束；
- `optional`：本轮不执行，只记录为待补证据。
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

SlotPriority = Literal["must", "if_ok", "optional"]

# 槽位 → 可交付该证据的工具（按顺序取第一个可用）
SLOT_TOOLS: dict[str, tuple[str, ...]] = {
    "entity": ("stock_resolver",),
    "time": ("current_time",),
    "quote": ("structured_market_data",),
    "financial": ("structured_market_data",),
    "sentiment": ("mx_search",),
    "web": ("tavily_search",),
    "advisor": ("advisor",),
    "buffett": ("buffett",),
}

SLOT_LABELS: dict[str, str] = {
    "entity": "股票代码",
    "time": "当前时点",
    "quote": "行情数据",
    "financial": "财务数据",
    "sentiment": "资讯舆情",
    "web": "联网资料",
    "advisor": "投资参考",
    "buffett": "巴菲特评估",
}

# 工具 → 槽位（证据归因用，一个工具可能同时服务多个槽位，取第一个）
TOOL_SLOT: dict[str, str] = {
    "stock_resolver": "entity",
    "current_time": "time",
    "structured_market_data": "quote",
    "structured_stock_data": "quote",
    "mx_data": "quote",
    "mx_search": "sentiment",
    "tavily_search": "web",
    "sentiment_ai": "sentiment",
    "advisor": "advisor",
    "buffett": "buffett",
}


class EvidenceSlot(BaseModel):
    """一条证据需求。"""

    id: str
    priority: SlotPriority = "if_ok"
    source: list[str] = Field(default_factory=list)

    def model_post_init(self, __context) -> None:
        if not self.source:
            self.source = list(SLOT_TOOLS.get(self.id, ()))


class SlotGap(BaseModel):
    """归因到槽位的证据缺口。"""

    slot: str = ""
    label: str = ""
    reason: str = ""
    priority: str = ""


def slot_label(slot_id: str) -> str:
    return SLOT_LABELS.get(slot_id, slot_id or "未知证据")


def slot_for_tool(tool: str) -> str:
    return TOOL_SLOT.get(tool or "", "")
