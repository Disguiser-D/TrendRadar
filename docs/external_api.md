# TrendRadar 外部 HTTP API 指南

本文档说明如何通过 HTTP 直接使用 TrendRadar 的新闻数据与 AI 分析能力，方便企业微信 / 飞书等机器人或其他系统集成。

## 1. 目标能力
- **统一复用 MCP 工具**：所有查询、检索、分析、系统管理工具都能通过 HTTP 访问。
- **自动分析**：`/api/analyze` 支持关键词路由，自动选择工具，并在需要时调用 OpenAI 兼容模型生成总结。
- **易于扩展**：当前实现 OpenAI 兼容提供商，后续可扩展至更多大模型，只需新增 provider。

## 2. 部署与启动
```bash
uv sync                                   # 安装依赖
uv run python -m mcp_server.api_server \  # 启动 HTTP API
   --host 0.0.0.0 --port 8080
```
可选参数：`--project-root` 指定项目路径；`--reload` 开发模式热重载。

## 3. AI 配置
在 `config/config.yaml` 中新增的 `ai` 段控制自动总结功能：
```yaml
ai:
  enable: true
  provider: "openai-compatible"
  api_base: "https://api.openai.com/v1"
  api_key_env: "AI_API_KEY"  # 环境变量里放真实 key，或直接设置 OPENAI_API_KEY
  model: "gpt-4o-mini"
  temperature: 0.2
  top_p: 1.0
  max_tokens: 800
  max_tool_chars: 6000
  system_prompt: |
    你是 TrendRadar 的资深分析师...
  prompt_template: |
    【用户问题】
    {user_message}
    ...
```
部署时只需在 shell 或 Docker/CI 中注入 `AI_API_KEY`（或 `OPENAI_API_KEY`），无需把密钥写入仓库。若 `enable=false` 或缺少 key，则 `/api/analyze` 仅返回工具原始数据。

## 4. HTTP 接口
| 方法 | 路径 | 说明 |
|------|------|------|
| GET  | `/health`        | 健康检查，返回项目目录与可用工具数 |
| GET  | `/api/tools`     | 列出所有工具、分类、参数说明 |
| POST | `/api/tools/run` | 显式调用指定工具 |
| POST | `/api/analyze`   | 面向 IM 的自动路由 + （可选）AI 总结 |
| POST | `/api/ai-proxy`  | 通过外部模型（OpenAI Responses）让 AI 自主选择工具 |

### 4.1 显式调用示例
```json
POST /api/tools/run
{
  "tool": "get_latest_news",
  "params": {"platforms": ["weibo"], "limit": 20},
  "metadata": {"channel": "feishu", "user": "U123"}
}
```
返回字段：`success`、`tool`、`data`、`metadata`。

### 4.2 自动分析示例
```json
POST /api/analyze
{
  "message": "帮我看下今天AI相关的热点",
  "channel": "wecom",
  "user_id": "wx-001",
  "session_id": "ctx-123"
}
```
响应：
```json
{
  "success": true,
  "tool": "search_news",
  "data": {... 工具原始 JSON ...},
  "ai_summary": {
    "enabled": true,
    "content": "1. 概览...",
    "model": "gpt-4o-mini",
    "usage": {"prompt_tokens": 123, "completion_tokens": 210}
  },
  "context": {"channel": "wecom", "user_id": "wx-001", "session_id": "ctx-123"}
}
```
`ai_summary.enabled=false` 表示未调用大模型（配置关闭或缺少 key）。

### 4.3 AI Proxy（外部模型自动调度 MCP 工具）
- `POST /api/ai-proxy`
```json
{
  "message": "生成今天的热点总结，必要时自己调用工具",
  "provider": "openai-compatible",
  "model": "gpt-4o-mini",
  "metadata": {"channel": "wecom", "user": "wx-001"}
}
```
流程：
1. 接口把统一的工具 Schema 传给 OpenAI Responses API。
2. 模型根据 MCP 工具描述自行 `tool_call`（比如先拉取最新新闻，再生成摘要）。
3. 服务端执行实际工具并把结果返回给模型，直到模型完成回答。
4. 响应包含：
   - `answer`: 模型最终回复
   - `steps`: 每一次工具调用的参数与结果
   - `raw`: Responses API 原始返回，便于调试

这样企业微信/飞书或自有应用无需实现 MCP 协议，也能获得“AI 自助选工具”的体验。当前示例实现了 OpenAI 兼容 Provider，后续可以通过统一的工具元数据为 Claude 等其他模型生成相同的 Schema。

## 5. 路由规则（默认）
`/api/analyze` 的调度逻辑与 README-MCP-FAQ 中的提问指南保持一致：

- **配置/运行/爬虫**：出现 “配置/平台/权重”“系统状态/健康”“爬取/抓取/采集” 等，分别路由到 `get_current_config`、`get_system_status`、`trigger_crawl`。
- **摘要/趋势/关注词/洞察**：出现 “日报/周报/总结/报告” → `generate_summary_report`；“趋势/热度/生命周期/预测” → `analyze_topic_trend`；“关注词/词频/TOP” → `get_trending_topics`；“平台对比/活跃度/共现/洞察” → `analyze_data_insights`。
- **情感/相似**：出现 “情感/情绪/舆情” → `analyze_sentiment`；出现 “相似/类似/重复” → `find_similar_news`。
- **历史/日期**：含 “历史/往期/过去 + 相关/关联” → `search_related_news_history`；出现 “昨天/前天/周一/2025-11-17/3天前” 等日期描述 → `get_news_by_date`。
- **关键词搜索**：出现 “搜索/查找/关于XX”“最近X天/一周 + 主题” → `search_news`，自动生成 `query`、`date_range`、`platforms`、`limit`、`include_url`。
- **默认热点**：其余情况默认为 “给我看看今天/最新的热点”，调用 `get_latest_news` 返回最 50 条，不带 URL（除非对话中明确提出）。

