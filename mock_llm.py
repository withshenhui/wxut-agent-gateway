"""本地联调用的 mock OpenAI 上游：返回一个工具调用（query_statistics 学生总数），
用于验证网关的 function-calling 循环、工具执行与结果回灌逻辑。
真实部署时由 .env 的 LLM_BASE_URL 指向真实模型，本文件仅用于本地自测。
"""
import json
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
import uvicorn

app = FastAPI()


@app.post("/v1/chat/completions")
async def chat(request: Request):
    body = await request.json()
    messages = body.get("messages", [])
    # 第二轮已带 tool 结果 -> 直接给出总结
    if any(m.get("role") == "tool" for m in messages):
        return JSONResponse({
            "id": "mock-2", "object": "chat.completion", "created": 0, "model": "mock",
            "choices": [{"index": 0, "message": {"role": "assistant", "content": "已查询到学生总数为 1284 人。"},
                         "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5},
        })
    return JSONResponse({
        "id": "mock-1", "object": "chat.completion", "created": 0, "model": "mock",
        "choices": [{"index": 0,
                     "message": {"role": "assistant", "content": None,
                                 "tool_calls": [{"id": "call_1", "type": "function",
                                                 "function": {"name": "query_statistics",
                                                             "arguments": json.dumps({"stat_type": "student_total"})}}]},
                     "finish_reason": "tool_calls"}],
        "usage": {"prompt_tokens": 5, "completion_tokens": 6},
    })


if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=8531)
