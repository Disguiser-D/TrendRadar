"""
TrendRadar 外部 HTTP API

该模块复用 MCP 工具的业务逻辑，对外提供标准 HTTP 接口，便于企业微信、
飞书或其他系统通过 HTTPS 调用 TrendRadar 的分析能力。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import re
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import uvicorn
from fastapi import FastAPI, HTTPException, status
from pydantic import BaseModel, Field
import yaml

from .app_context import get_toolkit, get_configured_root
from .tool_registry import build_tool_specs, get_openai_tool_specs
from .openai_proxy import OpenAIProxy
from .tool_registry import build_tool_specs, get_openai_tool_specs

LOGGER = logging.getLogger("trendradar.api")


class ToolInvocationRequest(BaseModel):
    """显式调用某个工具的请求体。"""

    tool: str = Field(..., description="要调用的工具名称")
    params: Dict[str, Any] = Field(
        default_factory=dict, description="传递给工具的参数"
    )
    metadata: Dict[str, Any] = Field(
        default_factory=dict,
        description="可选上下文信息（来源渠道、用户ID等），原样回传",
    )


class MessageAnalysisRequest(BaseModel):
    """
    面向 IM 场景的请求体，机器人只需转发原始文本即可。
    """

    message: str = Field(..., description="用户输入的自然语言内容")
    tool: Optional[str] = Field(
        None,
        description="可选：指定工具名称，若为空则由服务自动判断",
    )
    params: Dict[str, Any] = Field(
        default_factory=dict,
        description="补充参数。例如日期范围、平台列表等",
    )
    channel: Optional[str] = Field(
        None,
        description="来源渠道（wecom、feishu 等），用于日志与审计",
    )
    user_id: Optional[str] = Field(
        None,
        description="来源平台中的用户ID，便于未来的上下文记忆",
    )
    session_id: Optional[str] = Field(
        None,
        description="可选会话ID，方便多轮对话场景中追踪请求",
    )


class AIProxyRequest(BaseModel):
    """
    由外部模型（如 OpenAI Responses）自行选择/调用工具的请求体。
    """

    message: str = Field(..., description="用户输入的自然语言内容")
    model: Optional[str] = Field(None, description="可选：覆盖默认模型")
    provider: Optional[str] = Field(
        None, description="可选：模型提供商，当前支持 openai-compatible"
    )
    metadata: Dict[str, Any] = Field(
        default_factory=dict, description="可选：渠道/用户ID等上下文"
    )

class AnalysisRouter:
    """
    基于 MCP 工具的路由器，负责将请求分发给具体工具并返回结果。
    """

    INCLUDE_URL_TOOLS = {
        "get_latest_news",
        "get_news_by_date",
        "search_news",
        "search_related_news_history",
        "find_similar_news",
        "trigger_crawl",
    }
    LIMIT_TOOLS = {
        "get_latest_news",
        "get_news_by_date",
        "search_news",
        "search_related_news_history",
        "find_similar_news",
        "trigger_crawl",
    }

    def __init__(self, project_root: Optional[str] = None) -> None:
        self.project_root = project_root
        self.tools = get_toolkit(project_root)
        self.tool_specs = build_tool_specs(self.tools)
        self.ai_config = self._load_ai_config()

    def _load_ai_config(self) -> Dict[str, Any]:
        """加载 AI 配置（从 config.yaml + 环境变量）。"""
        base_root = (
            Path(self.project_root).expanduser().resolve()
            if self.project_root
            else Path(__file__).resolve().parent.parent
        )
        config_path = base_root / "config" / "config.yaml"
        try:
            with open(config_path, "r", encoding="utf-8") as f:
                cfg = yaml.safe_load(f) or {}
        except Exception:
            cfg = {}
        self.config_data = cfg
        self.platform_aliases = self._build_platform_aliases(cfg)
        ai_cfg = cfg.get("ai", {}) or {}

        # 允许配置文件直接写 key，也允许通过环境变量覆盖
        api_base = os.environ.get("AI_API_BASE", ai_cfg.get("api_base"))
        api_key = ai_cfg.get("api_key") or os.environ.get(
            (ai_cfg.get("api_key_env") or "").strip() or "AI_API_KEY"
        )
        if not api_key:
            api_key = os.environ.get("AI_API_KEY") or os.environ.get("OPENAI_API_KEY")
        model = os.environ.get("AI_MODEL", ai_cfg.get("model"))

        ai_cfg.update(
            {
                "api_base": api_base,
                "api_key": api_key,
                "model": model,
            }
        )
        return ai_cfg

    def _build_platform_aliases(self, config: Dict[str, Any]) -> Dict[str, str]:
        """构建平台别名映射，支持“知乎/微博”等自然语言映射到平台 ID。"""
        aliases = {}
        platforms = (config or {}).get("platforms", [])
        for plat in platforms:
            pid = plat.get("id")
            name = plat.get("name")
            if pid:
                aliases[pid.lower()] = pid
            if name:
                aliases[name.lower()] = pid
        # 手动补充常见别称
        custom = {
            "知乎": "zhihu",
            "微博": "weibo",
            "豆瓣": "douban",
            "抖音": "douyin",
            "头条": "toutiao",
            "今日头条": "toutiao",
            "虎扑": "hupu",
            "哔哩哔哩": "bilibili-hot-search",
            "b站": "bilibili-hot-search",
        }
        for alias, pid in custom.items():
            aliases.setdefault(alias.lower(), pid)
        return aliases

    def list_tools(self) -> List[Dict[str, Any]]:
        """返回公开的工具列表，隐藏 runner 字段。"""
        tools = []
        for name, spec in self.tool_specs.items():
            tools.append(
                {
                    "name": name,
                    "category": spec.get("category"),
                    "description": spec.get("description"),
                    "schema": spec.get("schema"),
                }
            )
        return tools

    def run_tool(self, tool_name: str, params: Dict[str, Any]) -> Dict[str, Any]:
        """调用指定工具。"""
        resolved_name = tool_name.strip() if tool_name else ""
        if resolved_name not in self.tool_specs:
            raise KeyError(f"未知的工具：{tool_name}")

        normalized_params = self._normalize_params(resolved_name, params or {})
        runner = self.tool_specs[resolved_name]["runner"]
        try:
            return runner(**normalized_params)
        except TypeError as exc:
            raise ValueError(f"参数不匹配：{exc}") from exc
        except ValueError as exc:
            raise ValueError(f"参数格式错误：{exc}") from exc

    def _normalize_params(self, tool_name: str, params: Dict[str, Any]) -> Dict[str, Any]:
        """
        对调用参数做预处理：填充默认值、解析日期、限制条数等。
        参考 README-MCP-FAQ 中的默认策略。
        """
        normalized = dict(params or {})

        def _parse_date(value: str) -> datetime:
            return datetime.strptime(value.strip(), "%Y-%m-%d")

        def _normalize_platforms(value):
            if not value:
                return None
            if isinstance(value, str):
                raw = [value]
            else:
                raw = value
            normalized_platforms = []
            for item in raw:
                key = str(item).strip().lower()
                pid = self.platform_aliases.get(key, item)
                normalized_platforms.append(pid)
            return normalized_platforms

        # 通用默认值
        limit_default = 50
        include_url_default = False

        if tool_name == "get_latest_news":
            normalized.setdefault("limit", limit_default)
            normalized.setdefault("include_url", include_url_default)
            normalized["platforms"] = _normalize_platforms(normalized.get("platforms"))
        elif tool_name == "get_news_by_date":
            normalized.setdefault("date_query", "今天")
            normalized.setdefault("limit", limit_default)
            normalized.setdefault("include_url", include_url_default)
            normalized["platforms"] = _normalize_platforms(normalized.get("platforms"))
        elif tool_name == "search_news":
            normalized.setdefault("limit", limit_default)
            normalized.setdefault("include_url", include_url_default)
            normalized.setdefault("search_mode", "keyword")
            normalized["platforms"] = _normalize_platforms(normalized.get("platforms"))
        elif tool_name == "get_trending_topics":
            normalized.setdefault("top_n", 10)
            normalized.setdefault("mode", "current")
        elif tool_name == "search_related_news_history":
            preset = normalized.get("time_preset") or "last_week"
            if isinstance(preset, str):
                normalized["time_preset"] = preset.strip().lower()

            for key in ("start_date", "end_date"):
                value = normalized.get(key)
                if isinstance(value, str) and value.strip():
                    try:
                        normalized[key] = _parse_date(value)
                    except ValueError:
                        raise ValueError(f"{key} 需为 YYYY-MM-DD 格式")
            normalized.setdefault("threshold", 0.4)
            normalized.setdefault("limit", limit_default)
        elif tool_name == "analyze_topic_trend":
            normalized.setdefault("analysis_type", "trend")
        elif tool_name == "generate_summary_report":
            normalized.setdefault("report_type", "daily")
        elif tool_name == "find_similar_news":
            normalized.setdefault("limit", 20)
            normalized.setdefault("threshold", 0.55)
        elif tool_name == "analyze_sentiment":
            normalized.setdefault("content", normalized.get("topic"))
        return normalized

    def run_with_external_agent(
        self,
        message: str,
        model_override: Optional[str] = None,
        provider: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        使用外部模型（OpenAI Responses 等）让 AI 自主选择 MCP 工具。
        """
        cfg = self.ai_config or {}
        provider = provider or cfg.get("provider", "openai-compatible")
        if provider not in ("openai", "openai-compatible"):
            raise ValueError(f"暂不支持的 provider: {provider}")
        api_key = cfg.get("api_key")
        api_base = cfg.get("api_base")
        model = model_override or cfg.get("model")
        if not api_key or not api_base or not model:
            raise ValueError("AI配置不完整，请设置 api_base/api_key/model")

        proxy = OpenAIProxy(
            api_base=api_base,
            api_key=api_key,
            model=model,
            tools=self.tool_specs,
            executor=lambda tool_name, arguments: self._execute_tool_for_agent(
                tool_name, arguments, message
            ),
        )
        schema = get_openai_tool_specs()
        agent_prompt = cfg.get(
            "agent_system_prompt",
            cfg.get(
                "system_prompt",
                "You are TrendRadar MCP assistant. "
                "Use available tools to answer user questions with Chinese responses.",
            ),
        )
        current_dt = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        agent_prompt = (
            f"{agent_prompt.rstrip()}\n\n"
            f"当前系统时间：{current_dt}，若用户未指定日期，请结合语境优先选择合适的日期范围。"
        )
        result = proxy.run(message, agent_prompt, schema)
        result.setdefault("model", model)
        result.setdefault("provider", provider)
        return result

    def _execute_tool_for_agent(
        self, tool_name: str, arguments: Dict[str, Any], user_message: Optional[str] = None
    ) -> Any:
        """
        供外部 AI 调用工具时使用，自动应用参数归一化。
        """
        safe_args = dict(arguments or {})
        result = self.run_tool(tool_name, safe_args)
        if tool_name != "generate_summary_report":
            return result

        if not self._should_force_today_summary(user_message or ""):
            return result
        if self._result_has_data(result):
            return result

        fallback_args = self._apply_today_summary_range(safe_args)
        if fallback_args == safe_args:
            return result
        try:
            return self.run_tool(tool_name, fallback_args)
        except Exception:
            LOGGER.exception("热点总结兜底到今天失败")
            return result

    @staticmethod
    def _result_has_data(result: Any) -> bool:
        if not isinstance(result, dict):
            return bool(result)
        stats = result.get("statistics") or {}
        total = stats.get("total_news")
        try:
            total_int = int(total)
        except (TypeError, ValueError):
            total_int = 0
        if total_int > 0:
            return True
        markdown = result.get("markdown_report")
        return bool(markdown)

    @staticmethod
    def _apply_today_summary_range(params: Dict[str, Any]) -> Dict[str, Any]:
        today = datetime.now().strftime("%Y-%m-%d")
        updated = dict(params or {})
        current = updated.get("date_range") or {}
        start = str(current.get("start") or "").strip()
        end = str(current.get("end") or "").strip()
        if start == today and end == today:
            return updated
        updated["date_range"] = {"start": today, "end": today}
        return updated

    @staticmethod
    def _should_force_today_summary(message: str) -> bool:
        """
        判断用户消息是否倾向于“今天/最新”语境。
        """
        text = (message or "").strip()
        if not text:
            return True

        today_hints = ["今天", "今日", "当日", "本日", "现在", "此刻", "最新", "当前"]
        today_hints_en = ["today", "latest", "current", "now"]
        text_lower = text.lower()
        if any(hint in text for hint in today_hints) or any(
            hint in text_lower for hint in today_hints_en
        ):
            return True

        past_keywords = [
            "昨天",
            "前天",
            "明天",
            "上周",
            "下周",
            "上月",
            "下月",
            "去年",
            "前年",
            "明年",
            "过去",
            "历史",
            "往期",
        ]
        weekday_keywords = ["周一", "周二", "周三", "周四", "周五", "周六", "周日", "周天"]
        if any(k in text for k in past_keywords + weekday_keywords):
            return False

        if re.search(r"\d{4}", text_lower):
            return False
        if re.search(r"\d{1,2}\s*(月|日|号)", text):
            return False
        return True

    def analyze_message(
        self,
        message: str,
        params: Optional[Dict[str, Any]] = None,
        tool: Optional[str] = None,
    ) -> Tuple[str, Dict[str, Any]]:
        """
        根据自然语言输入自动选择工具，参考 README-MCP-FAQ 的默认策略：
        - 默认查询今天/最新 50 条，不含 URL
        - 常见意图：热点查询、按日期、趋势、情感、摘要、相似/关联、配置/系统等
        - 支持显式 tool 覆盖
        """
        if not message:
            raise ValueError("message 不能为空")

        if tool:
            return tool, self.run_tool(tool, params or {})

        selected_tool, inferred_params = self._infer_tool_from_message(message)
        final_params = dict(inferred_params)
        if params:
            final_params.update(params)
        return selected_tool, self.run_tool(selected_tool, final_params)

    def build_ai_prompt(
        self, user_message: str, tool_name: str, tool_result: Dict[str, Any]
    ) -> str:
        """根据配置拼装提示词。"""
        cfg = self.ai_config
        template = cfg.get("prompt_template") or "{tool_result}"
        # 控制工具结果长度，避免 token 爆炸
        tool_json = json.dumps(tool_result, ensure_ascii=False, indent=2)
        max_chars = int(cfg.get("max_tool_chars") or 6000)
        if len(tool_json) > max_chars:
            tool_json = tool_json[:max_chars] + "\n...（已截断，详见原始JSON）"
        return template.format(
            user_message=user_message,
            tool_name=tool_name,
            tool_result=tool_json,
        )

    # ============== 辅助方法：意图解析 ==============

    @staticmethod
    def _contains_keywords(text: str, keywords: List[str]) -> bool:
        return any(k in text for k in keywords)

    @staticmethod
    def _is_generic_topic(topic: str) -> bool:
        generic = {"热点", "新闻", "最新", "今日", "今天", "最近", "看看", "看下", "看一看"}
        return topic in generic

    @staticmethod
    def _extract_limit(text: str) -> Optional[int]:
        match = re.search(r"(\d+)\s*条", text)
        if match:
            try:
                return int(match.group(1))
            except ValueError:
                return None
        return None

    @staticmethod
    def _extract_topn(text: str) -> Optional[int]:
        match = re.search(r"top\s*(\d+)", text, re.IGNORECASE)
        if match:
            try:
                return int(match.group(1))
            except ValueError:
                return None
        return None

    @staticmethod
    def _detect_include_url(text: str) -> bool:
        return "链接" in text or "url" in text.lower()

    def _extract_topic(self, text: str) -> Optional[str]:
        text = text.strip()
        if not text:
            return None
        quote_match = re.search(r"[“\"'《](.+?)[”\"'》]", text)
        if quote_match:
            return quote_match.group(1).strip()
        pattern = re.search(r"(?:关于|针对|围绕)(.+?)(?:的|问题|事件|情况|热点|新闻)", text)
        if pattern:
            return pattern.group(1).strip()
        fillers = ["帮我", "请", "麻烦", "看下", "看看", "看一下", "查下", "查询", "搜索", "一下", "今天", "最新",
                   "热点", "新闻", "相关", "有关", "情况", "了解", "告诉我", "想看", "想要", "帮忙", "给我"]
        cleaned = text
        for filler in fillers:
            cleaned = cleaned.replace(filler, " ")
        cleaned = re.sub(r"[，。！？,.、；\s]+", " ", cleaned).strip()
        if cleaned and 1 < len(cleaned) <= 20:
            return cleaned
        return None

    def _fallback_topic(self, text: str) -> str:
        topic = self._extract_topic(text)
        return topic or text.strip()

    def _extract_date_query(self, text: str) -> Optional[str]:
        match = re.search(r"(20\d{2}[年/-]\d{1,2}[月/-]\d{1,2}日?)", text)
        if match:
            return match.group(1)
        keywords = [
            "今天", "今日", "昨天", "昨日", "前天", "大前天", "这周", "本周", "上周",
            "周一", "周二", "周三", "周四", "周五", "周六", "周日", "昨天晚上", "昨天早上"
        ]
        for key in keywords:
            if key in text:
                return key
        rel_match = re.search(r"(\d+)\s*天前", text)
        if rel_match:
            return f"{rel_match.group(1)}天前"
        return None

    def _extract_relative_range(self, text: str) -> Optional[Dict[str, str]]:
        cn_map = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5,
                  "六": 6, "七": 7, "八": 8, "九": 9, "十": 10, "两": 2, "半": 1}

        def to_int(raw: str) -> int:
            if raw.isdigit():
                return int(raw)
            if raw in cn_map:
                return cn_map[raw]
            return 7

        match = re.search(r"(最近|近|过去)([一二三四五六七八九十两半\d]+)(天|日|周|星期|月)", text)
        if match:
            unit = match.group(3)
            val = to_int(match.group(2))
            if unit in ("天", "日"):
                days = max(val, 1)
            elif unit in ("周", "星期"):
                days = max(val, 1) * 7
            else:
                days = max(val, 1) * 30
            end = datetime.now().date()
            start = end - timedelta(days=days - 1)
            return {"start": start.strftime("%Y-%m-%d"), "end": end.strftime("%Y-%m-%d")}
        if any(k in text for k in ["一周", "7天", "七天"]):
            end = datetime.now().date()
            start = end - timedelta(days=6)
            return {"start": start.strftime("%Y-%m-%d"), "end": end.strftime("%Y-%m-%d")}
        return None

    def _detect_platforms(self, text: str) -> Optional[List[str]]:
        hits = []
        lower_text = text.lower()
        for alias, pid in self.platform_aliases.items():
            if not alias or not pid:
                continue
            if self._is_ascii(alias):
                if alias in lower_text:
                    hits.append(pid)
            else:
                if alias in text:
                    hits.append(pid)
        return list(dict.fromkeys(hits)) if hits else None

    @staticmethod
    def _is_ascii(value: str) -> bool:
        try:
            value.encode("ascii")
            return True
        except UnicodeEncodeError:
            return False

    def _should_use_history_search(self, text: str) -> bool:
        history_keywords = ["历史", "过去", "往期", "以前", "此前", "之前"]
        related_keywords = ["相关", "关联", "类似", "相似"]
        return self._contains_keywords(text, history_keywords) and self._contains_keywords(text, related_keywords)

    @staticmethod
    def _determine_trend_mode(text: str) -> str:
        if "生命周期" in text:
            return "lifecycle"
        if "爆火" in text or "飙升" in text:
            return "viral"
        if "预测" in text:
            return "predict"
        return "trend"

    @staticmethod
    def _determine_insight_mode(text: str) -> str:
        if "活跃" in text:
            return "platform_activity"
        if "共现" in text:
            return "keyword_cooccur"
        return "platform_compare"
    def call_ai_summary(
        self, user_message: str, tool_name: str, tool_result: Dict[str, Any]
    ) -> Dict[str, Any]:
        """调用 OpenAI 兼容接口生成总结。"""
        cfg = self.ai_config
        if not cfg or not cfg.get("enable"):
            return {"enabled": False}
        provider = cfg.get("provider", "openai-compatible")
        if provider != "openai-compatible":
            return {
                "enabled": False,
                "error": f"暂未实现 {provider} provider，可在此处扩展实现",
            }

        api_key = cfg.get("api_key")
        api_base = cfg.get("api_base")
        model = cfg.get("model")
        if not api_key or not api_base or not model:
            return {
                "enabled": False,
                "error": "AI配置不完整，请检查 api_key/api_base/model",
            }

        import requests  # 延迟导入，避免未使用时报错

        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }

        system_prompt = cfg.get("system_prompt") or ""
        prompt = self.build_ai_prompt(user_message, tool_name, tool_result)

        payload = {
            "model": model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": prompt},
            ],
            "temperature": float(cfg.get("temperature", 0.2)),
            "top_p": float(cfg.get("top_p", 1.0)),
            "max_tokens": int(cfg.get("max_tokens", 800)),
        }

        try:
            resp = requests.post(
                f"{api_base.rstrip('/')}/chat/completions",
                headers=headers,
                json=payload,
                timeout=30,
            )
            resp.raise_for_status()
            data = resp.json()
            first_choice = data.get("choices", [{}])[0]
            content = (
                first_choice
                .get("message", {})
                .get("content", "")
                .strip()
            )
            return {
                "enabled": True,
                "content": content,
                "model": data.get("model", model),
                "usage": data.get("usage"),
                "finish_reason": first_choice.get("finish_reason"),
            }
        except Exception as exc:
            return {"enabled": True, "error": str(exc)}

    def _infer_tool_from_message(self, message: str) -> Tuple[str, Dict[str, Any]]:
        """
        根据自然语言意图选择合适的 MCP 工具：
        - 优先匹配配置/状态/爬虫等管理请求
        - 其次匹配摘要/趋势/关注词/情感/相似等分析请求
        - 再匹配历史/日期范围/关键词搜索
        - 默认返回最新热点
        """
        normalized = message.strip()
        lower_msg = normalized.lower()

        topic = self._extract_topic(normalized)
        has_topic = bool(topic and not self._is_generic_topic(topic))
        limit_hint = self._extract_limit(normalized)
        include_url_hint = self._detect_include_url(normalized)
        date_query = self._extract_date_query(normalized)
        relative_range = self._extract_relative_range(normalized)
        platforms = self._detect_platforms(normalized)
        top_n_hint = self._extract_topn(normalized)

        params: Dict[str, Any] = {}

        # 1. 配置 / 状态 / 爬虫
        if self._contains_keywords(lower_msg, ["config", "配置", "platform", "平台列表", "权重"]):
            return "get_current_config", {}
        if self._contains_keywords(normalized, ["系统状态", "运行状态", "健康", "最后一次", "历史数据"]):
            return "get_system_status", {}
        if self._contains_keywords(normalized, ["爬取", "抓取", "采集", "触发", "运行爬虫"]):
            return "trigger_crawl", {}

        # 2. 摘要 / 趋势 / 关注词 / 洞察 / 情感 / 相似
        if self._contains_keywords(normalized, ["总结", "摘要", "日报", "周报", "汇总", "报告"]):
            params["report_type"] = "weekly" if "周" in normalized or "week" in lower_msg else "daily"
            if relative_range:
                params["date_range"] = relative_range
            return "generate_summary_report", params

        if self._contains_keywords(normalized, ["关注词", "词频", "高频", "top词"]):
            params["top_n"] = top_n_hint or limit_hint or 10
            params["mode"] = "current"
            return "get_trending_topics", params

        if self._contains_keywords(normalized, ["趋势", "热度", "上升", "生命周期", "爆火", "预测"]):
            params["topic"] = topic or self._fallback_topic(normalized)
            params["analysis_type"] = self._determine_trend_mode(normalized)
            if relative_range:
                params["date_range"] = relative_range
            if platforms:
                params["platforms"] = platforms
            return "analyze_topic_trend", params

        if self._contains_keywords(normalized, ["平台对比", "对比", "活跃度", "共现", "洞察"]):
            params["topic"] = topic
            params["insight_type"] = self._determine_insight_mode(normalized)
            if relative_range:
                params["date_range"] = relative_range
            if platforms:
                params["platforms"] = platforms
            return "analyze_data_insights", params

        if self._contains_keywords(normalized, ["情感", "情绪", "正负面", "舆情", "sentiment"]):
            params["topic"] = topic
            params["content"] = normalized
            if relative_range:
                params["date_range"] = relative_range
            if platforms:
                params["platforms"] = platforms
            return "analyze_sentiment", params

        if self._contains_keywords(normalized, ["相似", "类似", "像不像", "相同", "重复"]):
            params["query"] = topic or self._fallback_topic(normalized)
            if platforms:
                params["platforms"] = platforms
            return "find_similar_news", params

        # 3. 历史相关检索（针对“历史/往期/过去 + 相关/关联”）
        if self._should_use_history_search(normalized):
            params["reference_text"] = topic or self._fallback_topic(normalized)
            if relative_range:
                params["start_date"] = relative_range["start"]
                params["end_date"] = relative_range["end"]
            return "search_related_news_history", params

        # 4. 指定日期查询
        if date_query:
            params["date_query"] = date_query
            if platforms:
                params["platforms"] = platforms
            return "get_news_by_date", params

        # 5. 关键词搜索 / 最近 X 天
        if (relative_range and has_topic) or self._contains_keywords(
            normalized, ["搜索", "查找", "查一下", "找一下", "查询"]
        ):
            params["query"] = topic or self._fallback_topic(normalized)
            if relative_range:
                params["date_range"] = relative_range
            if platforms:
                params["platforms"] = platforms
            if limit_hint:
                params["limit"] = limit_hint
            if include_url_hint:
                params["include_url"] = True
            return "search_news", params

        if has_topic and self._contains_keywords(normalized, ["相关", "关于", "有关"]):
            params["query"] = topic
            if platforms:
                params["platforms"] = platforms
            if limit_hint:
                params["limit"] = limit_hint
            if include_url_hint:
                params["include_url"] = True
            return "search_news", params

        # 6. 默认：返回最新热点
        params["limit"] = limit_hint or 50
        if include_url_hint:
            params["include_url"] = True
        if platforms:
            params["platforms"] = platforms
        return "get_latest_news", params
