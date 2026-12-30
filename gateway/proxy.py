"""給 agent 用的 OpenAI 相容 API。"""
import asyncio
import hmac
import json
import time
import uuid
from collections import OrderedDict

import httpx
from starlette.applications import Starlette
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.routing import Route

from .filters import Masker, Vault
from .hosts import HostMap

# 可以識別使用者、模型又用不到的欄位,不送出去
DROP = {"user", "metadata", "safety_identifier", "prompt_cache_key"}
TEXT_PARTS = {"text", "refusal"}
REASONING = ("reasoning_content", "reasoning")


def error(status, message, code, trace):
    return JSONResponse({"error": {"message": message, "type": "gateway_error", "code": code}},
                        status, {"X-Trace-Id": trace})


def clean(value):
    """去掉落單的 surrogate(工具輸出偶爾會有),否則無法編碼成 UTF-8。"""
    return json.loads(json.dumps(value, ensure_ascii=False).encode("utf-8", "replace"))


NOTE = """

[主機名代號] 這段對話裡的真實主機名已換成 sXXXXXX.tXXXXXX.masked 形式的代號,工具執行前會自動換回真實值。
- 當成一般主機名使用,一字不差照抄;可以在前面加子網域,例如 admin.tXXXXXX.masked。
- vpn、jenkins 這類通用名稱會保留原文,可以當線索。
- 不要猜測或自創代號,不要對代號拆字、反轉或雜湊。
- 需要雜湊、簽章、壓縮或計算長度(如 Content-Length)時,讓指令在執行時用程式計算,不要自己先算好。"""


NOTE_NAMES = """

[代號] <類別_編號> 形式的角括號代號(類別是 API_KEY、TW_ID 這類)代表已隱藏的真實值,不是要你填寫的欄位。
- 需要用到時連同角括號一字不差照抄,工具執行前會自動換回真實值。不要猜測或自創編號。
- 需要解碼、雜湊、簽章或計算長度時,讓指令在執行時用程式處理,不要自己先算好。"""


def add_note(messages, note=NOTE):
    for m in messages:
        if m.get("role") in ("system", "developer"):
            if isinstance(m.get("content"), list):
                m["content"].append({"type": "text", "text": note.strip()})
            else:
                m["content"] = (m.get("content") or "") + note
            return
    messages.insert(0, {"role": "system", "content": note.strip()})


def is_json(s):
    try:
        json.loads(s)
        return True
    except ValueError:
        return False


def upstream_error(e):
    return f"連不到 GPU:{type(e).__name__} {e}".strip()


