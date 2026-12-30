import asyncio
import json
import os
import secrets
import tomllib
from pathlib import Path

import uvicorn

from .filters import RuleFile
from .hosts import HostMap, base_of
from .proxy import Proxy
from .store import Store
from .ui import make_proxy, make_ui

ROOT = Path(__file__).resolve().parent.parent

TEMPLATE = """\
# 含 key,不要 commit。改完要重啟。

[upstream]
# 雲端 GPU 的 vLLM 位址,例如 http://10.0.0.2:8000/v1(WireGuard 內網 IP)
# 預設指向 mock_gpu.py
base_url = "http://127.0.0.1:9000/v1"
api_key = ""
timeout_seconds = 300

[gateway]
host = "127.0.0.1"
port = 8080
# 規則檔
rules = "rules.toml"
# 圖片、音訊、檔案沒辦法過濾,預設擋下
allow_media = false

[agents]
# 名稱 = 發給該 agent 的 key
default = "{agent}"

[ui]
host = "127.0.0.1"
port = 8081
token = "{ui}"

[log]
max_rows = 2000
"""


def load_config(path):
    if not path.exists():
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(TEMPLATE.format(agent="gw-" + secrets.token_urlsafe(24), ui=secrets.token_urlsafe(24)))
    return tomllib.loads(path.read_text("utf-8"))


async def main():
    path = Path(os.environ.get("GATEWAY_CONFIG", ROOT / "config.toml"))
    cfg = load_config(path)
    rules = RuleFile(os.environ.get("GATEWAY_RULES", ROOT / cfg["gateway"].get("rules", "rules.toml")))
    hosts = HostMap(path.parent / "data" / "hosts.db")
    targets = os.environ.get("GATEWAY_TARGETS")
    if targets:  # 先登記測試目標,第一次出現時不管寫成什麼樣子都認得
        for name in json.loads(Path(targets).read_text("utf-8"))["hosts"]:
            hosts.get("t", base_of(name.split(".")))
    if admin := cfg.get("admin_proxy"):
        apps_extra = [(make_proxy(admin["upstream"]), admin)]
    else:
        apps_extra = []
    store = Store(path.parent / "data" / "log.db", cfg["log"]["max_rows"])
    gw, ui = cfg["gateway"], cfg["ui"]
    apps = [(Proxy(cfg, rules, store, hosts).app, gw), (make_ui(cfg, rules, store, hosts), ui), *apps_extra]
    # access log 關掉,網址裡的 token 才不會印出來
    servers = [uvicorn.Server(uvicorn.Config(a, host=c["host"], port=c["port"], log_level="warning", access_log=False))
               for a, c in apps]
    print(f"Gateway  http://{gw['host']}:{gw['port']}/v1   → {cfg['upstream']['base_url']}\n"
          f"Log 介面 http://{ui['host']}:{ui['port']}/#token={ui['token']}\n"
          f"Agent key 在 {path} 的 [agents]", flush=True)
    await asyncio.gather(*(s.serve() for s in servers))


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
