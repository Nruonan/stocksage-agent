"""决策回归集：真实问题 → 期望槽位与工具集合（不依赖 LLM）。

每条用例都是线上真实问法（同义词、省略表达、多标的、非个股目标），
断言 planner 的槽位（含优先级）与 tool_plan 最终立项的工具序列，
防止后续改动规划器时悄悄把"问股价"退回成全量采集，或把该有的证据漏掉。

字段说明：
- question：用户原话；
- target_type：planner 判定的目标类型；
- slots：期望的槽位与优先级，顺序固定为 entity/time/quote/financial/sentiment/web/advisor/buffett；
- tools：tool_plan 立项后的工具序列（顺序即执行顺序）；
- entities：调用方已解析出的标的（缺省则让 tool_plan 自己按代码/名称解析）；
- selected_tools：用户显式启用的工具；
- clarification：是否需要先向用户确认股票代码（缺省 False）。
"""

CASES: list[dict] = [
    # ---- 个股：纯行情（不应连带财务/舆情/投资参考）----
    {
        "question": "600519 现在多少钱",
        "target_type": "single_stock",
        "slots": [("time", "must"), ("quote", "must")],
        "tools": ["current_time", "structured_market_data"],
    },
    {
        "question": "601899 今年涨跌幅",
        "target_type": "single_stock",
        "slots": [("time", "must"), ("quote", "must")],
        "tools": ["current_time", "structured_market_data"],
    },
    {
        "question": "300750 最近走势和估值",
        "target_type": "single_stock",
        "slots": [("time", "must"), ("quote", "must")],
        "tools": ["current_time", "structured_market_data"],
    },
    {
        "question": "601899 today performance",
        "target_type": "single_stock",
        "slots": [("time", "must"), ("quote", "must")],
        "tools": ["current_time", "structured_market_data"],
    },
    {
        "question": "600519",
        "target_type": "single_stock",
        "slots": [("time", "must"), ("quote", "must")],
        "tools": ["current_time", "structured_market_data"],
    },
    # ---- 个股：财报/财务 ----
    {
        "question": "300308 最新财报净利润多少",
        "target_type": "single_stock",
        "slots": [("time", "must"), ("quote", "must"), ("financial", "must")],
        "tools": ["current_time", "structured_market_data"],
    },
    {
        "question": "工业富联 ROE 和毛利率怎么样",
        "target_type": "single_stock",
        "slots": [
            ("entity", "must"),
            ("time", "must"),
            ("quote", "must"),
            ("financial", "must"),
            ("sentiment", "if_ok"),
            ("advisor", "must"),
        ],
        "tools": ["stock_resolver", "current_time", "structured_market_data", "mx_search", "advisor"],
    },
    # ---- 个股：资讯舆情 ----
    {
        "question": "601138 有没有利空消息",
        "target_type": "single_stock",
        "slots": [("time", "must"), ("quote", "must"), ("sentiment", "must")],
        "tools": ["current_time", "structured_market_data", "mx_search"],
    },
    {
        "question": "宁德时代有没有雷",
        "target_type": "single_stock",
        "slots": [
            ("entity", "must"),
            ("time", "must"),
            ("quote", "must"),
            ("sentiment", "must"),
        ],
        "tools": ["stock_resolver", "current_time", "structured_market_data", "mx_search"],
    },
    {
        "question": "比亚迪最近有什么新闻",
        "target_type": "single_stock",
        "slots": [
            ("entity", "must"),
            ("time", "must"),
            ("quote", "must"),
            ("sentiment", "must"),
        ],
        "tools": ["stock_resolver", "current_time", "structured_market_data", "mx_search"],
    },
    # ---- 个股：投资判断（advisor 必须，财务/舆情按预算补）----
    {
        "question": "中国平安 能买吗",
        "target_type": "single_stock",
        "slots": [
            ("entity", "must"),
            ("time", "must"),
            ("quote", "must"),
            ("financial", "if_ok"),
            ("sentiment", "if_ok"),
            ("advisor", "must"),
        ],
        "tools": ["stock_resolver", "current_time", "structured_market_data", "mx_search", "advisor"],
    },
    {
        "question": "五粮液 值得上车吗",
        "target_type": "single_stock",
        "slots": [
            ("entity", "must"),
            ("time", "must"),
            ("quote", "must"),
            ("financial", "if_ok"),
            ("sentiment", "if_ok"),
            ("advisor", "must"),
        ],
        "tools": ["stock_resolver", "current_time", "structured_market_data", "mx_search", "advisor"],
    },
    {
        "question": "中微公司 现在贵不贵",
        "target_type": "single_stock",
        "slots": [
            ("entity", "must"),
            ("time", "must"),
            ("quote", "must"),
            ("financial", "if_ok"),
            ("sentiment", "if_ok"),
            ("advisor", "must"),
        ],
        "tools": ["stock_resolver", "current_time", "structured_market_data", "mx_search", "advisor"],
    },
    {
        "question": "茅台最近涨得怎么样",
        "target_type": "single_stock",
        "clarification": True,
        "slots": [
            ("entity", "must"),
            ("time", "must"),
            ("quote", "must"),
            ("financial", "if_ok"),
            ("sentiment", "if_ok"),
            ("advisor", "must"),
        ],
        "tools": ["stock_resolver", "current_time", "mx_search", "advisor"],
    },
    # ---- 省略表达 / 名称无代码 ----
    {
        "question": "分析一下今天的紫金矿业走势",
        "target_type": "single_stock",
        "entities": [("601899", "紫金矿业")],
        "slots": [
            ("entity", "must"),
            ("time", "must"),
            ("quote", "must"),
            ("financial", "if_ok"),
            ("sentiment", "if_ok"),
            ("advisor", "must"),
        ],
        "tools": ["stock_resolver", "current_time", "structured_market_data", "mx_search", "advisor"],
    },
    {
        "question": "中微公司今年走势怎么样",
        "target_type": "single_stock",
        "entities": [("688012", "中微公司")],
        "slots": [
            ("entity", "must"),
            ("time", "must"),
            ("quote", "must"),
            ("financial", "if_ok"),
            ("sentiment", "if_ok"),
            ("advisor", "must"),
        ],
        "tools": ["stock_resolver", "current_time", "structured_market_data", "mx_search", "advisor"],
    },
    {
        "question": "分析一下今天银锡矿业",
        "target_type": "single_stock",
        "entities": [("000426", "兴业银锡")],
        "slots": [
            ("entity", "must"),
            ("time", "must"),
            ("quote", "must"),
            ("financial", "if_ok"),
            ("sentiment", "if_ok"),
            ("advisor", "must"),
        ],
        "tools": ["stock_resolver", "current_time", "structured_market_data", "mx_search", "advisor"],
    },
    {
        "question": "贵州茅台今天股价多少",
        "target_type": "single_stock",
        "slots": [("entity", "must"), ("time", "must"), ("quote", "must")],
        "tools": ["stock_resolver", "current_time", "structured_market_data"],
    },
    {
        "question": "介绍下招商银行",
        "target_type": "single_stock",
        "slots": [("entity", "must"), ("time", "must"), ("quote", "must")],
        "tools": ["stock_resolver", "current_time", "structured_market_data"],
    },
    # ---- 多标的 ----
    {
        "question": "600519 600036 哪个更好",
        "target_type": "single_stock",
        "slots": [("time", "must"), ("quote", "must")],
        "tools": ["current_time", "structured_market_data"],
    },
    {
        "question": "宁德时代和比亚迪的财务对比",
        "target_type": "single_stock",
        "slots": [("entity", "must"), ("time", "must"), ("quote", "must"), ("financial", "must")],
        "tools": ["stock_resolver", "current_time", "structured_market_data"],
    },
    # ---- 非个股目标 ----
    {
        "question": "半导体板块最近怎么看",
        "target_type": "sector",
        "slots": [
            ("time", "must"),
            ("quote", "must"),
            ("financial", "must"),
            ("web", "must"),
            ("advisor", "if_ok"),
        ],
        "tools": ["current_time", "structured_market_data", "tavily_search", "advisor"],
    },
    {
        "question": "沪深300今年走势和估值",
        "target_type": "index",
        "slots": [("time", "must"), ("quote", "must")],
        "tools": ["current_time", "structured_market_data"],
    },
    {
        "question": "中证白酒基金还能买吗",
        "target_type": "fund",
        "slots": [
            ("time", "must"),
            ("quote", "must"),
            ("financial", "must"),
            ("advisor", "if_ok"),
        ],
        "tools": ["current_time", "structured_market_data", "advisor"],
    },
    {
        "question": "大盘怎么看",
        "target_type": "market",
        "slots": [("time", "must"), ("quote", "must"), ("web", "must"), ("advisor", "if_ok")],
        "tools": ["current_time", "structured_market_data", "tavily_search", "advisor"],
    },
    {
        "question": "最近宏观政策怎么样",
        "target_type": "macro",
        "slots": [("time", "must"), ("web", "must"), ("advisor", "if_ok")],
        "tools": ["current_time", "tavily_search", "advisor"],
    },
    {
        "question": "降息对银行股有什么影响",
        "target_type": "macro",
        "slots": [("time", "must"), ("web", "must")],
        "tools": ["current_time", "tavily_search"],
    },
    # ---- 无需工具的纯语义问题 ----
    {
        "question": "ROE 是什么意思",
        "target_type": "concept",
        "slots": [],
        "tools": [],
    },
    {
        "question": "你好",
        "target_type": "general_chat",
        "slots": [],
        "tools": [],
    },
    {
        "question": "帮我总结一下仓位管理原则",
        "target_type": "general_chat",
        "slots": [],
        "tools": [],
    },
    # ---- 显式启用 buffett ----
    {
        "question": "600519 用巴菲特框架看下",
        "target_type": "single_stock",
        "selected_tools": ["buffett"],
        "slots": [("time", "must"), ("quote", "must"), ("buffett", "must")],
        "tools": ["current_time", "structured_market_data", "buffett"],
    },
]
