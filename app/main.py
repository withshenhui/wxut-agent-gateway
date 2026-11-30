# -*- coding: utf-8 -*-
"""云枢网关 —— OpenAI 兼容的统一查询入口。

对智能体广场/第三方 OpenAI 客户端暴露标准 /v1/chat/completions 与 /v1/models。
model 名路由到对应学院，网关内做 function-calling：模型选工具 -> 执行查询 ->
结果回灌 -> 返回最终自然语言回答。
"""
import json
import os
import uuid
import time
import asyncio
import logging
from contextlib import asynccontextmanager

import uvicorn
from dotenv import load_dotenv
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse

from . import llm
from . import dbconfig
from .colleges import COLLEGES, get_college
from .tools import TOOLS_SCHEMA, run_tool

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
logger = logging.getLogger("gateway")

load_dotenv()

APP_NAME = os.environ.get("APP_NAME", "云枢AI中台 · 学院数据查询网关")
MAX_ROUNDS = int(os.environ.get("MAX_TOOL_ROUNDS", 5))
GATEWAY_API_KEY = os.environ.get("GATEWAY_API_KEY", "")

app = FastAPI(title=APP_NAME, version="1.0.0")

# 允许智能体广场前端跨域调用
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


def _auth(request: Request) -> bool:
    if not GATEWAY_API_KEY:
        return True
    auth = request.headers.get("Authorization", "")
    return auth == f"Bearer {GATEWAY_API_KEY}"


def _model_list():
    ids = list(COLLEGES.keys())
    now = int(time.time())
    out = []
    for mid in ids:
        display, suffix = COLLEGES[mid]
        out.append({
            "id": mid,
            "object": "model",
            "created": now,
            "owned_by": "wxut-ai",
            "college": display,
            "suffix": suffix,
        })
        out.append({
            "id": f"{mid}-no-tools",
            "object": "model",
            "created": now,
            "owned_by": "wxut-ai",
            "college": display,
            "suffix": suffix,
        })
    return out


def _system_prompt(display: str, suffix: str) -> str:
    return (
        f"你是【{display}】的锡锡导员，通过 MCP 查询工具实时查询本学院数据。你只能访问【{suffix}】的数据，"
        "通过可用的查询工具回答用户关于学生信息、成绩、门禁、请假、消费、处分、统计等问题的需求。"
        "优先调用最合适的工具获取真实数据，再以中文自然语言简洁总结。若工具返回错误，如实告知。"
        "回答末尾要主动给出 3 个跟进问题（用\"您可以继续问我：\"引出，每行一条，编号列出）。"
        "其中 1 个与本主题相关，另外 2 个与当前话题无关但属于本学院可控查询的常见问题"
        "（例如学生达多少人、男女比例如何、各专业人数、班级消费对比、当前谁在请假、夜不归宿等）。"
        "跟进问题务必以查询人的口吻来写（例如\"各专业分别有多少学生？\"\"男女生比例是多少？\"），"
        "不要用助手视角的措辞（如\"需要我为您…\"\"是否要我…\"）。"
        "每个跟进问题都必须是仅凭一次查询即可回答的完整问句，禁止使用\"XXXX\"\"某某\"等占位符"
        "（例如不要写\"请帮我查询学号为 XXX 的成绩\"，而应写成\"成绩不及格率最高的专业是哪个？\"）。"
        "引导用户进一步查询，不要以总结收尾。"
    )


async def _run_agent(model: str, messages, tools=None, on_tool=None):
    """function-calling 主循环：模型 <-> 工具执行，直到最终回答。返回 (assistant_text, usage)。

    on_tool: 可选异步回调 on_tool(name, message)，用于流式推送工具执行进度。
    """
    display, suffix = COLLEGES[model]
    # 深拷贝上游消息，并在最前注入系统 prompt（若调用方没给 system 则补一个）
    msgs = [dict(m) for m in messages]
    has_sys = any(m.get("role") == "system" for m in msgs)
    if not has_sys:
        msgs.insert(0, {"role": "system", "content": _system_prompt(display, suffix)})

    total_prompt = total_completion = 0
    if on_tool:
        await on_tool("thinking", "正在解析问题并选择查询工具…")
    for round_idx in range(MAX_ROUNDS):
        data, choice = await llm.chat(msgs, tools=tools)
        total_prompt += data.get("usage", {}).get("prompt_tokens", 0)
        total_completion += data.get("usage", {}).get("completion_tokens", 0)

        tc = choice.get("tool_calls")
        if not tc:
            # 最终回答轮：流式收集全文（对外非流式返回，无逐 token 回调）；上游偶发空流时重试一次
            for _ in range(2):
                parts = []
                async for raw in llm.chat_stream(msgs, tools=None):
                    parts.append(raw)
                if parts:
                    return "".join(parts), {"prompt_tokens": total_prompt, "completion_tokens": total_completion}
            fallback = "（本次查询模型未返回内容，请重试一次）"
            return fallback, {"prompt_tokens": total_prompt, "completion_tokens": total_completion}

        msgs.append(choice)
        tool_results = await _exec_tool_calls(model, suffix, tc, on_tool=on_tool)
        for call_id, name, args, result in tool_results:
            msgs.append({
                "role": "tool",
                "tool_call_id": call_id,
                "content": json.dumps(result, ensure_ascii=False, default=str),
            })
            logger.info("[%s] tool=%s args=%s -> count=%s", model, name, args,
                        result.get("count") if isinstance(result, dict) else "?")

    return "查询达到最大轮次，未能生成最终回答。", {"prompt_tokens": total_prompt, "completion_tokens": total_completion}