def create_app(project_root: Optional[str] = None) -> FastAPI:
    """FastAPI 工厂方法，便于单测或 ASGI 容器加载。"""
    router = AnalysisRouter(project_root)

    app = FastAPI(
        title="TrendRadar External API",
        description="通过 HTTP 暴露 MCP 工具，供外部系统调用",
        version=os.environ.get("TRENDRADAR_VERSION", "1.0.0"),
    )

    @app.get("/health", tags=["system"])
    async def health_check() -> Dict[str, Any]:
        root = get_configured_root()
        return {
            "status": "ok",
            "project_root": str(root) if root else None,
            "tools": len(router.tool_specs),
        }

    @app.get("/api/tools", tags=["metadata"])
    async def list_tools() -> Dict[str, Any]:
        return {"tools": router.list_tools()}

    @app.post("/api/tools/run", tags=["invoke"])
    async def run_tool(request: ToolInvocationRequest) -> Dict[str, Any]:
        try:
            result = router.run_tool(request.tool, request.params)
        except KeyError as exc:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)
            ) from exc
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
            ) from exc
        except Exception as exc:
            LOGGER.exception("工具调用失败: %s", request.tool)
            raise HTTPException(status_code=500, detail=str(exc)) from exc

        return {
            "success": True,
            "tool": request.tool,
            "data": result,
            "metadata": request.metadata,
        }

    @app.post("/api/analyze", tags=["invoke"])
    async def analyze_message(request: MessageAnalysisRequest) -> Dict[str, Any]:
        try:
            selected_tool, result = router.analyze_message(
                message=request.message,
                params=request.params,
                tool=request.tool,
            )

            ai_summary = {"enabled": False}
            if router.ai_config.get("enable"):
                ai_summary = await asyncio.to_thread(
                    router.call_ai_summary,
                    request.message,
                    selected_tool,
                    result,
                )
        except KeyError as exc:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)
            ) from exc
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
            ) from exc
        except Exception as exc:
            LOGGER.exception("消息分析失败")
            raise HTTPException(status_code=500, detail=str(exc)) from exc

        return {
            "success": True,
            "tool": selected_tool,
            "data": result,
            "ai_summary": ai_summary,
            "context": {
                "channel": request.channel,
                "user_id": request.user_id,
                "session_id": request.session_id,
            },
        }

    @app.post("/api/ai-proxy", tags=["invoke"])
    async def ai_proxy(request: AIProxyRequest) -> Dict[str, Any]:
        try:
            agent_result = await asyncio.to_thread(
                router.run_with_external_agent,
                request.message,
                request.model,
                request.provider,
            )
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
            ) from exc
        except Exception as exc:
            LOGGER.exception("AI proxy 调用失败")
            raise HTTPException(status_code=500, detail=str(exc)) from exc

        return {
            "success": True,
            "answer": agent_result.get("answer"),
            "steps": agent_result.get("steps"),
            "raw": agent_result.get("raw"),
            "model": agent_result.get("model") or request.model or router.ai_config.get("model"),
            "provider": agent_result.get("provider")
            or request.provider
            or router.ai_config.get("provider"),
            "metadata": request.metadata,
        }

    return app


def run_api_server(
    project_root: Optional[str],
    host: str,
    port: int,
    reload: bool = False,
) -> None:
    """启动 uvicorn。"""
    app = create_app(project_root)
    config = uvicorn.Config(
        app,
        host=host,
        port=port,
        reload=reload,
        log_config=None,
    )
    server = uvicorn.Server(config)
    asyncio.run(server.serve())


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="TrendRadar 外部 HTTP API",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument(
        "--host",
        default="0.0.0.0",
        help="监听地址",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=8080,
        help="监听端口",
    )
    parser.add_argument(
        "--project-root",
        help="可选：明确指定项目根目录，默认自动推断",
    )
    parser.add_argument(
        "--reload",
        action="store_true",
        help="开发模式启用热重载",
    )
    return parser.parse_args()


if __name__ == "__main__":
    args = _parse_args()
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s - %(message)s",
    )
    run_api_server(
        project_root=args.project_root,
        host=args.host,
        port=args.port,
        reload=args.reload,
    )