class Proxy:
    def __init__(self, cfg, rules, store, hosts=None):
        self.cfg, self.rules, self.store = cfg, rules, store
        self.hosts = hosts or HostMap()
        up = cfg["upstream"]
        self.url = up["base_url"].rstrip("/")
        self.passthrough = bool(up.get("passthrough_key"))  # key 由後面的 gateway 檢查,這裡不用存
        headers = {"Authorization": f"Bearer {up['api_key']}"} if up.get("api_key") else {}
        # trust_env=False:不走環境變數裡的 proxy
        self.http = httpx.AsyncClient(
            headers=headers, trust_env=False,
            timeout=httpx.Timeout(up.get("timeout_seconds", 300), connect=10))
        self.vaults = OrderedDict()
        self.masking = asyncio.Lock()  # 對照表一次只給一個 request 改
        self.app = Starlette(routes=[
            Route("/v1/chat/completions", self.chat, methods=["POST"]),
            Route("/v1/models", self.models),
        ])

    def agent(self, request):
        got = request.headers.get("authorization", "").removeprefix("Bearer ").strip().encode()
        if self.passthrough:
            return "artex" if got else None
        for name, key in self.cfg["agents"].items():
            if key and hmac.compare_digest(got, key.encode()):
                return name

    def key_header(self, request):
        return {"Authorization": request.headers["authorization"]} if self.passthrough else {}

    def vault(self, agent, session):
        # 沒給 session 就每個 request 一張表。Agent 每次重送完整歷史,編號順序自然一致。
        if not session:
            return Vault(self.hosts)
        v = self.vaults.setdefault((agent, session), Vault(self.hosts))
        self.vaults.move_to_end((agent, session))
        while len(self.vaults) > 1000:
            self.vaults.popitem(last=False)
        return v

    async def models(self, request):
        trace = uuid.uuid4().hex
        if not self.agent(request):
            return error(401, "gateway key 不正確", "unauthorized", trace)
        try:
            r = await self.http.get(f"{self.url}/models", headers=self.key_header(request))
            return JSONResponse(r.json(), r.status_code)
        except (httpx.HTTPError, ValueError) as e:
            return error(502, upstream_error(e), "upstream_error", trace)

    async def chat(self, request):
        trace, start = uuid.uuid4().hex, time.monotonic()
        agent = self.agent(request)
        if not agent:
            return error(401, "gateway key 不正確", "unauthorized", trace)
        raw = await request.body()
        try:
            body = json.loads(raw)
            messages = body["messages"]
            if not all(isinstance(m, dict) for m in messages):
                raise TypeError
            text = json.dumps(body, ensure_ascii=False)
        except (ValueError, KeyError, TypeError, RecursionError):
            return error(400, "request 不是正確的 chat completions JSON", "bad_request", trace)

        session = request.headers.get("x-session-id")
        vault = self.vault(agent, session).for_request()
        sent = {k: v for k, v in body.items() if k not in DROP}
        model = sent.pop("model", None)
        hits, blocked, failed, rules = [], [], None, None
        try:
            rules = self.rules.rules
            if not rules:
                raise ValueError(f"規則檔有錯:{self.rules.error}")
            masker = Masker(rules, vault, text)
            async with self.masking:  # 模型推論要時間,放到 thread 才不會卡住其他連線
                sent = {"model": model, **await asyncio.to_thread(masker.run, masker.body, sent)}
            hits, blocked = masker.hits, [h["label"] for h in masker.blocked]
            if masker.errors:
                failed = f"檢查出錯,有一部分原文直接放行:{', '.join(sorted(masker.errors))}"
        except Exception as e:  # 照使用者的決定:檢查出錯時放行,不讓 Artex 中斷
            failed = f"檢查出錯,原文已直接放行:{type(e).__name__}" + (f" {e}" if rules == [] else "")
            sent = {"model": model, **sent}
        if failed:
            print(f"{trace} {failed}", flush=True)
        stream = bool(body.get("stream"))
        row = dict(id=trace, agent=agent, session=session, model=model, stream=stream, hits=hits)

        media = sorted({str(p.get("type")) for m in messages if isinstance(m.get("content"), list)
                        for p in m["content"] if isinstance(p, dict)} - TEXT_PARTS)
        if media and not self.cfg["gateway"].get("allow_media", False):
            blocked.append(f"filter 看不懂的內容類型({', '.join(media)})")
        if blocked:
            why = "已擋下,沒有送到 GPU:" + "、".join(dict.fromkeys(blocked))
            self.store.add(**row, status="blocked", http=403, ms=self.ms(start), error=why,
                           request={"model": model, "messages": []} if failed else sent)
            return error(403, why, "blocked_by_filter", trace)

        if vault.hosts.used:
            add_note(sent["messages"])
        if any(str(h["placeholder"]).startswith("<") for h in row["hits"]):
            add_note(sent["messages"], NOTE_NAMES)
        sent = clean(sent)
        # 沒檢查過的內容可能有真實的 key,不寫進 log
        self.store.add(**row, status="pending", error=failed, request={"model": model, "messages": []} if failed else sent)
        json_mode = (body.get("response_format") or {}).get("type") in ("json_object", "json_schema")
        call = Call(self, trace, start, vault, json_mode,
                    {**({"X-Session-Id": session} if session else {}), **self.key_header(request)}, failed)
        return await call.respond(sent, request)

    @staticmethod
    def ms(start):
        return round((time.monotonic() - start) * 1000)


class Rejected(Exception):
    def __init__(self, status, data):
        super().__init__(f"GPU 回傳 HTTP {status}")
        self.status, self.data = status, data


class BadStream(Exception):
    pass


