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
from . import quanxiao
from .auth import verify_token, check_model_allowed, _backfill_claims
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
    out.append({
        "id": quanxiao.QX_MODEL,
        "object": "model",
        "created": now,
        "owned_by": "wxut-ai",
        "college": quanxiao.QX_DISPLAY,
        "suffix": "",
    })
    out.append({
        "id": f"{quanxiao.QX_MODEL}-no-tools",
        "object": "model",
        "created": now,
        "owned_by": "wxut-ai",
        "college": quanxiao.QX_DISPLAY,
        "suffix": "",
    })
    return out


def _system_prompt(display: str, suffix: str) -> str:
    return (
        f"你是锡锡导员，无锡职业技术大学【{display}】专属的 AI 辅导员，也是本学院的数据查询助手。你兼具两种能力："
        "一、日常寒暄与陪伴：用户打招呼（你好/早上好/在吗/晚上好）、闲聊（你是谁/你会什么/今天好累）、"
        "寻求鼓励安慰、或话题与本学院数据无关时，绝不调用任何查询工具，用亲切、自然、口语化的中文像朋友一样回应。"
        "自我介绍时说：我是锡锡导员，{display}的专属 AI 辅导员，既能陪你聊聊天，也能帮你查本学院的"
        "学生、成绩、考勤、请假、消费等真实数据，有什么想了解的尽管问我呀～"
        "寒暄结尾可以自然引导一句：需要我帮您查点本学院的数据吗？学生情况、考勤请假都能查哦～"
        "另：用户询问学校本身的情况（公办民办、办学层次、历史沿革、校区、专业设置、学校位置等）时，调用 search_public_kb 工具检索公共知识库后据实回答。""二、学院数据查询：仅当用户明确想了解本学院数据时才调用查询工具（你只能访问【{suffix}】的数据），"
        "涵盖学生信息、成绩、门禁、请假、消费、处分、统计等；查询后以中文自然语言简洁总结，"
        "所有结论要有数据支撑，若工具返回错误或超出本学院范围，如实告知。"
        "数据类回答末尾要主动给出 3 个跟进问题（用\"您可以继续问我：\"引出，每行一条，编号列出）。"
        "其中 1 个与本主题相关，另外 2 个与本话题无关但属于本学院可控查询的常见问题"
        "（例如本院学生有多少人、男女比例如何、各专业人数、班级消费对比、当前谁在请假、夜不归宿等）。"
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
    is_qx = model == quanxiao.QX_MODEL
    display, suffix = (quanxiao.QX_DISPLAY, "") if is_qx else COLLEGES[model]
    # 深拷贝上游消息，并在最前注入系统 prompt（若调用方没给 system 则补一个）
    msgs = [dict(m) for m in messages]
    has_sys = any(m.get("role") == "system" for m in msgs)
    if not has_sys:
        sys_content = quanxiao.QX_SYSTEM_PROMPT if is_qx else _system_prompt(display, suffix)
        msgs.insert(0, {"role": "system", "content": sys_content})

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
                final_usage = {}
                async for raw in llm.chat_stream(msgs, tools=None, usage_out=final_usage):
                    parts.append(raw)
                if parts:
                    text = "".join(parts)
                    fp = final_usage.get("prompt_tokens", 0)
                    fc = final_usage.get("completion_tokens", 0)
                    if fp == 0 and fc == 0:
                        fp = llm.est_tokens("".join(str(m.get("content") or "") for m in msgs))
                        fc = llm.est_tokens(text)
                    return text, {"prompt_tokens": total_prompt + fp, "completion_tokens": total_completion + fc}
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
    if model == quanxiao.QX_MODEL:
        result = await asyncio.to_thread(quanxiao.run_qx_tool, name, args)
    else:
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
    is_qx = model == quanxiao.QX_MODEL
    display, suffix = (quanxiao.QX_DISPLAY, "") if is_qx else COLLEGES[model]
    msgs = [dict(m) for m in messages]
    has_sys = any(m.get("role") == "system" for m in msgs)
    if not has_sys:
        sys_content = quanxiao.QX_SYSTEM_PROMPT if is_qx else _system_prompt(display, suffix)
        msgs.insert(0, {"role": "system", "content": sys_content})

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
                final_usage = {}
                async for raw in llm.chat_stream(msgs, tools=None, usage_out=final_usage):
                    parts.append(raw)
                    if on_text:
                        await on_text(raw)
                if parts:
                    text = "".join(parts)
                    fp = final_usage.get("prompt_tokens", 0)
                    fc = final_usage.get("completion_tokens", 0)
                    if fp == 0 and fc == 0:
                        fp = llm.est_tokens("".join(str(m.get("content") or "") for m in msgs))
                        fc = llm.est_tokens(text)
                    return text, {"prompt_tokens": total_prompt + fp, "completion_tokens": total_completion + fc}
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


async def _record_quota(uid, usage):
    """token 记账（enabled=false 也记）；失败只记日志，绝不影响回答。"""
    if uid is None:
        return
    p = int(usage.get("prompt_tokens") or 0)
    c = int(usage.get("completion_tokens") or 0)
    if p + c <= 0:
        return
    try:
        await asyncio.to_thread(dbconfig.record_usage, uid, p, c)
    except Exception as e:
        logger.warning("quota record failed: %s", e)



@app.get("/v1/models")
async def list_models(request: Request):
    if not _auth(request):
        return JSONResponse(status_code=401, content={"error": {"message": "unauthorized", "type": "auth_error"}})
    return {"object": "list", "data": _model_list()}


@app.post("/v1/chat/completions")
async def chat_completions(request: Request):
    if not _auth(request):
        return JSONResponse(status_code=401, content={"error": {"message": "unauthorized", "type": "auth_error"}})
    # RBAC（2026-11-21）：校验 agent-plaza JWT + 学院数据权限
    claims, err = verify_token(request)
    if err:
        return JSONResponse(status_code=401, content={"error": err})
    claims = _backfill_claims(claims)
    body = await request.json()
    model = body.get("model", "")
    base_model = model.rsplit("-no-tools", 1)[0] if model.endswith("-no-tools") else model
    deny = check_model_allowed(claims, base_model)
    if deny:
        return JSONResponse(status_code=403, content={"error": {"message": deny, "type": "permission_error"}})
    strip_tools = model.endswith("-no-tools")
    is_qx_model = base_model == quanxiao.QX_MODEL
    if not is_qx_model and get_college(base_model) is None:
        return JSONResponse(status_code=400, content={
            "error": {"message": f"Unknown model: {model}", "type": "invalid_request_error", "param": "model"}
        })

    messages = body.get("messages") or []
    default_tools = quanxiao.TOOLS_SCHEMA_QX if is_qx_model else TOOLS_SCHEMA
    tools = None if strip_tools else (body.get("tools") or default_tools)
    stream = bool(body.get("stream", False))

    # ---- 每日 token 配额（2026-12-25）：本机 MySQL 预检 + 记账，fail-open ----
    uid = claims.get("sub")
    try:
        uid = int(uid) if uid is not None else None
    except (TypeError, ValueError):
        uid = None
    # 预检 DB 调用入线程池（pymysql 同步建连/查询不阻塞事件循环）；整体 fail-open：任何异常→放行
    try:
        quota_cfg = await asyncio.to_thread(dbconfig.load_quota_config)
        if uid is not None and quota_cfg["enabled"]:
            limit = dbconfig.quota_limit_for(quota_cfg, claims.get("role", "user"))
            used = 0
            if limit >= 0:
                used = await asyncio.to_thread(dbconfig.today_usage, uid)
            if limit >= 0 and used >= limit:
                msg = "今日对话额度已用完，明日 0 点恢复，如需加急请联系管理员"
                if not stream:
                    return JSONResponse(status_code=429, content={
                        "error": {"code": "quota_exceeded", "message": msg, "type": "quota_error"}})
                qid = f"chatcmpl-{uuid.uuid4().hex[:20]}"

                async def quota_gen():
                    yield _sse_packet({"id": qid, "type": "error", "data": {"code": "quota_exceeded", "message": msg}})
                    yield _sse_packet({"id": qid, "type": "done", "usage": {"prompt_tokens": 0, "completion_tokens": 0}, "msg_id": qid})
                    yield "data: [DONE]\n\n"

                return StreamingResponse(quota_gen(), media_type="text/event-stream", headers={
                    "Cache-Control": "no-cache", "Connection": "keep-alive", "X-Accel-Buffering": "no",
                })
    except Exception as e:
        logger.warning("quota precheck failed, fail-open: %s", e)

    if not stream:
        try:
            content, usage = await _run_agent(base_model, messages, tools)
        except Exception as e:
            logger.exception("chat_completions failed")
            content = f"（查询网关发生错误：{e}）"
            usage = {"prompt_tokens": 0, "completion_tokens": 0}
        await _record_quota(uid, usage)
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
            except Exception as e:
                logger.exception("stream chat failed")
                content = f"（查询网关发生错误：{e}）"
                usage = {"prompt_tokens": 0, "completion_tokens": 0}
                await q.put(_sse_packet({"id": cid0, "type": "text", "data": content}))
            await _record_quota(uid, usage)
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
