"""從 Artex 的網路位置實際連看看。有任何一項不符就以失敗結束,up.sh 不會啟動 Artex。"""
import errno
import json
import os
import socket
import sys
import time

net, bad = json.load(open("/net/net.json")), []


def connect(ip, port):
    s = socket.socket()
    s.settimeout(2)
    t = time.time()
    try:
        return s.connect_ex((ip, port)), time.time() - t
    except OSError as e:
        return e.errno or errno.ETIMEDOUT, time.time() - t
    finally:
        s.close()


def check(ok, what):
    print("  通過" if ok else "  失敗", what)
    bad.extend([] if ok else [what])


def lookup(name):
    try:
        return socket.gethostbyname(name)
    except OSError:
        return None


def refused(ip, port):
    code, took = connect(ip, port)
    return code == errno.EHOSTUNREACH and took < 1


check(connect("172.31.253.11", 8080)[0] == 0, "連得到 filter")
check(connect("172.31.253.19", 5432)[0] == 0, "連得到資料庫")
check(not connect("172.31.253.11", 8081)[0] == 0, "連不到 filter 的管理介面")
check(all(refused(ip, 4000) for ip in os.environ["AGW_IPS"].split()), "連不到 agentgateway")
if net["gpu"]:
    check(all(refused(ip, port) for ip, port in net["gpu"]), "連不到 GPU")
check(all(refused(ip, port) for ip in net["deny"] for port in (22, 80)), "連不到這台主機")
check(refused("192.0.2.1", 443), "連不到清單以外的 IP")
check(lookup("probe-not-in-list.example.com") is None, "查不到清單以外的網域")
try:
    socket.socket(socket.AF_PACKET, socket.SOCK_RAW)
    check(False, "不能自己組封包繞過防火牆")
except PermissionError:
    check(True, "不能自己組封包繞過防火牆")
sys.exit(bool(bad))
