"""Log 介面,獨立 port。

登入用網址裡的 token,由頁面放在 header 送出。不用 cookie:瀏覽器的 cookie 不分 port,
會一起送給同在 127.0.0.1 的 Artex。
"""
import asyncio
import hmac
from pathlib import Path

import httpx
from starlette.applications import Starlette
from starlette.responses import HTMLResponse, JSONResponse, PlainTextResponse, Response
from starlette.routing import Route

from . import edit
from .filters import Masker, Vault

PAGE = Path(__file__).with_name("ui.html")
CSP = "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; connect-src 'self'; frame-ancestors 'none'"


def local(request):
    """只接受本機網址。擋掉把自己的網域指到 127.0.0.1 的惡意網頁(DNS rebinding)。"""
    host = request.headers.get("host", "")
    return host.rsplit(":", 1)[0] in ("127.0.0.1", "localhost") and request.headers.get("origin", f"http://{host}") == f"http://{host}"


def make_ui(cfg, rules, store, hosts=None):
    token = cfg["ui"]["token"]
    ok = lambda t: bool(token) and hmac.compare_digest((t or "").encode(), token.encode())

    def guarded(fn):
        async def handler(request):
            if not local(request):
                return PlainTextResponse("只接受從這個頁面送出的請求。", 403)
            if not ok(request.headers.get("x-ui-token")):
                return PlainTextResponse("請用 gateway 啟動時印出的網址開啟。", 401)
            return await fn(request)
        return handler

    async def page(request):
        if not local(request):
            return PlainTextResponse("請用 http://127.0.0.1 開啟。", 403)
        r = HTMLResponse(PAGE.read_text("utf-8"), headers={  # 頁面本身沒有資料,資料要帶 token 才拿得到
            "Content-Security-Policy": CSP, "Referrer-Policy": "no-referrer", "Cache-Control": "no-store"})
        r.delete_cookie("gw_ui")  # 舊版留下的
        return r

    async def logs(request):
        p = request.query_params
        return JSONResponse(store.list(p.get("q", ""), p.get("status", ""), p.get("rule", "")))

    async def log(request):
        row = store.get(request.path_params["id"])
        return JSONResponse(row, 200 if row else 404)

    async def rule_list(request):
        rs = rules.rules
        try:
            lists = edit.read(rules.path)
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            lists = None
        return JSONResponse({
            "path": str(rules.path), "lists": lists, "error": rules.error, "upstream": cfg["upstream"]["base_url"],
            "rules": [{"name": r.name, "label": r.label, "action": r.action} for r in rs]})

    async def rule_save(request):
        try:
            edit.write(rules.path, await request.json())
        except (ValueError, KeyError, TypeError, AttributeError) as e:
            return JSONResponse({"error": str(e)})
        except OSError as e:
            return JSONResponse({"error": f"寫不進規則檔:{e.strerror}"})
        return await rule_list(request)

    async def test(request):
        text = str((await request.json()).get("text", ""))
        vault = Vault(hosts and hosts.fork())  # 測試內容不寫進對照表
        m = Masker(rules.rules, vault, text)
        out = await asyncio.to_thread(m.run, m.text, text)
        return JSONResponse({"output": out, "hits": m.hits, "blocked": bool(m.blocked), "error": rules.error})

    return Starlette(routes=[
        Route("/", page),
        Route("/api/logs", guarded(logs)),
        Route("/api/logs/{id}", guarded(log)),
        Route("/api/rules", guarded(rule_list)),
        Route("/api/rules", guarded(rule_save), methods=["POST"]),
        Route("/api/test", guarded(test), methods=["POST"]),
    ])


def make_proxy(upstream):
    """agentgateway 的管理頁沒有登入,而且看得到 key。擋在前面,只讓本機網址開。"""
    http = httpx.AsyncClient(base_url=upstream, trust_env=False, timeout=60)

    async def forward(request):
        if not local(request):
            return PlainTextResponse("請用 http://127.0.0.1 開啟。", 403)
        keep = {k: v for k, v in request.headers.items() if k in ("accept", "content-type")}
        try:
            r = await http.request(request.method, httpx.URL(path=request.url.path, query=request.url.query.encode()),
                                   headers=keep, content=await request.body())
        except httpx.HTTPError as e:
            return PlainTextResponse(f"連不到 agentgateway:{type(e).__name__}", 502)
        head = {k: v for k, v in r.headers.items() if k in ("content-type", "location", "cache-control")}
        return Response(r.content, r.status_code, {**head, "X-Frame-Options": "DENY"})

    return Starlette(routes=[Route("/{path:path}", forward, methods=["GET", "HEAD", "POST"])])
