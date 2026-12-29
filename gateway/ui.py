"""Log 介面,獨立 port。"""
import asyncio
import hmac
from pathlib import Path

from starlette.applications import Starlette
from starlette.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse
from starlette.routing import Route

from .filters import Masker, Vault

PAGE = Path(__file__).with_name("ui.html")
CSP = "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; connect-src 'self'; frame-ancestors 'none'"


def make_ui(cfg, rules, store, hosts=None):
    token = cfg["ui"]["token"]
    ok = lambda t: bool(token) and hmac.compare_digest((t or "").encode(), token.encode())

    def guarded(fn):
        async def handler(request):
            if not ok(request.cookies.get("gw_ui")):
                return PlainTextResponse("請用 gateway 啟動時印出的網址開啟。", 401)
            return await fn(request)
        return handler

    async def page(request):
        t = request.query_params.get("token")
        if t is not None and ok(t):
            r = RedirectResponse("/", 303)
            r.set_cookie("gw_ui", token, httponly=True, samesite="strict", max_age=30 * 86400)
            return r
        if not ok(request.cookies.get("gw_ui")):
            return PlainTextResponse("請用 gateway 啟動時印出的網址開啟。", 401)
        return HTMLResponse(PAGE.read_text("utf-8"), headers={
            "Content-Security-Policy": CSP, "Referrer-Policy": "no-referrer", "Cache-Control": "no-store"})

    async def logs(request):
        p = request.query_params
        return JSONResponse(store.list(p.get("q", ""), p.get("status", ""), p.get("rule", "")))

    async def log(request):
        row = store.get(request.path_params["id"])
        return JSONResponse(row, 200 if row else 404)

    async def rule_list(request):
        rs = rules.rules
        return JSONResponse({
            "path": str(rules.path), "error": rules.error, "upstream": cfg["upstream"]["base_url"],
            "rules": [{"name": r.name, "label": r.label, "action": r.action} for r in rs]})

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
        Route("/api/test", guarded(test), methods=["POST"]),
    ])