async def _exec_tool_call(model, suffix, call, on_tool=None):
    """执行单个工具调用（在独立线程运行同步 run_tool，避免阻塞事件循环）。"""
    fn = call["function"]
    name = fn["name"]
    try:
        args = json.loads(fn.get("arguments") or "{}")
    except json.JSONDecodeError:
        args = {}
    if on_tool:
        await on_tool(name, f"正在查询数据库（MCP 工具：{name}）…")
    result = await asyncio.to_thread(run_tool, name, suffix, args)
    return call["id"], name, args, result


async def _exec_tool_calls(model, suffix, tc, on_tool=None):
    """一轮内多个 tool_calls 并行执行，返回 [(call_id, name, args, result), ...]。"""
    return await asyncio.gather(*(_exec_tool_call(model, suffix, c, on_tool=on_tool) for c in tc))


async def _run_agent_stream(model: str, messages, tools=None, on_tool=None, on_text=None):
    """function-calling 主循环，最终回答通过上游流式逐 token 产出。

    on_text: 异步回调 async on_text(chunk: str) —— 每拿到一个上游 token 就调用一次。
    返回 (assistant_text, usage)；assistant_text 用于在意外片段下兜底 / 记录。
    工具轮（含 tool_calls 消息）仍走非流式 llm.chat()——工具调用本身就是一条完整 JSON。
    """
    display, suffix = COLLEGES[model]
    msgs = [dict(m) for m in messages]
    has_sys = any(m.get("role") == "system" for m in msgs)
    if not has_sys:
        msgs.insert(0, {"role": "system", "content": _system_prompt(display, suffix)})

    total_prompt = total_completion = 0
    if on_tool:
        await on_tool("thinking", "正在解析问题并选择查询工具…")
    for round_idx in range(MAX_ROUNDS):
        data, choice = await llm.chat(msgs, tools=tools)
        total_prompt += data.get("usage", {}).get("prompt_tokens", 0)
        total_completion += data.get("usage", {}).get("completion_tokens", 0)

        tc = choice.get("tool_calls")
        if not tc:
            # 最终回答轮：真流式逐 token 转发；上游偶发空流时重试一次，仍空则给前端可见提示
            for _ in range(2):
                parts = []
                async for raw in llm.chat_stream(msgs, tools=None):
                    parts.append(raw)
                    if on_text:
                        await on_text(raw)
                if parts:
                    return "".join(parts), {"prompt_tokens": total_prompt, "completion_tokens": total_completion}
            fallback = "（本次查询模型未返回内容，请重试一次）"
            if on_text:
                await on_text(fallback)
            return fallback, {"prompt_tokens": total_prompt, "completion_tokens": total_completion}

        msgs.append(choice)
        tool_results = await _exec_tool_calls(model, suffix, tc, on_tool=on_tool)
        for call_id, name, args, result in tool_results:
            msgs.append({
                "role": "tool",
                "tool_call_id": call_id,
                "content": json.dumps(result, ensure_ascii=False, default=str),
            })
            logger.info("[%s] tool=%s args=%s -> count=%s", model, name, args,
                        result.get("count") if isinstance(result, dict) else "?")

    return "查询达到最大轮次，未能生成最终回答。", {"prompt_tokens": total_prompt, "completion_tokens": total_completion}


def _sse_packet(data: dict) -> str:
    """把数据包编码成一条 SSE data 行。"""
    return f"data: {json.dumps(data, ensure_ascii=False, default=str)}\n\n"



@app.get("/v1/models")
async def list_models(request: Request):
    if not _auth(request):
        return JSONResponse(status_code=401, content={"error": {"message": "unauthorized", "type": "auth_error"}})
    return {"object": "list", "data": _model_list()}


