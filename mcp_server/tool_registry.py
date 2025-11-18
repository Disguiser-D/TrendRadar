"""
统一的工具元数据注册表。

该模块将 TrendRadar MCP 工具的描述、参数 Schema 与实际 runner 进行绑定，
便于在不同的 AI Provider（OpenAI、Claude 等）之间复用。
"""

from __future__ import annotations

from typing import Any, Dict, List, Tuple


def _platform_array_schema(description: str) -> Dict[str, Any]:
    return {
        "type": "array",
        "items": {"type": "string"},
        "description": description,
    }


TOOL_REGISTRY: List[Dict[str, Any]] = [
    {
        "name": "get_latest_news",
        "category": "data",
        "description": "获取最新一批爬取的新闻数据，可按平台过滤，默认返回 50 条。",
        "runner": ("data", "get_latest_news"),
        "parameters": {
            "type": "object",
            "properties": {
                "platforms": _platform_array_schema("平台 ID 列表，如 ['zhihu','weibo']"),
                "limit": {"type": "integer", "description": "返回条数，默认 50"},
                "include_url": {
                    "type": "boolean",
                    "description": "是否包含 URL，默认 False（节省 token）",
                },
            },
        },
    },
    {
        "name": "get_news_by_date",
        "category": "data",
        "description": "按日期查询新闻，支持自然语言日期（昨天、3天前、上周一等）。",
        "runner": ("data", "get_news_by_date"),
        "parameters": {
            "type": "object",
            "properties": {
                "date_query": {"type": "string", "description": "日期查询表达式，默认“今天”"},
                "platforms": _platform_array_schema("平台 ID 列表，可选"),
                "limit": {"type": "integer", "description": "返回条数，默认 50"},
                "include_url": {"type": "boolean", "description": "是否包含 URL"},
            },
        },
    },
    {
        "name": "get_trending_topics",
        "category": "data",
        "description": "统计 config/frequency_words.txt 中关注词出现频率，支持 current/daily。",
        "runner": ("data", "get_trending_topics"),
        "parameters": {
            "type": "object",
            "properties": {
                "top_n": {"type": "integer", "description": "返回 TOP N，默认 10"},
                "mode": {
                    "type": "string",
                    "description": "统计模式：current/daily/incremental",
                },
            },
        },
    },
    {
        "name": "search_news",
        "category": "search",
        "description": "统一关键词/模糊/实体搜索接口，可指定平台、日期范围和排序方式。",
        "runner": ("search", "search_news_unified"),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "查询内容"},
                "search_mode": {
                    "type": "string",
                    "description": "keyword/fuzzy/entity，默认 keyword",
                },
                "platforms": _platform_array_schema("平台过滤列表"),
                "date_range": {
                    "type": "object",
                    "description": "日期范围 {start:YYYY-MM-DD,end:YYYY-MM-DD}",
                    "properties": {
                        "start": {"type": "string"},
                        "end": {"type": "string"},
                    },
                },
                "limit": {"type": "integer", "description": "返回条数"},
                "sort_by": {
                    "type": "string",
                    "description": "relevance/weight/date",
                },
                "threshold": {
                    "type": "number",
                    "description": "模糊模式相似度阈值",
                },
                "include_url": {"type": "boolean", "description": "是否包含链接"},
            },
            "required": ["query"],
        },
    },
    {
        "name": "search_related_news_history",
        "category": "search",
        "description": "根据参考文本和时间范围检索历史相似新闻。",
        "runner": ("search", "search_related_news_history"),
        "parameters": {
            "type": "object",
            "properties": {
                "reference_text": {"type": "string", "description": "参考文本或标题"},
                "time_preset": {
                    "type": "string",
                    "description": "yesterday/last_week/last_month/custom",
                },
                "start_date": {"type": "string", "description": "自定义开始日期"},
                "end_date": {"type": "string", "description": "自定义结束日期"},
                "threshold": {
                    "type": "number",
                    "description": "相似度阈值，默认 0.4",
                },
                "limit": {"type": "integer", "description": "返回条数，默认 50"},
                "include_url": {"type": "boolean", "description": "是否包含链接"},
            },
            "required": ["reference_text"],
        },
    },
    {
        "name": "analyze_topic_trend",
        "category": "analytics",
        "description": "统一的话题趋势分析（热度趋势、生命周期、爆火、预测）。",
        "runner": ("analytics", "analyze_topic_trend_unified"),
        "parameters": {
            "type": "object",
            "properties": {
                "topic": {"type": "string", "description": "分析话题"},
                "analysis_type": {
                    "type": "string",
                    "description": "trend/lifecycle/viral/predict",
                },
                "date_range": {
                    "type": "object",
                    "properties": {
                        "start": {"type": "string"},
                        "end": {"type": "string"},
                    },
                    "description": "日期范围，可选",
                },
                "threshold": {"type": "number", "description": "爆火阈值"},
                "lookahead_hours": {"type": "integer", "description": "预测窗口小时数"},
                "platforms": _platform_array_schema("平台过滤"),
            },
            "required": ["topic"],
        },
    },
    {
        "name": "analyze_data_insights",
        "category": "analytics",
        "description": "平台对比、活跃度、关键词共现等统一数据洞察。",
        "runner": ("analytics", "analyze_data_insights_unified"),
        "parameters": {
            "type": "object",
            "properties": {
                "insight_type": {
                    "type": "string",
                    "description": "platform_compare/platform_activity/keyword_cooccur",
                },
                "topic": {"type": "string", "description": "话题，可选"},
                "date_range": {
                    "type": "object",
                    "properties": {"start": {"type": "string"}, "end": {"type": "string"}},
                },
                "min_frequency": {"type": "integer", "description": "共现最小频次"},
                "top_n": {"type": "integer", "description": "返回条数"},
            },
        },
    },
    {
        "name": "analyze_sentiment",
        "category": "analytics",
        "description": "情感倾向分析，支持指定话题或自定义文本。",
        "runner": ("analytics", "analyze_sentiment"),
        "parameters": {
            "type": "object",
            "properties": {
                "topic": {"type": "string"},
                "content": {"type": "string"},
                "platforms": _platform_array_schema("平台过滤"),
                "date_range": {
                    "type": "object",
                    "properties": {"start": {"type": "string"}, "end": {"type": "string"}},
                },
            },
        },
    },
    {
        "name": "find_similar_news",
        "category": "analytics",
        "description": "根据输入文本查找相似新闻，支持相似度阈值与链接返回。",
        "runner": ("analytics", "find_similar_news"),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "参考文本/新闻"},
                "limit": {"type": "integer", "description": "返回条数"},
                "threshold": {"type": "number", "description": "相似度阈值"},
                "include_url": {"type": "boolean", "description": "是否包含链接"},
            },
            "required": ["query"],
        },
    },
    {
        "name": "generate_summary_report",
        "category": "analytics",
        "description": "生成每日/每周热点摘要，可选日期范围及平台过滤。",
        "runner": ("analytics", "generate_summary_report"),
        "parameters": {
            "type": "object",
            "properties": {
                "report_type": {
                    "type": "string",
                    "description": "daily/weekly/custom，默认 daily",
                },
                "date_range": {
                    "type": "object",
                    "properties": {"start": {"type": "string"}, "end": {"type": "string"}},
                },
                "platforms": _platform_array_schema("平台过滤"),
                "include_rankings": {"type": "boolean", "description": "是否包含榜单"},
            },
        },
    },
    {
        "name": "get_current_config",
        "category": "system",
        "description": "读取当前 config.yaml，可按模块划分。",
        "runner": ("config", "get_current_config"),
        "parameters": {
            "type": "object",
            "properties": {
                "section": {
                    "type": "string",
                    "description": "app/crawler/push/keywords/weights",
                }
            },
        },
    },
    {
        "name": "get_system_status",
        "category": "system",
        "description": "返回系统运行状态、数据区间、缓存情况。",
        "runner": ("system", "get_system_status"),
        "parameters": {"type": "object", "properties": {}},
    },
    {
        "name": "trigger_crawl",
        "category": "system",
        "description": "手动触发一次爬虫，可选是否保存到 output。",
        "runner": ("system", "trigger_crawl"),
        "parameters": {
            "type": "object",
            "properties": {
                "platforms": _platform_array_schema("指定平台，不填则全部"),
                "save_to_local": {"type": "boolean", "description": "是否保存到 output"},
                "include_url": {"type": "boolean", "description": "是否包含链接"},
            },
        },
    },
]


def build_tool_specs(toolkit: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    """
    根据工具实例构建运行时 spec，包含 runner 与元数据。
    """
    specs: Dict[str, Dict[str, Any]] = {}
    for definition in TOOL_REGISTRY:
        tool_name = definition["name"]
        module_key, attr_name = definition["runner"]
        runner = getattr(toolkit[module_key], attr_name)
        specs[tool_name] = {
            "category": definition["category"],
            "description": definition["description"],
            "schema": definition["parameters"],
            "runner": runner,
        }
    return specs


def get_openai_tool_specs() -> List[Dict[str, Any]]:
    """
    将统一工具元数据转换为 OpenAI Responses 所需的 tool schema。
    """
    openai_tools: List[Dict[str, Any]] = []
    for definition in TOOL_REGISTRY:
        openai_tools.append(
            {
                "name": definition["name"],
                "type": "function",
                "function": {
                    "name": definition["name"],
                    "description": definition["description"],
                    "parameters": definition["parameters"],
                },
            }
        )
    return openai_tools
