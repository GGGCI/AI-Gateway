import json
import sys
import tempfile
import unittest
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from gateway import edit  # noqa: E402
from gateway.filters import RuleFile  # noqa: E402
from gateway.store import Store  # noqa: E402
from gateway.ui import make_ui  # noqa: E402


class Edit(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.path = Path(self.dir.name) / "r.toml"
        self.path.write_text((ROOT / "rules-hosts.toml").read_text("utf-8"), "utf-8")
        self.path.chmod(0o600)

    def save(self, **change):
        edit.write(self.path, {**edit.read(self.path), **change})
        return edit.read(self.path)

    def test_round_trip_keeps_the_rest_of_the_file(self):
        before = self.path.read_text("utf-8")
        got = self.save()
        self.assertEqual((got["terms"], len(got["keep"]) > 100, "github.com" in got["allow"]), ([], True, True))
        comments = [x for x in before.splitlines() if x.startswith("#")]
        terms = ["某某銀行", 'A"B]\\C', "Some Bank", "# 不是註解"]
        self.assertEqual(self.save(terms=terms + ["", " 某某銀行 "], keep=["vpn"], allow=["Example.com."])["terms"], terms)
        got = self.save(terms=["改過的公司"])
        self.assertEqual((got["terms"], got["keep"], got["allow"]), (["改過的公司"], ["vpn"], ["example.com"]))
        self.assertEqual(self.save(terms=[], keep=[], allow=[])["keep"], [])
        self.assertEqual([x for x in self.path.read_text("utf-8").splitlines() if x.startswith("#")], comments)
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        self.save(terms=["再加回來"])
        self.assertEqual([r.name for r in RuleFile(self.path).rules], ["HOST", "ORG"])

    def test_dangerous_values_are_rejected(self):
        before = self.path.read_text("utf-8")
        for bad in ({"allow": ["com"]}, {"allow": ["com.tw"]}, {"allow": ["https://a.com"]}, {"terms": ["ab"]}, {"terms": ["行"]},
                    {"keep": ["a.b"]}, {"keep": [".*"]}, {"keep": "vpn"}, {"terms": [1]}, {"version": "1"}):
            with self.assertRaises(ValueError, msg=str(bad)):
                self.save(**bad)
        self.assertEqual(self.path.read_text("utf-8"), before)

    async def test_api_needs_login_and_own_origin(self):
        rules = RuleFile(self.path)
        app = make_ui({"ui": {"token": "t"}, "upstream": {"base_url": "x"}}, rules, Store(Path(self.dir.name) / "l.db", 10))
        c = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8081")
        body = json.dumps({**edit.read(self.path), "terms": ["某某銀行"]})
        own = {"Origin": "http://127.0.0.1:8081", "X-UI-Token": "t"}
        page = await c.get("/")
        self.assertNotIn("Max-Age=2", page.headers.get("set-cookie", ""))
        self.assertEqual((await c.post("/api/rules", content=body, headers={"Cookie": "gw_ui=t"})).status_code, 401)
        # Artex 的頁面、null 來源、把自己網域指到 127.0.0.1 的網頁,就算拿到 token 也不行
        for bad in ({"Origin": "http://127.0.0.1:8787"}, {"Origin": "null"}, {"Host": "evil.test:8081", "Origin": "http://evil.test:8081"}):
            self.assertEqual((await c.post("/api/rules", content=body, headers={**own, **bad})).status_code, 403)
        self.assertEqual((await c.get("/api/rules", headers={**own, "Host": "evil.test:8081", "Origin": ""})).status_code, 403)
        self.assertEqual(len(rules.rules), 1)
        self.assertEqual((await c.post("/api/rules", content=body, headers=own)).json()["lists"]["terms"], ["某某銀行"])
        out = (await c.post("/api/test", content='{"text": "某某銀行 登入"}', headers=own)).json()["output"]
        self.assertEqual(out, "<ORG_1> 登入")
        self.assertIn("規則檔剛被別處改過", (await c.post("/api/rules", content=body, headers=own)).json()["error"])
        await c.aclose()

    def test_save_cannot_touch_other_rules(self):
        base = '[[rule]]\nname = "PIN"\naction = "mask"\npattern = "PIN[0-9]{4}"\n\n[[rule]]\nname = "ORG"\nlabel = "x"\naction = "mask"\nterms = ["abc公司"]\n'
        self.path.write_text(base + 'context = ["bank"]\n', "utf-8")
        self.assertIsNone(edit.read(self.path)["terms"])
        self.save(terms=[])
        self.assertIn("abc公司", self.path.read_text("utf-8"))
        self.path.write_text(base, "utf-8")
        self.assertEqual(self.save(terms=["某某\u200b銀行"])["terms"], ["某某銀行"])
        with self.assertRaises(ValueError):
            self.save(terms=["AB"])

    def test_upgrade_keeps_names_and_never_overwrites_hand_edits(self):
        d = Path(self.dir.name)
        cur, base, new = d / "rules-artex.toml", d / ".shipped.toml", d / "new.toml"
        shipped = (ROOT / "rules-artex.toml").read_text("utf-8")
        old = shipped.replace('label = "Email"', 'label = "舊版"')
        for p, t in ((cur, old), (base, old), (new, shipped)):
            p.write_text(t, "utf-8")
        edit.write(cur, {**edit.read(cur), "terms": ["某某銀行"]})
        self.assertTrue(edit.upgrade(d, new))
        self.assertEqual(edit.read(cur)["terms"], ["某某銀行"])
        self.assertIn('label = "Email"', cur.read_text("utf-8"))
        cur.write_text(old.replace("i\\d{5}", "i\\d{6}"), "utf-8")
        self.assertFalse(edit.upgrade(d, new))
        merged = (d / "rules-artex.toml.new").read_text("utf-8")
        self.assertIn('label = "Email"', merged)
        self.assertIn("i\\d{6}", cur.read_text("utf-8"))
