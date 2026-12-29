"""Artex 容器的進入點:先確認防火牆真的擋得住,才啟動 Artex。"""
import errno
import os
import shutil
import socket
import sys
import time


def connect(ip, port):
    s = socket.socket()
    s.settimeout(3)
    t = time.time()
    try:
        return s.connect_ex((ip, port)), time.time() - t
    except OSError as e:
        return e.errno, time.time() - t
    finally:
        s.close()


code, took = connect("192.0.2.1", 443)
if code != errno.EHOSTUNREACH or took > 1:
    sys.exit("防火牆沒有生效,不啟動 Artex。請執行 deploy/up.sh")
# ping 檔案帶有 NET_RAW 權限標記,這裡沒有這個權限就會整個跑不起來。重新複製可去掉標記,改走一般方式
ping = shutil.which("ping")
if ping:
    shutil.copy(ping, "/tmp/ping")
    os.remove(ping)
    shutil.move("/tmp/ping", ping)
os.execv("/app/start.sh", ["/app/start.sh", *sys.argv[1:]])