若请求体中显式传入 `tool` 或 `params`，则优先按调用方的设置执行；必要时也可以在 `AnalysisRouter._infer_tool_from_message` 中拓展自定义规则或替换为模型意图解析。

## 6. 企业微信/飞书集成流程
1. 机器人收到 @ 消息，获取文本、用户ID、会话ID。
2. 将消息转发到 `/api/analyze`，携带 `channel/user_id/session_id`，必要时指定 `tool/params`。
3. API 返回原始工具数据和 `ai_summary`，在机器人里渲染文字/卡片回复用户。
4. 建议在上游网关做鉴权（API Token、签名）、限流，并通过环境变量注入密钥。

## 7. 设计提示
- **单例工具**：`get_toolkit` 保证 HTTP API 与 MCP 服务共享数据访问逻辑，避免重复解析 `output/`。
- **AI 扩展**：目前封装 OpenAI 兼容接口；若要支持其他供应商，可在 `AnalysisRouter.call_ai_summary` 中接入新的 provider，并通过配置切换。
- **安全**：切勿把密钥写入仓库；使用环境变量或秘密管理服务。若怀疑泄露，立即旋转密钥并更新部署环境。

## 8. `/api/ai-proxy` 架构概览

```
┌────────────┐   HTTP POST    ┌──────────────────────┐
│  Client /  │ ─────────────> │ FastAPI (create_app) │
│  Bot/App   │  /api/ai-proxy │  ai_proxy endpoint   │
└─────┬──────┘                └─────────┬────────────┘
      │                                     │ run_with_external_agent()
      │                                     ▼
      │                       ┌──────────────────────────────┐
      │                       │ OpenAIProxy                  │
      │                       │ • 拼装 agent_system_prompt   │
      │                       │   （注入当前时间）           │
      │                       │ • 转换 MCP Tool Schema       │
      │                       │ • Responses→Chat fallback    │
      │                       └─────────┬────────────────────┘
      │                                 │ tool_calls/tool_outputs
      │                                 ▼
      │                       ┌──────────────────────────────┐
      │                       │ _execute_tool_for_agent      │
      │                       │ • run_tool() 直接调用 Runner │
      │                       │ • generate_summary_report     │
      │                       │   空结果→兜底为当天           │
      │                       └─────────┬────────────────────┘
      │                                 │
      ▼                                 ▼
  JSON 响应 <─────────────── steps / raw / answer
```

### 核心技术细节（更细化）
- **单例工具复用**：`get_toolkit()` 会把 `tools/*.py` 中的各类工具实例化并写入内存单例 `_tools_instances`，MCP Server 与 HTTP API 都拿同一份实例，避免重复解析 `output/` 或重新建索引。
- **工具元数据转换**：`tool_registry.build_tool_specs()` 绑定 runner；`get_openai_tool_specs()` 将统一元数据转成 OpenAI `tools` 数组（name/description/parameters），供 LLM 在 `tool_call` 阶段使用。
- **提示词动态注入时间**：`run_with_external_agent()` 在系统提示词末尾追加“当前系统时间：YYYY-MM-DD HH:MM:SS…”并提示“若未指定日期请结合语境择期”，同时把用户原始 message 一起传入，减少模型默认到老日期的概率。
- **Responses→ChatCompletions 降级流程**：
  1) 先 `POST /responses` 携带 tools schema；  
  2) 如果返回包含 `required_action.submit_tool_outputs`，按要求提交；  
  3) 若供应商报 404/Invalid URL（不支持 responses），自动记录 warning 并改用 `/chat/completions`；  
  4) 在 Chat 模式下由服务器循环解析 `tool_calls`，执行 runner 后把结果作为 `tool` 消息继续反馈给模型，直至模型产出最终回答。
- **日期兜底（generate_summary_report）**：
  - 首先尊重模型传入的 `date_range`；  
  - 若用户语境属于“今天/最新/当前”且模型执行结果为空，再自动覆盖 `date_range={start=end=今天}` 重试，保证“今日热点总结”不空；  
  - 如果用户语境明确是“昨天/上周/历史”，则不触发兜底，直接把“目标日期无数据”反馈给调用方。
- **完整可追溯性**：返回体里 `steps` 记录了每次工具调用的参数与输出；`raw` 保留底层 Responses/Completions 的原始 JSON，便于问题排查或在客户端二次渲染。

## 9. MCP 与 HTTP 效果一致性
- **数据层一致**：MCP Server (`mcp_server/server.py`) 与 HTTP API (`mcp_server/api_server.py`) 共用 `tools/*` 的 Runner，所有统计结果（如 `generate_summary_report` 的 `statistics.total_news`）在两条路径上完全一致。
- **表现层差异**：MCP 客户端直接拿到工具原始 JSON；`/api/ai-proxy` 在此基础上由 LLM 自动串联工具并生成自然语言回答。若只关注“数字/数据质量”，两个接口无差别；若关注“文本表达”，AI Proxy 多了一层模型输出。

> 因此，只要在 `tool_registry.py` 注册了新的工具，无论是 MCP 传输（fastmcp 3333 端口）还是 `/api/*` HTTP 接口，都能立即复用它们。
