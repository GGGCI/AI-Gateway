"""Artex 用的 DNS。只處理目標網域,其他一律拒絕,資料就沒辦法藏在網域名稱裡帶到別處。

- targets.txt 裡的網域:A 紀錄回清單上的 IP,和防火牆放行的一致。
- 同一網域的其他紀錄(TXT、MX…)和它的子網域:轉給主機的 DNS 查。
- 自己指定 IP 的內部名稱不往外問。
拒絕的查詢會印在 log。
"""
import json
import os
import socket
import socketserver
import struct
import threading

FILE = "/net/net.json"
REFUSED = 5
state = {"stamp": None}


def net():
    now = os.stat(FILE).st_mtime_ns
    if now != state["stamp"]:
        state.update(stamp=now, net=json.load(open(FILE, encoding="utf-8")))
    return state["net"]


def parse(query):
    i, labels = 12, []
    while query[i]:
        if query[i] > 63:
            raise ValueError
        labels.append(query[i + 1:i + 1 + query[i]].decode("latin-1"))
        i += query[i] + 1
    return ".".join(labels).lower(), struct.unpack("!H", query[i + 1:i + 3])[0], i + 5


def reply(query, end, rcode=0, ips=()):
    head = query[:2] + struct.pack("!HHHHH", 0x8180 | rcode, 1, len(ips), 0, 0)
    return head + query[12:end] + b"".join(b"\xc0\x0c" + struct.pack("!HHIH", 1, 1, 60, 4) + socket.inet_aton(ip) for ip in ips)


def exact(s, n):
    data = b""
    while len(data) < n:
        part = s.recv(n - len(data))
        if not part:
            raise ConnectionError
        data += part
    return data


def ask(query, tcp):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM if tcp else socket.SOCK_DGRAM) as s:
        s.settimeout(4)
        s.connect(("127.0.0.11", 53))
        if not tcp:
            s.send(query)
            return s.recv(65535)
        s.sendall(struct.pack("!H", len(query)) + query)
        return exact(s, struct.unpack("!H", exact(s, 2))[0])


def answer(query, tcp):
    name, kind, end = parse(query)
    n = net()
    if name in n["hosts"] and kind == 1:
        return reply(query, end, ips=n["hosts"][name][:20])
    if name in n["hosts"] and kind == 28:  # 只支援 IPv4
        return reply(query, end)
    if any(name == z or name.endswith("." + z) for z in n["zones"]):
        try:
            return ask(query, tcp)
        except OSError:
            return reply(query, end, 2)
    print("拒絕(不是目標網域):", repr(name)[:200], flush=True)
    return reply(query, end, REFUSED)


class Udp(socketserver.BaseRequestHandler):
    def handle(self):
        try:
            self.request[1].sendto(answer(self.request[0], False), self.client_address)
        except (IndexError, ValueError, struct.error, OSError):
            pass


class Tcp(socketserver.BaseRequestHandler):
    def handle(self):
        self.request.settimeout(5)
        try:
            out = answer(exact(self.request, struct.unpack("!H", exact(self.request, 2))[0]), True)
            self.request.sendall(struct.pack("!H", len(out)) + out)
        except (IndexError, ValueError, struct.error, OSError):
            pass


if __name__ == "__main__":
    socketserver.ThreadingTCPServer.allow_reuse_address = True
    socketserver.ThreadingTCPServer.daemon_threads = socketserver.ThreadingUDPServer.daemon_threads = True
    threading.Thread(target=socketserver.ThreadingTCPServer(("0.0.0.0", 53), Tcp).serve_forever, daemon=True).start()
    socketserver.ThreadingUDPServer(("0.0.0.0", 53), Udp).serve_forever()
