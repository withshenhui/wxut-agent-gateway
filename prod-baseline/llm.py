"""上游 OpenAI 兼容推理模型客户端（做 function-calling 选工具）。

调用配置里的 LLM_BASE_URL / LLM_API_KEY / LLM_MODEL，按标准 OpenAI 协议
发起 chat completions；支持 tools 声明与 tool_choice，模型返回函数调用后，
由网关执行并在下一轮把结果回灌，直到模型给出最终回答。
"""
import json
import time
import os

import httpx

from . import dbconfig

BASE_URL = os.environ.get("LLM_BASE_URL", "").rstrip("/")
API_KEY = os.environ.get("LLM_API_KEY", "")
MODEL = os.environ.get("LLM_MODEL", "")

_cached = None
_cached_at = 0.0


def _cfg():
    """获取 LLM 配置（.env > MySQL sys_config），带缓存。"""
    global _cached, _cached_at
    if _cached is None or (time.time() - _cached_at) > 60:
        _cached = dbconfig.load_llm_config()
        _cached_at = time.time()
    return _cached


def reset_cache():
    global _cached
    _cached = None


def est_tokens(s):
    """上游不回 usage 时的兜底估算：字符数 × 1.2（与后端/前端 ctxLimit 同口径）。"""
    return round(len(s or "") * 1.2)


async def chat(messages, tools=None, tool_choice="auto"):
    """向模型发起一次 chat，返回 (role, content)。流式工具调用未启用。"""
    cfg = _cfg()
    base_url = cfg["base_url"] or BASE_URL
    api_key = cfg["api_key"] or API_KEY
    model = cfg["model"] or MODEL
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    body = {"model": model, "messages": messages}
    if tools:
        body["tools"] = tools
        body["tool_choice"] = tool_choice
    async with httpx.AsyncClient(timeout=180) as client:
        resp = await client.post(f"{base_url}/chat/completions", headers=headers, json=body)
        resp.raise_for_status()
        data = resp.json()
    choice = data["choices"][0]["message"]
    return data, choice


async def _chat_stream_once(messages, tools, tool_choice, usage_out=None):
    """单次上游流式 chat，产出最终回答文本（生成器）。"""
    cfg = _cfg()
    base_url = cfg["base_url"] or BASE_URL
    api_key = cfg["api_key"] or API_KEY
    model = cfg["model"] or MODEL
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    body = {"model": model, "messages": messages, "stream": True}
    body["stream_options"] = {"include_usage": True}
    if tools:
        body["tools"] = tools
        body["tool_choice"] = tool_choice
    # 更短的读取超时，避免上游断连时长时间挂起
    timeout = httpx.Timeout(connect=10, read=60, write=30, pool=10)
    async with httpx.AsyncClient(timeout=timeout) as client:
        async with client.stream("POST", f"{base_url}/chat/completions", headers=headers, json=body) as resp:
            resp.raise_for_status()
            async for line in resp.aiter_lines():
                if not line.startswith("data:"):
                    continue
                payload = line[5:].strip()
                if not payload or payload == "[DONE]":
                    continue
                try:
                    evt = json.loads(payload)
                except json.JSONDecodeError:
                    continue
                u = evt.get("usage")
                if u and usage_out is not None:
                    usage_out["prompt_tokens"] = int(u.get("prompt_tokens") or 0)
                    usage_out["completion_tokens"] = int(u.get("completion_tokens") or 0)
                choices = evt.get("choices") or []
                if not choices:
                    continue
                delta = choices[0].get("delta", {}) or {}
                content = delta.get("content")
                if content:
                    yield content


async def chat_stream(messages, tools=None, tool_choice="auto", usage_out=None):
    """向模型发起流式 chat，逐 token 产出最终回答文本（生成器）。

    仅用于最终回答轮。若模型返回 tool_calls（带工具场景理论不会走到这里），
    仍会整条完整消费并在迭代到该轮时一并产出。上游偶发断连时自动重试一次，
    保证前端总能收到内容而非空白。
    """
    try:
        async for chunk in _chat_stream_once(messages, tools, tool_choice, usage_out=usage_out):
            yield chunk
    except Exception:
        # 首次中断：重试一次（新连接），仍失败则向上抛，由调用方转成错误提示
        async for chunk in _chat_stream_once(messages, tools, tool_choice, usage_out=usage_out):
            yield chunk