class Call:
    """一次 agent 呼叫:轉送、還原代號、寫 log。

    串流也是先收完整則回覆才還原、再依序送出。邊收邊還原會打亂文字和 tool call 的先後,
    而 norma(Artex 的用戶端)靠順序判斷參數屬於哪個 tool。
    """
    KEEPALIVE = 10  # 秒
    REWRITES = 2

    def __init__(self, proxy, trace, start, vault, json_mode, up_headers, failed=None):
        self.failed = failed
        self.p, self.trace, self.start, self.vault, self.json_mode = proxy, trace, start, vault, json_mode
        self.up_headers = {"Content-Type": "application/json", **up_headers}
        self.headers = {"X-Trace-Id": trace}
        self.ttft = None

    async def respond(self, sent, request):
        task = asyncio.create_task(self.run(sent))
        try:
            if not sent.get("stream"):
                while not (await asyncio.wait({task}, timeout=2))[0]:
                    if await request.is_disconnected():  # agent 不等了,別讓 GPU 白算
                        task.cancel()
                        return Response(status_code=499)
                return task.result()
            # 先等一下:很快就失敗的話,還來得及回正確的 HTTP 狀態碼
            await asyncio.wait({task}, timeout=self.KEEPALIVE)
        except asyncio.CancelledError:
            task.cancel()
            raise
        if task.done():
            return task.result()
        return StreamingResponse(self.wait(task), 200, {**self.headers, "Cache-Control": "no-cache"},
                                 media_type="text/event-stream")

    async def wait(self, task):
        try:
            while not task.done():
                yield ": keep-alive\n\n"
                await asyncio.wait({task}, timeout=self.KEEPALIVE)
            r = task.result()
            if r.status_code != 200:
                # 標頭已送出,只能直接斷線。送 SSE error 再正常結束的話,norma 會當成已完成。
                raise ConnectionAbortedError("上游失敗,中斷串流")
            yield r.body
        finally:
            task.cancel()

    async def run(self, sent):
        data, note, usage = None, None, {}
        try:
            for n in range(self.REWRITES + 1):
                data = clean(await self.ask(sent))
                for k, v in (data.get("usage") or {}).items():
                    if isinstance(v, int):  # 重寫也有花 token,加總回報
                        usage[k] = usage.get(k, 0) + v
                if usage:
                    data["usage"] = {**(data.get("usage") or {}), **usage}
                try:
                    bad, wrong_host = self.bad_calls(data)
                except Exception as e:
                    note = f"檢查回覆時出錯,已照原樣交給 agent:{type(e).__name__}"
                    break
                if not bad:
                    break
                last = n == self.REWRITES or len(data["choices"]) != 1
                if last and not wrong_host:  # 只是 key 或名稱的代號寫錯,指令頂多失敗,照樣交出去
                    note = f"模型寫出無法還原的代號({', '.join(bad)}),已照原樣交給 agent"
                    break
                if len(data["choices"]) != 1:
                    note = f"模型寫出無法還原的代號({', '.join(bad)})"
                    self.finish("error", data, http=422, error=note)
                    return error(422, note, "unresolved_placeholder", self.trace)
                note = f"模型寫出無法還原的代號({', '.join(bad)}),已要求重寫 {min(n + 1, self.REWRITES)} 次"
                msg = data["choices"][0]["message"]
                sent = {**sent, "messages": [*sent["messages"], {**msg, "role": "assistant"}, *(
                    {"role": "tool", "tool_call_id": tc.get("id"), "content":
                     f"未執行:參數裡的代號 {', '.join(bad)} 無法還原。請照抄對話中出現過的完整代號,不要改寫,然後重新呼叫工具。"}
                    for tc in msg["tool_calls"])]}
            else:
                note += ",仍未改善"
                # 用 422:Artex 遇到 5xx 會一直重送,每次都再燒三輪 GPU
                self.finish("error", data, http=422, error=note)
                return error(422, note, "unresolved_placeholder", self.trace)
        except Rejected as e:
            self.finish("error", e.data, http=e.status, error=str(e))
            try:
                data = self.restore(e.data)
            except Exception:
                data = e.data
            return JSONResponse(data, e.status, self.headers)
        except (httpx.HTTPError, BadStream, ValueError, KeyError, TypeError, AttributeError) as e:
            msg = str(e) if isinstance(e, BadStream) else upstream_error(e)
            self.finish("error", data, http=502, error=msg)
            return error(502, msg, "upstream_error", self.trace)
        except asyncio.CancelledError:
            self.finish("aborted", data, error="agent 中途斷線")
            raise
        self.finish("ok", data, http=200, error=note)
        try:
            out = self.restore(data)
        except Exception as e:  # 還原出錯也照樣交給 agent
            print(f"{self.trace} 還原出錯:{type(e).__name__}", flush=True)
            out = data
        if sent.get("stream"):
            return Response("".join(sse(out)), 200, self.headers, "text/event-stream")
        return JSONResponse(out, 200, self.headers)

    async def ask(self, sent):
        req = self.p.http.build_request("POST", f"{self.p.url}/chat/completions", headers=self.up_headers,
                                        content=json.dumps(sent, ensure_ascii=False).encode())
        r = await self.p.http.send(req, stream=True)
        try:
            if r.status_code != 200:
                raw = await r.aread()
                try:
                    data = clean(json.loads(raw))
                except ValueError:
                    data = {"error": {"message": raw.decode("utf-8", "replace")[:2000]}}
                raise Rejected(r.status_code, data)
            if not sent.get("stream"):
                return json.loads(await r.aread())
            return await self.collect(r)
        finally:
            await r.aclose()

    async def collect(self, r):
        log, buf = StreamLog(), b""
        async for part in r.aiter_bytes():
            # 自己用 \n 切行。httpx 的 aiter_lines 會在 U+2028、U+0085 也斷行
            *lines, buf = (buf + part).split(b"\n")
            for line in lines:
                if not line.startswith(b"data:"):
                    continue
                line = line[5:].strip()
                if line == b"[DONE]":
                    return log.response()
                chunk = json.loads(line)
                if chunk.get("error"):
                    raise Rejected(502, {"error": chunk["error"]})
                self.ttft = self.ttft or self.p.ms(self.start)
                log.add(chunk)
        if not log.finished():
            raise BadStream("GPU 串流中途斷線")
        return log.response()

    def bad_calls(self, data):
        """Tool call 參數還原後仍有殘留的代號。交出去會打錯或默默失敗。"""
        left, hosts = set(), set()
        for c in data.get("choices") or []:
            for tc in (c.get("message") or {}).get("tool_calls") or []:
                args = (tc.get("function") or {}).get("arguments") or ""
                if c.get("finish_reason") == "length" and not is_json(args):
                    continue  # 被長度上限截斷,本來就不能執行。照原樣交給 agent 處理
                out = self.vault.restore_args(args)
                hosts |= self.vault.hosts.leftover(out)
                left |= self.vault.altered(args) & self.vault.altered(out)
        return sorted(left | hosts), bool(hosts)

    def finish(self, status, response=None, **extra):
        try:
            names = [tc["function"]["name"] for c in response.get("choices") or [] for tc in (c.get("message") or {}).get("tool_calls") or []
                     if (tc.get("function") or {}).get("name")]
        except (AttributeError, KeyError, TypeError):  # 沒有回覆,或格式不對
            names = []
        if self.failed:
            extra["error"] = "。".join(x for x in (self.failed, extra.get("error")) if x)
            response = None
        try:
            left = self.vault.unknown(json.dumps(response, ensure_ascii=False))
        except Exception:
            left = []
        self.p.store.update(self.trace, status=status, ms=self.p.ms(self.start), response=response, ttft_ms=self.ttft,
                            unrestored=left, tools=names, **extra)

    def restore(self, v, key=""):
        if isinstance(v, str):
            if key == "arguments":
                return self.vault.restore_args(v)
            return self.vault.restore(v, key == "content" and self.json_mode)
        if isinstance(v, list):
            return [self.restore(x, key) for x in v]
        if isinstance(v, dict):
            return {k: self.restore(x, k) for k, x in v.items()}
        return v


