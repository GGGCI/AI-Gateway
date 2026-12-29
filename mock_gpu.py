"""假的 GPU,用來在沒有雲端主機時測 filter。把收到的最後一則訊息唸回來。

訊息裡有「tool」而且 request 有帶 tools 時,改回一個 tool call。
"""
import asyncio
import json

import uvicorn
from starlette.applications import Starlette
from starlette.responses import JSONResponse, StreamingResponse
from starlette.routing import Route


async def chat(request):
    body = await request.json()
    last = body["messages"][-1].get("content") or ""
    if isinstance(last, list):
        last = "".join(p.get("text", "") for p in last)
    base = {"id": "mock-1", "model": body.get("model")}
    if body.get("tools") and "tool" in last:
        fn = {"name": body["tools"][0]["function"]["name"], "arguments": json.dumps({"input": last}, ensure_ascii=False)}
        msg, reason = {"role": "assistant", "content": None,
                       "tool_calls": [{"index": 0, "id": "call_1", "type": "function", "function": fn}]}, "tool_calls"
    else:
        msg, reason = {"role": "assistant", "content": f"(假 GPU)我收到的是:{last}"}, "stop"
    if not body.get("stream"):
        return JSONResponse({**base, "object": "chat.completion",
                             "choices": [{"index": 0, "message": msg, "finish_reason": reason}]})

    async def events():
        def ev(delta, finish=None):
            c = {**base, "object": "chat.completion.chunk",
                 "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}
            return f"data: {json.dumps(c, ensure_ascii=False)}\n\n"
        yield ev({"role": "assistant"})
        # 每 3 個字切一塊,讓代號被切斷
        if reason == "stop":
            for i in range(0, len(msg["content"]), 3):
                yield ev({"content": msg["content"][i:i + 3]})
                await asyncio.sleep(0.02)
        else:
            yield ev({"tool_calls": [{"index": 0, "id": "call_1", "type": "function",
                                      "function": {"name": fn["name"], "arguments": ""}}]})
            for i in range(0, len(fn["arguments"]), 3):
                yield ev({"tool_calls": [{"index": 0, "function": {"arguments": fn["arguments"][i:i + 3]}}]})
        yield ev({}, reason)
        yield "data: [DONE]\n\n"
    return StreamingResponse(events(), media_type="text/event-stream")


async def models(request):
    return JSONResponse({"object": "list", "data": [{"id": "mock", "object": "model"}]})


app = Starlette(routes=[Route("/v1/chat/completions", chat, methods=["POST"]), Route("/v1/models", models)])

if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=9000, log_level="warning")
