import asyncio
import base64
import json
import random
import re
import sys
import tempfile
import time
import unittest
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from gateway.filters import Masker, RuleFile, Vault, parse_rules  # noqa: E402
from gateway.hosts import HostMap  # noqa: E402
from gateway.proxy import Proxy  # noqa: E402
from gateway.store import Store  # noqa: E402

RULES = RuleFile(ROOT / "rules-hosts.toml")
SHIPPED_KEEP = RULES.rules[0].keep
RULES.rules[0].keep = None  # 其他測試要驗證遮蔽,範例名稱裡有 nas、api
TOKEN = re.compile(r"(?:s[b-z2-9]{6}\.)?t[b-z2-9]{6}\.masked")


def mask(text, hosts=None):
    v = Vault(hosts)
    return Masker(RULES.rules, v).run(lambda s: Masker(RULES.rules, v).text(s), text), v


class Mask(unittest.TestCase):
    def test_hides_and_round_trips(self):
        for text in (
            "https://ebank.acme.com.tw/login?x=1", "掃描ebank.acme.com.tw和www.acme.com.tw。", "Host: api.v2.acme.com:8443",
            "*.acme.com, ops@acme.com", "next=https%3A%2F%2Febank.acme.com%2Fa", "https%253A%252F%252Febank.acme.com",
            r"a\nebank.acme.com\u003debank.acme.com", r"https:\/\/ebank.acme.com\/x", r"\x22ebank.acme.com\x22",
            "\x1b[32mebank.acme.com\x1b[0m", r"\\nas.acme.local\share", "wss://a.x.acme/ws", "http://user:pw@acme/x",
            "https://acme.com 存成 ebank.acme.com.html", r"acme.com ebank\.acme\.com ebank%2Eacme%2Ecom acme[.]com",
            "acme.com ebank.acme.com_443.txt acme.com-access.log acme_com.zip", "DC=corp,DC=acme,DC=com",
            "CN=EBANK.ACME.COM", "ebank.acme.com.corp.zebra.local", "結尾 acme.com.",
            '{"url": "https://acme.com", "acme.com": ["b.acme.com"], "v": 1.10}',
        ):
            with self.subTest(text):
                out, v = mask(text)
                self.assertNotRegex(out.lower(), "acme|zebra")
                self.assertEqual(v.restore(out), text)

    def test_right_host_is_recorded(self):
        for text in ("\x1b[32mnas.acme.com", r"\\nas.acme.com\x", r"\x22nas.acme.com", "%252Fnas.acme.com", "%2Fnas.acme.com"):
            with self.subTest(text):
                out, v = mask(text)
                self.assertEqual(v.restore(TOKEN.search(out).group()), "nas.acme.com")

    def test_leaves_alone(self):
        for text in ("main.go config.json os.path.join java.net.URL", "v1.2.3 192.168.1.1:80/tcp http://10.1.2.3/",
                     "http://localhost:3000 https://github.com/a/b", "this.app(1) u.id, user.name System.IO socket.io",
                     "X-Powered-By: ASP.NET", "exploit.pl main.cc", "com.tw. IN NS http://com/"):
            with self.subTest(text):
                self.assertEqual(mask(text)[0], text)

    def test_public_suffix_never_becomes_a_target(self):
        out, v = mask("com.tw. IN NS a.twnic.net.tw. http://com.tw/ ebank.newbank.com.tw")
        t = out.split(".")[-2]
        self.assertEqual(v.restore(f"admin.{t}.masked"), "admin.newbank.com.tw")

    def test_model_variants(self):
        out, v = mask("ebank.acme.com")
        s, t, _ = out.split(".")
        for wrote, real in {
            f"admin.{t}.masked": "admin.acme.com", f"dev-{s}.{t}.masked": "dev-ebank.acme.com",
            rf"{s}\.{t}\.masked": r"ebank\.acme\.com", f"{s}%2E{t}%2Emasked": "ebank%2Eacme%2Ecom",
            f"{s}_{t}_masked": "ebank_acme_com", rf"\x2f{s}.{t}.masked": r"\x2febank.acme.com",
            f"%252F{s}.{t}.masked": "%252Febank.acme.com", out.upper(): "EBANK.ACME.COM",
            base64.b64encode(f"https://{out}/cb".encode()).decode(): base64.b64encode(b"https://ebank.acme.com/cb").decode(),
            f"/r/{base64.urlsafe_b64encode(f'https://{out}/cb?a'.encode()).decode()}": "/r/" + base64.urlsafe_b64encode(b"https://ebank.acme.com/cb?a").decode(),
            f"https://{out}/cb".encode().hex(): b"https://ebank.acme.com/cb".hex(),
        }.items():
            with self.subTest(wrote):
                self.assertEqual(v.restore(wrote), real)
        self.assertTrue(v.unknown(f"{t}.example.com"))

    def test_other_tasks_codes_are_not_restored(self):
        hosts = HostMap()
        other = mask("vpn.client-a.com", hosts)[0]
        out, v = mask(f"https://client-b.com 內文有 {other}", hosts)
        self.assertIn(other, out)
        self.assertEqual(v.restore(f"nmap {other}"), f"nmap {other}")
        mixed = other.split(".")[0] + "." + out.split("//")[1].split()[0]  # A 的子網域 + B 的網域
        self.assertEqual(v.restore(mixed), mixed)
        self.assertTrue(v.unknown(mixed))

    def test_codes_survive_restart_and_fork_is_isolated(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "h.db"
            first = mask("a.one.com two.com", HostMap(p))[0]
            again = HostMap(p)
            mask("zzz.com", again.fork())
            self.assertEqual(mask("a.one.com two.com", again)[0], first)
            self.assertNotIn("zzz.com", again.value.values())
            self.assertEqual(p.stat().st_mode & 0o777, 0o600)

    def test_random_round_trip(self):
        rnd = random.Random(7)
        parts = ["ebank.acme.com.tw", "acme.com.tw", "NAS.ACME.LOCAL", "10.0.0.1", "main.go", "https://", "%2F", "\\n", "\\\\", "\n",
                 "\x1b[1m", "_", "-", ".", " ", "/a?b=", "@", ":443", "\\x22", "中", '"', "x", "[.]", "www.", "=", "DC=acme,DC=com"]
        for _ in range(4000):
            text = "".join(rnd.choices(parts, k=rnd.randint(1, 9)))
            out, v = mask(text)
            # 大小寫混用的註冊網域會變小寫;同一個網址混用 . 和 [.] 時會統一成一種
            same = lambda x: x.lower().replace("[.]", ".")
            self.assertEqual(same(v.restore(out)), same(text))

    def test_escaped_url_hosts(self):
        for t in (r"https://ebank\.zebrabank\.com/.*", r"https:\/\/ebank\.zebrabank\.com", "hxxps://ebank[.]zebrabank[.]com",
                  "https%3A%2F%2Febank%2Ezebrabank%2Ecom", r"https://a.ebank\.zebrabank\.com", "ebank&#46;zebrabank&#46;com",
                  r"ebank\x2ezebrabank\x2ecom", "ebank(dot)zebrabank(dot)com"):
            for pre in ("", "https://zebrabank.com "):
                out, v = mask(pre + t)
                self.assertNotRegex(out, "zebra|ebank", t)
                if "a.ebank" not in t:  # 混用兩種寫法時統一成一種
                    self.assertEqual(v.restore(out), pre + t)

    def test_mixed_separators_and_registered_targets(self):
        for t in ("https://ebank%2eacme.com/", "https://www%2eacme.com/x"):
            out, v = mask(t)
            self.assertNotIn("acme", out)
            self.assertEqual(v.restore(out), t)
        hosts = HostMap()
        hosts.get("t", "acmebank.gr")
        for t in ("掃 www.acmebank.gr", "acmebank_gr.zip", "login-acmebank-gr", "ACMEBANK.GR"):
            out, v = mask(t, hosts)
            self.assertNotIn("acmebank", out.lower())
            self.assertEqual(v.restore(out), t)
        self.assertNotIn("co.gr", mask("https://a.acme.co.gr/")[1].hosts.map.known.values())

    def test_tool_slots_and_case(self):
        out, v = mask("ffuf -u https://FUZZ.zebrabank.com/ ; curl https://$Sub.zebrabank.com ; nas NAS.zebrabank.com")
        self.assertIn("https://FUZZ.t", out)
        self.assertIn("https://$Sub.t", out)
        self.assertNotIn("zebra", out)
        self.assertNotIn("NAS", out)
        self.assertEqual(v.restore(out), "ffuf -u https://FUZZ.zebrabank.com/ ; curl https://$Sub.zebrabank.com ; nas NAS.zebrabank.com")

    def test_generic_names_are_kept(self):
        rule = parse_rules({"rule": [{"name": "HOST", "action": "mask", "detector": "hosts", "keep": ["admin", "vpn", "dev", "api", "mail"]}]})
        for text, shown in (
            ("https://vpn.acme.com/", "https://vpn.T/"), ("mail01.acme.com", "mail01.T"), ("dev-api.acme.com.tw", "dev-api.T"),
            ("admin.dev.acme.com", "admin.dev.T"), ("VPN.ACME.COM", "VPN.T"), (r"https://vpn\.acme\.com", r"https://vpn\.T"),
            ("https://vpn%2eacme.com/", "https://vpn%2eT/"), ("hr-api.acme.com", "S.T"), ("admin.taipei.acme.com", "admin.S.T"),
            ("taipei.admin.acme.com", "S.T"), ("adminacme.acme.com", "S.T"), ("https://vpn.com/", "https://T/")):
            v = Vault()
            out = Masker(rule, v).text(text)
            code = re.compile(r"(?:s[b-z2-9]{6}(\\?\.))?t[b-z2-9]{6}\\?\.masked", re.I)
            self.assertEqual(code.sub(lambda m: "S.T" if m[1] else "T", out), shown, out)
            self.assertNotRegex(out.lower(), "acme|taipei")
            self.assertEqual(v.restore(out), text)
        with self.assertRaises(ValueError):
            parse_rules({"rule": [{"name": "HOST", "action": "mask", "detector": "hosts", "keep": ["a.b"]}]})

    def test_shipped_keep_list(self):
        for name in ("jenkins", "vpn2", "dev-api", "k8s", "WWW"):
            self.assertTrue(SHIPPED_KEEP.fullmatch(name), name)
        for name in ("ebank", "hr-portal", "acme", "taipei", "acmevpn", "vpn-acme"):
            self.assertFalse(SHIPPED_KEEP.fullmatch(name), name)

    def test_joined_code_is_not_another_domain(self):
        out, v = mask("ebank.acme.com")
        bad = out.replace(".", "-", 1)
        self.assertEqual(v.restore(bad), bad)
        self.assertTrue(v.hosts.leftover(bad))

    def test_speed_hostile_page(self):
        import time
        for text in ("ab.com." * 30000, "DC=a," * 40000, "ab.com-" * 30000, "https://a.b.com\\." * 10000, "x.ab.com_" * 20000, "api." * 50000 + "b.com",
                     "FUZZ." * 40000 + "b.com", "dev-" * 50000 + "x.b.com"):
            cost = []
            for part in (text[-len(text) // 4:], text):  # 看成長速度,不受機器快慢影響。等比是 4 倍,平方是 16 倍
                v = mask("ab.com b.com")[1]
                t = time.process_time()
                v.hosts.find(part, (), SHIPPED_KEEP)
                cost.append(time.process_time() - t)
            self.assertLess(cost[1], max(cost[0], 0.05) * 9, text[:20])
            self.assertLess(cost[1], 30, text[:20])

    def test_speed(self):
        for text in ("GET https://ebank.acme.com.tw/a.js 200 " * 10000 + "A" * 500000, "a." * 100000, "acme.com " + "acme-" * 50000,
                     "\\" * 20000 + "acme.com", "acme.com" + "-" * 100000, "acme.com " + "ab" * 200000, "%25" * 50000, "://" * 50000):
            t = time.process_time()
            out, v = mask(text)
            v.restore(out)
            self.assertLess(time.process_time() - t, 6, text[:20])


class Rules(unittest.TestCase):
    def test_empty_or_misspelled_file_is_an_error(self):
        good = (ROOT / "rules-hosts.toml").read_text("utf-8")
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "r.toml"
            p.write_text(good, "utf-8")
            rf = RuleFile(p)
            for bad in ("", "# 只有註解\n", good.replace("[[rule]]", "[[rules]]")):
                p.write_text(bad, "utf-8")
                self.assertEqual([r.name for r in rf.rules], ["HOST"])
                self.assertTrue(rf.error)
                broken = RuleFile(p)  # 出錯時放行,但一定要看得到錯誤
                self.assertEqual((broken.rules, bool(broken.error)), ([], True))


class Wire(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.dir.name) / "log.db", 50)
        self.proxy = Proxy({"upstream": {"base_url": "http://gpu/v1"}, "gateway": {}, "agents": {"t": "k"}}, RULES, self.store)
        self.seen, self.reply, self.drop, self.delay = [], None, None, 0
        self.proxy.http = httpx.AsyncClient(transport=httpx.MockTransport(self.gpu))
        self.c = httpx.AsyncClient(transport=httpx.ASGITransport(self.proxy.app), base_url="http://gw",
                                   headers={"Authorization": "Bearer k", "X-Session-Id": "exp1"})

    async def asyncTearDown(self):
        await self.c.aclose()
        self.store.db.close()
        self.dir.cleanup()

    async def gpu(self, request):
        self.seen.append(request.content.decode())
        await asyncio.sleep(self.delay)
        host = TOKEN.search(self.seen[-1]).group()
        content, calls = self.reply(host)
        if not json.loads(request.content).get("stream"):
            return httpx.Response(200, json={"choices": [{"index": 0, "finish_reason": "stop", "message": {
                "role": "assistant", "content": content,
                "tool_calls": [{"id": f"c{i}", "type": "function", "function": {"name": "run", "arguments": a}} for i, a in enumerate(calls)]}}]})

        def ev(delta, finish=None):
            return "data: " + json.dumps({"choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}, ensure_ascii=False) + "\n\n"
        out = "".join(ev({"content": ch}) for ch in content)
        for i, a in enumerate(calls):
            out += ev({"tool_calls": [{"index": i, "id": f"c{i}", "function": {"name": "run", "arguments": ""}}]})
            out += "".join(ev({"tool_calls": [{"index": i, "function": {"arguments": ch}}]}) for ch in a)
        out += ev({}, "tool_calls" if calls else "stop") + "data: [DONE]\n\n"
        return httpx.Response(200, content=out[:self.drop].encode())

    def post(self, stream=True, text="目標 https://ebank.acme.com"):
        return self.c.post("/v1/chat/completions", json={"model": "m", "stream": stream, "messages": [
            {"role": "system", "content": text},
            {"role": "assistant", "content": None, "tool_calls": [{"id": "c", "type": "function", "function": {
                "name": "run", "arguments": '{"cmd": "curl https://ebank.acme.com/?t=1"}'}}]},
            {"role": "tool", "tool_call_id": "c", "content": "Location: https://ebank.acme.com/home"}],
            "tools": [{"type": "function", "function": {"name": "run", "description": "scope acme.com", "parameters": {}}}]})

    @staticmethod
    def norma(raw):
        """照 norma 的規則解析:依到達順序,參數一律接到最後開始的 tool,收到文字就結束該 tool。"""
        text, calls, open_ = "", [], False
        for x in raw.split("\n\n"):
            if x.startswith("data: {"):
                for c in json.loads(x[6:])["choices"]:
                    d = c["delta"]
                    if d.get("content"):
                        text, open_ = text + d["content"], False
                    for t in d.get("tool_calls") or []:
                        if t.get("id"):
                            calls.append("")
                            open_ = True
                        if open_:
                            calls[-1] += t["function"].get("arguments") or ""
        return text, calls

    async def test_text_then_parallel_calls(self):
        self.reply = lambda h: (f"1. scan {h}\nport 80\n\u2028then", [f'{{"u":  "https://{h}/{i}", "v": 1.10}}' for i in range(3)])
        want = "1. scan ebank.acme.com\nport 80\n\u2028then", [f'{{"u":  "https://ebank.acme.com/{i}", "v": 1.10}}' for i in range(3)]
        for stream in (True, False):
            r = await self.post(stream)
            if stream:
                got = self.norma(r.text)
            else:
                m = r.json()["choices"][0]["message"]
                got = m["content"], [t["function"]["arguments"] for t in m["tool_calls"]]
            self.assertEqual(got, want)
            self.assertNotIn("acme", self.seen[-1])
            self.assertNotIn("acme", json.dumps(self.store.get(r.headers["x-trace-id"])))

    async def test_dropped_stream_is_an_error(self):
        self.reply = lambda h: ("掃描中", [f'{{"u": "https://{h}"}}'])
        self.drop = 900
        r = await self.post()
        self.assertEqual(r.status_code, 502)
        self.assertEqual(self.store.get(r.headers["x-trace-id"])["status"], "error")
        # 已經開始送 keep-alive 之後才失敗:要斷線,不能正常結束
        self.delay, self.proxy_keep = 0.2, None
        from gateway.proxy import Call
        old, Call.KEEPALIVE = Call.KEEPALIVE, 0.05
        try:
            with self.assertRaises(ConnectionAbortedError):
                await self.post()
        finally:
            Call.KEEPALIVE = old

    async def test_unresolved_code_is_sent_back_to_the_model(self):
        self.reply = lambda h: ("", ['{"u": "https://tzzzzzz.masked"}' if len(self.seen) == 1 else f'{{"u": "https://{h}"}}'])
        r = await self.post()
        self.assertEqual(self.norma(r.text)[1], ['{"u": "https://ebank.acme.com"}'])
        self.assertIn("未執行", self.seen[1])
        self.reply = lambda h: ("", ['{"u": "https://tzzzzzz.masked"}'])
        r = await self.post()
        self.assertEqual(r.status_code, 422)
        self.assertNotIn("tool_calls", r.text)

    async def test_lone_surrogate_does_not_crash(self):
        self.reply = lambda h: ("ok", [])
        body = {"model": "m", "stream": True, "messages": [{"role": "tool", "content": '{"h":"acme.com","t":"\ud83d"}'}]}
        r = await self.c.post("/v1/chat/completions", content=json.dumps(body))
        self.assertEqual(r.status_code, 200)


if __name__ == "__main__":
    unittest.main()