@app.post("/v1/chat/completions")
async def chat_completions(request: Request):
    if not _auth(request):
        return JSONResponse(status_code=401, content={"error": {"message": "unauthorized", "type": "auth_error"}})
    body = await request.json()
    model = body.get("model", "")
    base_model = model.rsplit("-no-tools", 1)[0] if model.endswith("-no-tools") else model
    strip_tools = model.endswith("-no-tools")
    if get_college(base_model) is None:
        return JSONResponse(status_code=400, content={
            "error": {"message": f"Unknown model: {model}", "type": "invalid_request_error", "param": "model"}
        })

    messages = body.get("messages") or []
    tools = None if strip_tools else (body.get("tools") or TOOLS_SCHEMA)
    stream = bool(body.get("stream", False))

    if not stream:
        try:
            content, usage = await _run_agent(base_model, messages, tools)
        except llm.ContextExceededError as e:
            # 上下文超长：不返回上游 400 原文，给结构化业务错误 + 友好文案
            return JSONResponse(status_code=400, content={
                "error": {"message": e.message, "type": "invalid_request_error",
                          "code": llm.CONTEXT_EXCEEDED_CODE}
            })
        except Exception as e:
            logger.exception("chat_completions failed")
            content = f"（查询网关发生错误：{e}）"
            usage = {"prompt_tokens": 0, "completion_tokens": 0}
        return {
            "id": f"chatcmpl-{uuid.uuid4().hex[:20]}",
            "object": "chat.completion",
            "created": int(time.time()),
            "model": model,
            "choices": [{"index": 0, "message": {"role": "assistant", "content": content}, "finish_reason": "stop"}],
            "usage": usage,
        }

    # ---- 流式：SSE 逐块推送最终回答（并带工具进度事件） ----
    q: asyncio.Queue = asyncio.Queue()

    async def on_tool(name, message):
        # 工具执行进度，立刻推给前端
        await q.put(_sse_packet({"id": cid0, "type": "tool", "data": {"name": name, "message": message}}))

    cid0 = f"chatcmpl-{uuid.uuid4().hex[:20]}"
    created = int(time.time())

    async def event_gen():
        async def run():
            try:
                async def on_text(chunk):
                    await q.put(_sse_packet({"id": cid0, "type": "text", "data": chunk}))
                content, usage = await _run_agent_stream(base_model, messages, tools, on_tool=on_tool, on_text=on_text)
            except llm.ContextExceededError as e:
                # 上下文超长：发结构化 error 事件（前端渲染友好提示卡），不发 400 原文
                logger.warning("[%s] context exceeded: %s", base_model, e.message)
                await q.put(_sse_packet({"id": cid0, "type": "error",
                                         "code": llm.CONTEXT_EXCEEDED_CODE, "message": e.message,
                                         "data": {"code": llm.CONTEXT_EXCEEDED_CODE, "message": e.message}}))
                content = ""
                usage = {"prompt_tokens": 0, "completion_tokens": 0}
            except Exception as e:
                logger.exception("stream chat failed")
                content = f"（查询网关发生错误：{e}）"
                usage = {"prompt_tokens": 0, "completion_tokens": 0}
                await q.put(_sse_packet({"id": cid0, "type": "text", "data": content}))
            await q.put(_sse_packet({"id": cid0, "type": "done", "usage": usage, "msg_id": cid0}))
            await q.put("data: [DONE]\n\n")
            await q.put(None)  # 结束信号

        task = asyncio.create_task(run())
        try:
            while True:
                item = await q.get()
                if item is None:
                    break
                yield item
        finally:
            task.cancel() if not task.done() else None

    return StreamingResponse(
        event_gen(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@app.get("/v1/health")
async def health():
    return {"status": "ok", "colleges": len(COLLEGES)}


@app.get("/v1/admin/llm-config")
async def get_llm_config(request: Request):
    """返回当前生效的 LLM 配置（api_key 打码）。"""
    if not _auth(request):
        return JSONResponse(status_code=401, content={"error": {"message": "unauthorized", "type": "auth_error"}})
    cfg = llm._cfg()
    key = cfg.get("api_key", "")
    masked = (key[:4] + "****" + key[-4:]) if len(key) > 8 else "****"
    return {"base_url": cfg.get("base_url", ""), "api_key": masked, "model": cfg.get("model", "")}


@app.post("/v1/admin/llm-config")
async def set_llm_config(request: Request):
    """在线更新当前生效的 LLM 配置并立即生效（无需重启网关）。"""
    if not _auth(request):
        return JSONResponse(status_code=401, content={"error": {"message": "unauthorized", "type": "auth_error"}})
    body = await request.json()
    base_url = (body.get("base_url") or "").strip()
    api_key = (body.get("api_key") or "").strip()
    model = (body.get("model") or "").strip()
    if not base_url or not api_key or not model:
        return JSONResponse(status_code=400, content={"error": {"message": "base_url/api_key/model 均必填", "type": "invalid_request_error"}})
    try:
        dbconfig.save_llm_config(base_url, api_key, model)
    except Exception as e:
        logger.exception("save_llm_config failed")
        return JSONResponse(status_code=500, content={"error": {"message": f"保存配置失败：{e}", "type": "server_error"}})
    llm.reset_cache()  # 在线生效：清缓存后下次请求重读
    cfg = llm._cfg()
    return {"success": True, "base_url": cfg["base_url"], "model": cfg["model"]}


if __name__ == "__main__":
    uvicorn.run("app.main:app", host=os.environ.get("GATEWAY_HOST", "0.0.0.0"), port=int(os.environ.get("GATEWAY_PORT", 8530)))
