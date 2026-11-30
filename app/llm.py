"""上游 OpenAI 兼容推理模型客户端（做 function-calling 选工具）。

调用配置里的 LLM_BASE_URL / LLM_API_KEY / LLM_MODEL，按标准 OpenAI 协议
发起 chat completions；支持 tools 声明与 tool_choice，模型返回函数调用后，
由网关执行并在下一轮把结果回灌，直到模型给出最终回答。
"""
import json
import os
import time

import httpx

from . import dbconfig

BASE_URL = os.environ.get("LLM_BASE_URL", "").rstrip("/")
API_KEY = os.environ.get("LLM_API_KEY", "")
MODEL = os.environ.get("LLM_MODEL", "")

# 上下文超长（上游 400）时对外的统一业务码与文案：绝不把上游报错原文透传给用户
CONTEXT_EXCEEDED_CODE = "context_exceeded"
CONTEXT_EXCEEDED_MSG = "本次内容较长，超出单次可处理范围，建议精简或新建对话继续"


class ContextExceededError(Exception):
    """上游因上下文超长返回 400 时的业务异常，由调用方映射为结构化 error 事件。"""

    code = CONTEXT_EXCEEDED_CODE

    def __init__(self, message=None):
        self.message = message or CONTEXT_EXCEEDED_MSG
        super().__init__(self.message)


def _is_context_exceeded(body):
    """判断上游 400 响应体是否为"上下文超长"（vLLM: maximum context length exceeded）。"""
    low = (body or "").lower()
    return "maximum context length" in low or "context length" in low


_cached = None
_cached_at = 0.0

# 配置缓存 TTL（秒）：即便模型被"后台以外"的途径改动，网关也会在 TTL 内自动跟随"当前模型"，
# 避免某处用新模型、某处仍用旧模型的不一致。
_CFG_TTL = 60


def _cfg():
    """获取 LLM 配置（.env > MySQL sys_config），带 TTL 缓存。"""
    global _cached, _cached_at
    if _cached is None or (time.time() - _cached_at) > _CFG_TTL:
        _cached = dbconfig.load_llm_config()
        _cached_at = time.time()
    return _cached


def reset_cache():
    global _cached
    _cached = None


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
        if resp.status_code == 400 and _is_context_exceeded(resp.text):
            raise ContextExceededError()
        resp.raise_for_status()
        data = resp.json()
    choice = data["choices"][0]["message"]
    return data, choice


async def _chat_stream_once(messages, tools, tool_choice):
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
    if tools:
        body["tools"] = tools
        body["tool_choice"] = tool_choice
    # 更短的读取超时，避免上游断连时长时间挂起
    timeout = httpx.Timeout(connect=10, read=60, write=30, pool=10)
    async with httpx.AsyncClient(timeout=timeout) as client:
        async with client.stream("POST", f"{base_url}/chat/completions", headers=headers, json=body) as resp:
            if resp.status_code == 400:
                # 流式响应下 raise_for_status 拿不到正文，这里先读出来判断是否"上下文超长"
                err_body = (await resp.aread()).decode("utf-8", "ignore")
                if _is_context_exceeded(err_body):
                    raise ContextExceededError()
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
                choices = evt.get("choices") or []
                if not choices:
                    continue
                delta = choices[0].get("delta", {}) or {}
                content = delta.get("content")
                if content:
                    yield content


async def chat_stream(messages, tools=None, tool_choice="auto"):
    """向模型发起流式 chat，逐 token 产出最终回答文本（生成器）。

    仅用于最终回答轮。若模型返回 tool_calls（带工具场景理论不会走到这里），
    仍会整条完整消费并在迭代到该轮时一并产出。上游偶发断连时自动重试一次，
    保证前端总能收到内容而非空白。
    """
    try:
        async for chunk in _chat_stream_once(messages, tools, tool_choice):
            yield chunk
    except ContextExceededError:
        # 上下文超长重试也不会成功，直接上抛给调用方转成结构化 error 事件
        raise
    except Exception:
        # 首次中断：重试一次（新连接），仍失败则向上抛，由调用方转成错误提示
        async for chunk in _chat_stream_once(messages, tools, tool_choice):
            yield chunk
