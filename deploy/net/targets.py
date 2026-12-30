"""讀 targets.txt,解析網域,寫出 run/net/net.json 給 guard(防火牆)、dns、filter 共用。"""
import ipaddress
import json
import os
import re
import socket
import sys
from urllib.parse import urlsplit

NAME = re.compile(r"(?=.{1,253}$)([a-z0-9_]([a-z0-9_-]{0,61}[a-z0-9_])?\.)+[a-z0-9-]{2,63}")
OURS = ipaddress.ip_network("172.31.253.0/24")  # compose.yaml 的內部網路


def die(msg):
    sys.exit(f"targets.txt {msg}")


def resolve(name):
    try:
        return sorted({x[4][0] for x in socket.getaddrinfo(name, None, socket.AF_INET, socket.SOCK_STREAM)})
    except OSError:
        return []


nets, hosts, zones = [], {}, []
try:
    lines = open("/targets.txt", encoding="utf-8-sig").read().splitlines()
except UnicodeDecodeError:
    die("不是 UTF-8 編碼,請另存成 UTF-8")
for n, line in enumerate(lines, 1):
    words = line.split("#")[0].split()
    if not words:
        continue
    try:
        net = ipaddress.ip_network(words[0])
        if len(words) > 1:
            die(f"第 {n} 行:IP 後面不能再有東西")
        if net.version != 4 or net.prefixlen < 8:
            die(f"第 {n} 行:只接受 IPv4,網段不能大於 /8")
        nets.append(net)
        continue
    except ValueError:
        pass
    name = words[0].lower().rstrip(".")
    if not NAME.fullmatch(name):
        die(f"第 {n} 行看不懂:{words[0]}(要填 IP、網段或網域,不用 https://;中文網域請填 xn-- 開頭的形式)")
    ips = words[1:] or resolve(name)
    if not ips:
        die(f"第 {n} 行:{name} 查不到 IP。內部網域可以寫成「{name} IP」")
    for ip in ips:
        try:
            nets.append(ipaddress.ip_network(ipaddress.IPv4Address(ip)))
        except ValueError:
            die(f"第 {n} 行:{ip} 不是 IPv4")
    hosts.setdefault(name, []).extend(ips)
    if len(words) == 1:  # 自己指定 IP 的多半是內部名稱,不拿去問外面的 DNS
        zones.append(name)
for net in nets:
    if net.is_loopback or net.is_multicast or net.is_unspecified or net.overlaps(OURS):
        die(f"裡的 {net} 不能當目標")

# 這台主機和 GPU 就算落在目標網段裡也一律不放行
deny = [ip for ip in os.environ["HOST_IPS"].split() if ":" not in ip and ip != "127.0.0.1"]
deny += resolve("host.docker.internal")  # Docker Desktop 用這個名稱代表 Mac 本機
url, gpu = urlsplit(os.environ["GPU_BASE_URL"]), []
if url.hostname != "mock-gpu":
    gpu = resolve(url.hostname)
    if not gpu:
        sys.exit(f"查不到 GPU {url.hostname} 的 IP")
    deny += gpu
for ip in deny:
    if any(net.prefixlen == 32 and ipaddress.ip_address(ip) in net for net in nets):
        die(f"裡的 {ip} 是這台主機或 GPU,不能當目標")

data = {"nets": [str(n) for n in ipaddress.collapse_addresses(nets)], "deny": sorted(set(deny)), "hosts": hosts, "zones": zones,
        "gpu": [[ip, url.port or (443 if url.scheme == "https" else 80)] for ip in gpu]}
path = "/net/net.json"
with open(path + ".new", "w", encoding="utf-8") as f:
    json.dump(data, f, ensure_ascii=False, indent=1)
os.chmod(path + ".new", 0o644)  # guard 沒有略過檔案權限的能力。外層的 run/ 是 700,其他使用者進不來
os.chmod(os.path.dirname(path), 0o755)
os.replace(path + ".new", path)
for name, ips in hosts.items():
    print(f"  {name} -> {', '.join(ips)}")
print("  放行:", ", ".join(data["nets"]) or "無。Artex 會啟動,但連不到任何主機。填好 deploy/targets.txt 後重跑 up.sh")
