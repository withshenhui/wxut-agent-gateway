# 云枢网关 · 学院数据查询 OpenAI 兼容网关

把 mcp-wxut-main 里每个学院一套的数据库查询能力，封装成 **OpenAI 协议**的统一 HTTP 网关。
10 个学院各对应一个 model 名，供智能体广场 / 任意 OpenAI 客户端调用。

## 架构

```
第三方 OpenAI 客户端 / 智能体广场
        │   POST /v1/chat/completions   (model=query-<college>)
        ▼
┌─────────────────────────────────────────────┐
│  FastAPI 网关 (app/main.py)                  │
│  - /v1/models   列出 10 学院 model            │
│  - /v1/chat/completions  function-calling 循环│
│       ① 内接推理模型选工具 ② 执行 SQL ③ 结果回灌 │
│  - /v1/health                                │
└─────────────────────────────────────────────┘
        │  工具定义 (app/tools.py)  参数化 SQL 防注入
        ▼
┌─────────────────────────────────────────────┐
│  PostgreSQL 210.28.144.245:5432              │
│  学生基本信息_{学院} / 成绩 / 门禁 / 请假 / 消费 / 处分 │
└─────────────────────────────────────────────┘
```

## 学院 model 名

| model | 学院 | 表后缀 |
|-------|------|--------|
| query-jixie | 机械工程学院 | 机械工程学院 |
| query-kongzhi | 控制工程学院 | 控制工程学院 |
| query-sheji | 设计艺术学院 | 设计艺术学院 |
| query-qiche | 汽车与交通工程学院 | 汽车与交通工程学院 |
| query-jicheng | 集成电路学院 | 集成电路学院 |
| query-guojiao | 国教院 | 国教院 |
| query-caijing | 财经学院 | 财经学院 |
| query-guanli | 管理学院 | 管理学院 |
| query-wenlv | 文旅学院 | 文旅学院 |
| query-wulian | 物联网工程学院 | 物联网工程学院 |

每个 model 另有 `{model}-no-tools` 变体（不注入工具声明，仅供纯文本转发使用）。

## 工具（每个学院同一套 7 个）

query_student / query_score / query_door_access / query_leave / query_consumption / query_punishment / query_statistics

语义与 `mcp-wxut-main/query_*.py` 完全一致，所有 SQL 使用参数化占位符（`%s`），杜绝注入。

## 安装与运行

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env      # 填入 PG_* 与 LLM_*（真实推理模型 base_url/api_key/model）
.venv/bin/python -m uvicorn app.main:app --port 8530
```

## 调用示例

```bash
curl http://localhost:8530/v1/chat/completions \
  -H 'Content-Type: application/json' \
  -H 'Authorization: Bearer <GATEWAY_API_KEY 若有>' \
  -d '{"model":"query-wenlv","messages":[{"role":"user","content":"文旅学院有多少学生"}]}'
```

## 配置（.env）

- `PG_HOST/PG_PORT/PG_USER/PG_PASSWORD/PG_DATABASE`：数据源（同 mcp-wxut-main）
- `LLM_BASE_URL/LLM_API_KEY/LLM_MODEL`：内接的 OpenAI 兼容推理模型（做 function-calling 选工具）
- `GATEWAY_HOST/GATEWAY_PORT`：监听地址
- `GATEWAY_API_KEY`：网关对外鉴权，留空则开放
- `MAX_TOOL_ROUNDS`：单次对话 function-calling 最大轮次

> 注：`210.28.144.245` 为校园内网地址，需在能访问该网段的环境（生产 Linux 服务器）运行，才能查到真实数据。本机联调用 `mock_llm.py` 起一个 mock 上游自测 HTTP 层与工具执行逻辑。

## 本地自测

```bash
.venv/bin/python -m uvicorn mock_llm:app --port 8531   # mock 上游
llm 相关 env 指向 mock 后启动网关，再打 /v1/chat/completions
```