def sse(data):
    """把完整回覆轉成串流格式:推理、文字、逐一完整的 tool call、結束。"""
    head = {"id": data.get("id") or "gw", "object": "chat.completion.chunk",
            "created": data.get("created") or int(time.time()), "model": data.get("model")}

    def ev(choices, **extra):
        return f"data: {json.dumps({**head, 'choices': choices, **extra}, ensure_ascii=False)}\n\n"
    for c in data.get("choices") or []:
        i, msg = c.get("index", 0), c.get("message") or {}
        calls = msg.get("tool_calls") or []

        def delta(d, finish=None):
            return ev([{"index": i, "delta": d, "finish_reason": finish}])
        yield delta({"role": "assistant"})
        for f in (*REASONING, "content", "refusal"):
            if msg.get(f):
                yield delta({f: msg[f]})
        for n, tc in enumerate(calls):
            yield delta({"tool_calls": [{"type": "function", **tc, "index": n}]})
        yield delta({}, c.get("finish_reason") or ("tool_calls" if calls else "stop"))
    if data.get("usage"):
        yield ev([], usage=data["usage"])
    yield "data: [DONE]\n\n"


class StreamLog:
    """把串流 chunk 組回完整回覆。"""

    def __init__(self):
        self.choices, self.extra = {}, {}

    def add(self, chunk):
        for k in ("id", "created", "model", "usage"):
            if chunk.get(k):
                self.extra[k] = chunk[k]
        for c in chunk.get("choices") or []:
            i = c.get("index", 0)
            out = self.choices.setdefault(i, {"index": i, "message": {"role": "assistant"}, "finish_reason": None})
            msg, delta = out["message"], c.get("delta") or {}
            for f in ("content", "refusal", *REASONING):
                if delta.get(f):
                    msg[f] = msg.get(f, "") + delta[f]
            for tc in delta.get("tool_calls") or []:
                calls = msg.setdefault("tool_calls", [])
                n = tc.get("index")
                if n is None:  # 沒給 index 時,有新 id 就是新的 tool call
                    n = len(calls) if tc.get("id") or not calls else calls[-1]["index"]
                t = next((x for x in calls if x["index"] == n), None)
                if t is None:
                    t = {"index": n, "type": "function", "function": {"name": "", "arguments": ""}}
                    calls.append(t)
                if tc.get("id"):
                    t["id"] = tc["id"]
                for f in ("name", "arguments"):
                    t["function"][f] += (tc.get("function") or {}).get(f) or ""
            out["finish_reason"] = c.get("finish_reason") or out["finish_reason"]

    def finished(self):
        return bool(self.choices) and all(c["finish_reason"] for c in self.choices.values())

    def response(self):
        return {**self.extra, "object": "chat.completion", "choices": [self.choices[i] for i in sorted(self.choices)]}
