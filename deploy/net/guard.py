"""Artex 的防火牆。Artex 共用這個容器的網路,但沒有 NET_ADMIN,改不了這裡的規則。

只放行 filter、dns、postgres 和目標。這個容器一停,Artex 就失去網路。
"""
import errno
import json
import os
import socket
import subprocess
import sys
import time

FILE, READY = "/net/net.json", "/tmp/ready"
iptables = "iptables"
FILTER, DNS, PG = "172.31.253.11", "172.31.253.10", "172.31.253.19"


def rules(net):
    out = ["*filter", ":INPUT ACCEPT [0:0]", ":FORWARD DROP [0:0]", ":OUTPUT DROP [0:0]",
           "-A OUTPUT -o lo -j ACCEPT",
           # 只放行「回覆別人連進來」的封包。一般的 ESTABLISHED 會讓已移除的目標繼續通
           "-A OUTPUT -m conntrack --ctstate ESTABLISHED --ctdir REPLY -j ACCEPT",
           f"-A OUTPUT -d {FILTER}/32 -p tcp -m tcp --dport 8080 -j ACCEPT",
           f"-A OUTPUT -d {DNS}/32 -p udp -m udp --dport 53 -j ACCEPT",
           f"-A OUTPUT -d {DNS}/32 -p tcp -m tcp --dport 53 -j ACCEPT",
           f"-A OUTPUT -d {PG}/32 -p tcp -m tcp --dport 5432 -j ACCEPT"]
    local = subprocess.run(["ip", "-4", "-o", "route", "show", "scope", "link"], capture_output=True, text=True, check=True).stdout
    for x in [line.split()[0] for line in local.splitlines()] + net["deny"]:  # 主機、其他容器、GPU
        out.append(f"-A OUTPUT -d {x} -j REJECT --reject-with icmp-admin-prohibited")
    out += [f"-A OUTPUT -d {x} -j ACCEPT" for x in net["nets"]]
    return "\n".join([*out, "-A OUTPUT -j REJECT --reject-with icmp-admin-prohibited", "COMMIT", ""])


def run(*cmd, data=None):
    return subprocess.run(cmd, input=data, capture_output=True, text=True, check=True).stdout


def restore(cmd, data):
    try:
        run(f"{cmd}-restore", "-w", data=data)
        return cmd
    except subprocess.CalledProcessError:  # 有些 Docker Desktop 的核心只支援舊版介面
        run(f"{cmd}-legacy-restore", "-w", data=data)
        return f"{cmd}-legacy"


def apply():
    # iptables-restore 一次換掉整張表,換的時候沒有空窗。nat 表是 Docker 內建 DNS 在用,不能動
    global iptables
    iptables = restore("iptables", rules(json.load(open(FILE))))
    if os.path.exists("/proc/net/if_inet6"):
        restore("ip6tables", "*filter\n:INPUT DROP [0:0]\n:FORWARD DROP [0:0]\n:OUTPUT DROP [0:0]\n-A OUTPUT -o lo -j ACCEPT\n-A INPUT -i lo -j ACCEPT\nCOMMIT\n")
    return run(iptables, "-w", "-S")


def blocked():
    """192.0.2.1 是文件用的保留位址,被規則擋下時會立刻失敗。"""
    s = socket.socket()
    s.settimeout(2)
    t = time.time()
    try:
        return s.connect_ex(("192.0.2.1", 443)) == errno.EHOSTUNREACH and time.time() - t < 1
    except OSError:
        return False
    finally:
        s.close()


def main():
    stamp = os.stat(FILE).st_mtime_ns
    want = apply()
    while True:
        if not blocked() or run(iptables, "-w", "-S") != want:
            sys.exit("規則不對,停止。Artex 會失去網路")
        if not os.path.exists(READY):
            open(READY, "w").close()
            print("防火牆已生效", flush=True)
        time.sleep(3)
        now = os.stat(FILE).st_mtime_ns
        if now != stamp:
            stamp, want = now, apply()
            print("清單已更新", flush=True)


if __name__ == "__main__":
    if os.path.exists(READY):
        os.remove(READY)
    main()
