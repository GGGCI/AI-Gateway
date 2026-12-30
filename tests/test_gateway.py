"""python -m unittest。用行程內的假 GPU,不開 port。"""
import json
import sys
import tempfile
import unittest
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import mock_gpu  # noqa: E402
from gateway.filters import Masker, RuleFile, Vault, parse_rules  # noqa: E402
from gateway.proxy import Proxy  # noqa: E402
from gateway.store import Store  # noqa: E402

RULES = RuleFile(ROOT / "rules.toml")
ID, MOBILE = "A123456789", "0912-345-678"


def mask(text, rules=None):
    v = Vault()
    m = Masker(rules or RULES.rules, v, text)
    return m.run(m.text, text), m, v


class Filters(unittest.TestCase):
    def test_catches(self):
        for text, want in {
            f"身分證{ID}號": "身分證<TW_ID_1>號",
            "身分證A123456789": "身分證<TW_ID_1>",
            f"手機{MOBILE}謝謝": "手機<MOBILE_1>謝謝",
            "+886 912 345 678": "<MOBILE_1>",
            "電話(02)2345-6789": "電話<PHONE_1>",
            "統編04595257": "統編<TAX_ID_1>",
            "寄到a.b@example.com.tw。": "寄到<EMAIL_1>。",
            "卡號4111 1111 1111 1111": "卡號<CARD_1>",
            "密碼是hunter2xyz": "密碼是<PASSWORD_1>",
        }.items():
            with self.subTest(text):
                out, _, v = mask(text)
                self.assertEqual(out, want)
                self.assertEqual(v.restore(out), text)

    def test_ignores(self):
        for text in ("A123456788", "日期20261228", "訂單04595257", "4111 1111 1111 1112", "版本 1.2.3"):
            with self.subTest(text):
                self.assertEqual(mask(text)[0], text)

    def test_address(self):
        for text, want in {
            "住在台北市大安區和平東路二段106號11樓。": "住在<ADDRESS_1>。",
            "寄到10617臺北市羅斯福路四段1號": "寄到<ADDRESS_1>",
            "地址:信義區松高路12巷3弄5之1號2樓之3,謝謝": "地址:<ADDRESS_1>,謝謝",
            "我住在忠孝東路四段100號": "我住在<ADDRESS_1>",
            "新北市板橋區文化路一段有事故": "<ADDRESS_1>有事故",
            "花蓮縣秀林鄉富世村3鄰25號": "<ADDRESS_1>",
            "高雄市左營區博愛二路777號B1樓": "<ADDRESS_1>",
        }.items():
            with self.subTest(text):
                self.assertEqual(mask(text)[0], want)
        for text in ("台北市信義區的天氣", "網路連線失敗", "第3號測試在高雄市", "這條路線有問題", "台北市的道路施工"):
            with self.subTest(text):
                self.assertEqual(mask(text)[0], text)

    def test_person(self):
        for text, want in {
            "幫客戶王小明查訂單": "幫客戶<PERSON_1>查訂單",
            '{"name": "\\u9673\\u6021\\u541b"}': '{"name": "<PERSON_1>"}',
            "把報告寄給許淑芬跟鄭凱文": "把報告寄給<PERSON_1>跟<PERSON_2>",
            "字" * 395 + ",客戶林志豪來電": "字" * 395 + ",客戶<PERSON_1>來電",
        }.items():
            with self.subTest(text):
                self.assertEqual(mask(text)[0], want)
        for text in ("def main(): return 0", "請把程式部署到測試環境", "黃金價格上漲", "讀取 config.json 失敗"):
            with self.subTest(text):
                self.assertEqual(mask(text)[0], text)

    def test_person_found_once_is_masked_everywhere(self):
        self.assertEqual(mask("方大同申請退款")[0], "方大同申請退款")  # 模型單看這句會漏
        out = mask("方大同申請退款\ndone\n客戶姓名:方大同先生")[0]
        self.assertNotIn("方大同", out)

    def test_same_value_same_placeholder(self):
        self.assertEqual(mask(f"{ID} {MOBILE} {ID}")[0], "<TW_ID_1> <MOBILE_1> <TW_ID_1>")

    def test_existing_placeholder_not_reused(self):
        self.assertEqual(mask(f"<TW_ID_1> {ID}")[0], "<TW_ID_1> <TW_ID_2>")

    def test_json(self):
        # \u 跳脫、欄位名當上下文、數字型別、巢狀 JSON 字串
        src = {"統編": 12345675, "密碼": "hunter2xyz", "in": json.dumps({"id": ID})}
        out = json.loads(mask(json.dumps(src))[0])
        self.assertEqual(out["統編"], "<TAX_ID_1>")
        self.assertEqual(out["密碼"], "<PASSWORD_1>")
        self.assertEqual(json.loads(out["in"]), {"id": "<TW_ID_1>"})
        self.assertNotIn(ID, mask('{"a":"%s","a":"x"}' % ID)[0])

    def test_overlap_leaves_nothing_exposed(self):
        rules = parse_rules({"rule": [{"name": "A", "action": "mask", "pattern": "abcd"},
                                      {"name": "B", "action": "mask", "pattern": "cdef"}]})
        self.assertEqual(mask("xabcdefx", rules)[0], "x<A_1>x")

    def test_bad_edit_keeps_old_rules(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "r.toml"
            p.write_text('[[rule]]\nname="A"\naction="mask"\nterms=["foo"]\n')
            rf = RuleFile(p)
            p.write_text('[[rule]]\nname="A"\naction="mask"\npattern="("\n# x')
            self.assertEqual(len(rf.rules), 1)
            self.assertIn("regex", rf.error)
            p.write_text('[[rule]]\nname="B"\naction="mask"\nterms=["foo"]\n# fixed')
            self.assertEqual(rf.rules[0].name, "B")
            self.assertIsNone(rf.error)


class Gateway(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.dir.name) / "d" / "log.db", 5)
        self.proxy = Proxy({"upstream": {"base_url": "http://gpu/v1", "api_key": "up"}, "gateway": {},
                            "agents": {"t": "k"}}, RULES, self.store)
        self.seen = []
        gpu = httpx.ASGITransport(mock_gpu.app)

        async def record(request):
            self.seen.append(request)
        self.proxy.http = httpx.AsyncClient(transport=gpu, event_hooks={"request": [record]},
                                            headers=self.proxy.http.headers)
        self.c = httpx.AsyncClient(transport=httpx.ASGITransport(self.proxy.app), base_url="http://gw",
                                   headers={"Authorization": "Bearer k"})

    async def asyncTearDown(self):
        await self.c.aclose()
        await self.proxy.http.aclose()
        self.store.db.close()
        self.dir.cleanup()

    def post(self, content, headers=None, **kw):
        return self.c.post("/v1/chat/completions", headers=headers,
                           json={"model": "m", "messages": [{"role": "user", "content": content}], **kw})

    async def test_once(self):
        r = await self.post(f"我是{ID}", user="someone")
        self.assertIn(f"我是{ID}", r.json()["choices"][0]["message"]["content"])
        wire = json.loads(self.seen[0].content)
        self.assertEqual(wire["messages"][-1]["content"], "我是<TW_ID_1>")
        self.assertNotIn("user", wire)
        self.assertEqual(self.seen[0].headers["authorization"], "Bearer up")
        row = self.store.get(r.headers["x-trace-id"])
        self.assertEqual((row["status"], row["request"]), ("ok", wire))
        self.assertNotIn(ID, json.dumps(row))

    async def test_stream(self):
        r = await self.post(f"我是{ID},手機{MOBILE}", stream=True)
        chunks = [json.loads(x[6:]) for x in r.text.split("\n\n") if x.startswith("data: {")]
        text = "".join(c["choices"][0]["delta"].get("content", "") for c in chunks)
        self.assertTrue(text.endswith(f"我是{ID},手機{MOBILE}"), text)
        row = self.store.get(r.headers["x-trace-id"])
        self.assertEqual(row["status"], "ok")
        self.assertIn("<TW_ID_1>,手機<MOBILE_1>", row["response"]["choices"][0]["message"]["content"])

    async def test_tool_call_arguments_stay_valid_json(self):
        tools = [{"type": "function", "function": {"name": "send", "parameters": {}}}]
        secret = 'tool 密碼是ab\\cd\\ef'
        for stream in (False, True):
            r = await self.post(secret, tools=tools, stream=stream)
            if stream:
                cs = [json.loads(x[6:]) for x in r.text.split("\n\n") if x.startswith("data: {")]
                args = "".join(t["function"].get("arguments", "") for c in cs
                               for t in c["choices"][0]["delta"].get("tool_calls", []))
            else:
                args = r.json()["choices"][0]["message"]["tool_calls"][0]["function"]["arguments"]
            self.assertEqual(json.loads(args), {"input": secret})
            self.assertEqual(self.store.get(r.headers["x-trace-id"])["tools"], ["send"])

    async def test_block(self):
        key = "ghp_" + "a" * 36
        r = await self.post(f"用這個 {key}")
        img = await self.post([{"type": "image_url", "image_url": {"url": "http://x"}}])
        self.assertEqual((r.status_code, img.status_code, self.seen), (403, 403, []))
        row = self.store.get(r.headers["x-trace-id"])
        self.assertEqual(row["status"], "blocked")
        self.assertNotIn(key, json.dumps(row))

    async def test_session_mapping(self):
        h = {"X-Session-Id": "s1"}
        await self.post(ID, h)
        await self.post(f"B123456780 {ID}", h)
        self.assertTrue(json.loads(self.seen[1].content)["messages"][-1]["content"].endswith("<TW_ID_1>"))

    async def test_auth_prune_and_upstream_down(self):
        self.assertEqual((await self.post("x", {"Authorization": "Bearer no"})).status_code, 401)
        for _ in range(7):
            await self.post("x")
        self.assertEqual(len(self.store.list()), 5)

        def down(request):
            raise httpx.ConnectError("refused")
        self.proxy.http = httpx.AsyncClient(transport=httpx.MockTransport(down))
        for stream in (False, True):
            r = await self.post("x", stream=stream)
            self.assertEqual(r.status_code, 502)
            self.assertEqual(self.store.get(r.headers["x-trace-id"])["status"], "error")


if __name__ == "__main__":
    unittest.main()
