"""出貨的 Artex 規則:身分證和 key。不需要人名模型。"""
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from gateway.filters import Masker, RuleFile, Vault  # noqa: E402
from gateway.proxy import Proxy  # noqa: E402
from gateway.store import Store  # noqa: E402

RULES = RuleFile(ROOT / "rules-artex.toml")
ID = "A123456789"
KEY = "sk-" + "Ab3" * 10
PEM = "-----BEGIN RSA PRIVATE KEY-----\n" + "\n".join(["MIIEow" + "Ab3/" * 14] * 5) + "\n-----END RSA PRIVATE KEY-----"
HEXKEY = "0123456789abcdef0123"


def mask(text):
    v = Vault()
    m = Masker(RULES.rules, v, text)
    return m.run(m.text, text), v


class Rules(unittest.TestCase):
    def test_secrets_are_masked_and_restored(self):
        for text, secret in ((f"身分證{ID}", ID), (f"k {KEY}", KEY), (PEM + "\nhello", "MIIEow"), (PEM.replace("\n", "\\n"), "MIIEow"),
                             (PEM[:200], "MIIEow"), (json.dumps({"k": PEM}), "MIIEow"), ("AKIAABCDEFGH12345678", "AKIAABCD"),
                             (f"curl -H 'X-Api-Key: {HEXKEY}'", HEXKEY), (f"?api_key={HEXKEY}&a=1", HEXKEY),
                             (json.dumps({"client_secret": HEXKEY}), HEXKEY), (f'{{\\"access_token\\": \\"{HEXKEY}\\"}}', HEXKEY),
                             (f"Authorization: Bearer {HEXKEY}", HEXKEY), (f"api_key={HEXKEY}\n然後只剩 {HEXKEY}", HEXKEY)):
            out, v = mask(text)
            self.assertNotIn(secret, out)
            self.assertIn(text, (v.restore(out), v.restore_args(out)))

    def test_email_and_employee_id(self):
        mail = "i12345@bank.example.com.tw"
        for text, want in ((f"寄給{mail}。", "寄給<EMAIL_1>。"), ("user=i12345%40bank.example.com.tw&x=1", "user=<EMAIL_1>&x=1"),
                           (f"mailto:{mail}", "mailto:<EMAIL_1>"), ("員編是i12345", "員編是<EMP_ID_1>"), ("a\\nI12345 b", "a\\n<EMP_ID_1> b"),
                           ("id%3Di12345", "id%3D<EMP_ID_1>"), (f"{mail} 員編 i12345", "<EMAIL_1> 員編 <EMP_ID_1>"),
                           ("https://u:p@vpn.acme.com/x", "https://u:<URL_PASSWORD_1>@vpn.acme.com/x"), ("i123456 xi12345 i1234", "i123456 xi12345 i1234")):
            out, v = mask(text)
            self.assertEqual(out, want)
            self.assertEqual(v.restore(out), text)

    def test_taiwan_phone(self):
        for n in ("0912345678", "0912-345-678", "0912 345 678", "+886912345678", "+886-912-345-678", "886912345678", "+886 (0)912 345 678",
                  "02-2345-6789", "(02)2345-6789", "(02) 23456789", "02 2345 6789", "03-456-7890", "(04)2345-6789", "04-723-4567", "037-123456",
                  "049-2345678", "089-123456", "0836-12345", "0800-123-456", "0809123456", "+886-2-2345-6789", "+886223456789",
                  "02-2345-6789#123", "(02)2345-6789 分機 1234", "02-2345-6789 ext. 12"):
            for text, want in ((f"請撥{n}。", "請撥<PHONE_1>。"), (f"a\\n{n} b", "a\\n<PHONE_1> b"), (f'{{"tel": "{n}"}}', '{"tel": "<PHONE_1>"}')):
                out, v = mask(text)
                self.assertEqual(out, want)
                self.assertEqual(v.restore(out), text)
        for text in ("電話:0223456789", "tel=0223456789&x=1", '{"phone": "0223456789"}', "phone=%2B886912345678", "聯絡電話是037123456"):
            self.assertRegex(mask(text)[0], "<PHONE_1>")
        for text in ("0223456789", "10.09.12.34 192.168.0.2", "2026-02-03 04:05:06", "1735530000 0x0912345678", "id=1009123456789", "3.0912345678",
                     "09123456789", "port 02-23", "sha a0912345678", "ISBN 978-02-2345-67891", "CVE-2024-0912345"):
            self.assertEqual(mask(text)[0], text)

    def test_other_sensitive_data(self):
        for text in (
            'AB12345677',
            'password=P@ssw0rd!',
            '"password": "Hunter22"',
            '密碼是abc12345',
            '<input name="password" value="S3cret99">',
            'Authorization: Basic YWRtaW46c2VjcmV0',
            'mysql://root:P@ss1@10.0.0.5:3306/db',
            'Cookie: JSESSIONID=0A1B2C3D4E5F6071; lang=tw',
            '"sessionId":"abc123def456ghi"',
            'root:$6$abcdefgh$1234567890abcdefghijABCDEFGHIJ:19000',
            'admin:500:aad3b435b51404eeaad3b435b51404ee:31d6cfe0d16ae931b73c59d7e0c089c0:::',
            'OTP: 834512',
            '4111-1111-1111-1111',
            '5500000000000004',
            '帳號:012-34-567890-1',
            'account_no=01234567890123',
            '統編 04595257',
            '姓名:王小明',
            '"custName":"陳大文"',
            '生日 78年5月6日',
            'birthday=1989-05-06',
            '護照號碼 312345678',
            '車牌:ABC-1234',
            '台北市信義區松仁路100號5樓',
        ):
            out, v = mask(text)
            self.assertNotEqual(out, text)
            self.assertIn(text, (v.restore(out), v.restore_args(out)))

    def test_look_alikes(self):
        for text in (
            'password: string',
            "password = request.form['pw']",
            'password=admin',
            '密碼:123456',
            '$password = $_POST["password"]',
            'type="password" name="pwd"',
            'https://vpn.acme.com:8443/a@b',
            'http://10.0.0.1:8080/x',
            'session = requests.Session()',
            'sid=1',
            'md5 d41d8cd98f00b204e9800998ecf8427e',
            '1735530000000',
            '4111111111111112',
            'account: admin',
            'name: nginx',
            'filename=報表.xlsx',
            '台北市信義區',
            'user name: alice',
            '2026-12-30 11:00:00',
            'passwd = os.getenv("DB_PASSWORD_1")',
            '內部網路有 3 台主機',
            '域名:測試',
            '系統名稱:客戶管理系統',
            'SELECT password FROM users',
            'port 3306/tcp open mysql',
            'CVE-2024-12345',
        ):
            self.assertEqual(mask(text)[0], text)

    # 右邊是一定要消失的值
    LEAKS = [
        ("\x1b[32mA123456789\x1b[0m", "A123456789"), ("\x1b[1mi12345", "i12345"), ("\x1b[32m0912345678", "0912345678"), (r"\u001b[31mAKIAABCDEFGH12345678", "AKIAABCD"),
        ("\x1b[32m4111111111111111\x1b[0m", "4111111"), ("%22AKIAABCDEFGH12345678%22", "AKIAABCD"), (r"x\nAKIAABCDEFGH12345678", "AKIAABCD"), (r"\n4111111111111111", "41111"),
        (r"\u0022A123456789\u0022", "A123456789"), ("Authorization%3A%20Bearer%20" + "ab12" * 6, "ab12ab12"), ("x%3Dsk-" + "Ab3" * 10, "Ab3Ab3"),
        ("define('DB_PASSWORD', 'S3cr!et,9');", "S3cr"), ("'password' => 'Zx9cvb'", "Zx9cvb"), ("userPassword=Zx9cvb", "Zx9cvb"), ("export PGPASSWORD=Zx9cvb", "Zx9cvb"),
        ("DB_PASS=Zx9cvb", "Zx9cvb"), ("ansible_ssh_pass=Zx9cvb", "Zx9cvb"), ("<password>Zx9cvb</password>", "Zx9cvb"), ('name="password"\r\n\r\nZx9cvb', "Zx9cvb"),
        ("password   : Zx9cvb", "Zx9cvb"), ("password:\tZx9cvb", "Zx9cvb"), ("密码:Zx9cvb", "Zx9cvb"), ("sshpass -p Zx9cvb ssh a@10.0.0.1", "Zx9cvb"),
        ("mysql -h 10.0.0.1 -uroot -pZx9cvb db", "Zx9cvb"), ("curl -u bob:Zx9cvb http://10.0.0.1", "Zx9cvb"), ("[+] CORP\\bob:Zx9cvb (Pwn3d!)", "Zx9cvb"),
        ("NTLM : 31d6cfe0d16ae931b73c59d7e0c089c0", "31d6cfe0"), ("-hashes :31d6cfe0d16ae931b73c59d7e0c089c0", "31d6cfe0"),
        ('{"password":"P@ss,w0rd9"}', "w0rd9"), ('{"password":"Ab&Zxcv 12;34"}', "Zxcv"), ('password="Ab&Zx cv1234"', "Zx cv"),
        ("token=" + "ab12" * 6, "ab12ab12"), ("JWT_SECRET=" + "ab12" * 6, "ab12ab12"), ("GITLAB_TOKEN: " + "ab12" * 6, "ab12ab12"), ("AccountKey=" + "ab12" * 6 + "==", "ab12ab12"),
        ('stripeSecretKey: "' + "ab12" * 6 + '"', "ab12ab12"), ('["Authorization","Bearer ' + "ab12" * 6 + '"]', "ab12ab12"), ("--api-key " + "ab12" * 6, "ab12ab12"),
        ('apiKey := "' + "ab12" * 6 + '"', "ab12ab12"), ("<api_key>" + "ab12" * 6 + "</api_key>", "ab12ab12"), ("Cookie: auth=" + "ab12" * 6, "ab12ab12"),
        ("api_key=" + "ab12" * 6 + ". 之後 " + "ab12" * 6, "ab12ab12"), ("grep:1:" + PEM.replace("\n", "\nk.pem:12:"), "MIIEow"), ("'" + PEM.replace("\n", "\\n'\n    '") + "'", "MIIEow"),
        (PEM.replace("/", "\\/"), "MIIEow"), (PEM.replace(" ", "%20").replace("\n", "%0A").replace("/", "%2F"), "MIIEow"),
        ("-----BEGIN PGP PRIVATE KEY BLOCK-----\nVersion: GnuPG v2 (GNU/Linux)\n\n" + "lQOYBF" * 12 + "\n-----END PGP PRIVATE KEY BLOCK-----", "lQOYBF"),
    ]

    def test_reported_leaks(self):
        for text, secret in self.LEAKS:
          with self.subTest(text[:60]):
            out, v = mask(text)
            self.assertNotIn(secret, out, text)
            tight = lambda s: s.replace('": "', '":"').replace('", "', '","')
            self.assertIn(tight(text), (tight(v.restore(out)), tight(v.restore_args(out))))

    def test_reported_false_positives(self):
        for text in ("template name", "template: base1", "contemplate this", '{"name":"系統設定"} 請到系統設定頁面', "PWD=/root/scan", "passwd:         files systemd",
                     "password: Enter", "password=FUZZ", "password=^PASS^", "password=../../etc/passwd", "password=changeme", "password=' OR 1=1--", "password=' OR '1'='1",
                     "SID: S-1-5-21-1004336348-1177238915-682003330-512", "http://127.0.0.1:80@evil.com/", "git@github.com:a/b.git", "icon@2x.png", "react@next.js",
                     "account_id=1000000001", "通過網路3號", "台中市政府網路", "max_tokens=4096000000000000001", "docker pull ghcr.io/a/b:v1.2@sha256:abc", '["username","password","email"]',
                     "token = self.make_token_v2_for_user(x)", "scp a.txt user@10.0.0.1:/tmp/12345678"):
          with self.subTest(text[:60]):
            self.assertEqual(mask(text)[0], text)

    def test_stored_value_is_what_was_written(self):
        for text, value in (("password=%22S3cr3tWinter%22&u=1", "S3cr3tWinter"), ("password=%27S3cr3tWinter%27", "S3cr3tWinter"),
                            ("password=%2522S3cr3tWinter%2522", "S3cr3tWinter"), ("\\u0022password\\u0022:\\u0022S3cr3tWinter\\u0022", "S3cr3tWinter"),
                            ("mysql -h10.0.0.1 -P3306 -uroot -pS3cr3tWinter", "S3cr3tWinter"), ("mysqldump -pS3cr3tWinter db", "S3cr3tWinter"),
                            ("[+] CORP\\nancy:S3cr3tWinter (Pwn3d!)", "S3cr3tWinter"), ("New-X -Password S3cr3tWinter", "S3cr3tWinter"),
                            ("IDENTIFIED BY 'S3cr3tWinter'", "S3cr3tWinter"), ("net user bob S3cr3tWinter /add", "S3cr3tWinter"),
                            ("nxc smb 10.0.0.1 -u bob -p S3cr3tWinter", "S3cr3tWinter"), ("DefaultPassword    REG_SZ    S3cr3tWinter", "S3cr3tWinter"),
                            ('[{"name":"api_key","value":"0123456789abcdef0123"}]', "0123456789abcdef0123"), ("SECRET_KEY_BASE=0123456789abcdef0123", "0123456789abcdef0123"),
                            ("password=App.Winter2025", "App.Winter2025"), ("password: config.Secret99", "config.Secret99"), ("password=test_Zx9cvbn", "test_Zx9cvbn"),
                            ("IDENTIFIED WITH mysql_native_password BY 'S3cr3tWinter'", "S3cr3tWinter"), ("rememberMe=0123456789abcdef0123", "0123456789abcdef0123"), ("connect.sid=s%3A0123456789abcdef0123", "s%3A0123456789abcdef0123")):
            with self.subTest(text):
                v = mask(text)[1]
                self.assertEqual(list(v.rev.values()), [value])
        body = {"password": "S3cr3tWinter", "api_key": HEXKEY, "session": "aabbccddeeff0011", "otp": "834512", "tel": "0223456789"}
        from urllib.parse import quote
        raw = json.dumps(body, separators=(",", ":"))
        for text in ("data=" + quote(raw), "data=" + quote(quote(raw)), "x " + raw.replace('"', "\\u0022")):
            out, v = mask(text)
            self.assertEqual(sorted(v.rev.values()), sorted(body.values()))
            self.assertEqual(v.restore(out), text)

    def test_escaped_newlines_and_hidden_characters(self):
        for text, value in (("Output:\\nAKIAABCDEFGH12345678\\n", "AKIAABCDEFGH12345678"), ("Credentials:\\npass: S3cr3tWinter\\n", "S3cr3tWinter"),
                            ("Users:\\namy.lin@corp.example.com", "amy.lin@corp.example.com"), ("[+] login ok\\npass: S3cr3tWinter\\n", "S3cr3tWinter"),
                            ("[+] done\\npass:S3cr3tWinter\\n", "S3cr3tWinter"), ("SMB 10.0.0.1 445 DC [+] CORP\\tom:S3cr3tWinter", "S3cr3tWinter"),
                            ("pass\x02word: S3cr3tWinter", "S3cr3tWinter"), ("pass\u200bword: S3cr3tWinter", "S3cr3tWinter"), ("api_key=0123456789\x02abcdef0123", "0123456789\x02abcdef0123"),
                            ('{"name":"pass\\u0002word","value":"S3cr3tWinter"}', "S3cr3tWinter"), ('{"password":"\\u0002S3cr3tWinter"}', "S3cr3tWinter"),
                            ("PASSWORD=S3cr3tWinter\x00HOME=/root", "S3cr3tWinter"), ("ana@banco.com.py", "ana@banco.com.py"), ("ana@bank.md", "ana@bank.md"),
                            ("session=2026-12-30-9f8e7d6c5b4a", "2026-12-30-9f8e7d6c5b4a")):
            with self.subTest(text):
                out, v = mask(text)
                self.assertEqual([x.strip("\x02") for x in v.rev.values()], [value])
        self.assertEqual(mask("C:\\new\\nancy.txt")[0], "C:\\new\\nancy.txt")

    def test_repeated_values_stay_fast(self):
        text = " ".join("sid=" + "9" * n for n in range(20, 120)) + " " + "9" * 20000
        t = time.process_time()
        out, v = mask(text)
        self.assertLess(time.process_time() - t, 3)
        self.assertEqual(v.restore(out), text)

    def test_more_false_positives(self):
        for text in ("SQL injection identified by scanner today", "the -Password parameter is", "nxc smb 10.0.0.1 -u bob -p passwords.txt", "password: settings.DB_PASSWORD",
                     "password = config.getPassword", "password=self.password)","nuclei -u 10.0.0.1:8080 -t cves", "ffuf -u target:8080/FUZZ", "docker run -u 1000:1000 x", "password = args.password", "password: process.env.DB_PASSWORD",
                     "password: SecretStr", "PASS: test_login", "session: 2026-12-30T09:12:34", "auth: oauth2-client-credentials", "nxc smb 10.0.0.1 && nmap -p 8080 x", "mysql -h x && nmap -p3306,3307 y",
                     "docker run -d mysql -p3306:3306", "scan (nuclei -u 10.0.0.1:8080), done", "nuclei -u 10.0.0.1:8080|tee x", "password=user.password", "password = form.password.data"):
            with self.subTest(text):
                self.assertEqual(mask(text)[0], text)

    def test_control_characters_cannot_disable_rules(self):
        for text, secret in (("api_key=\x02 0123456789abcdef0123", "0123456789"), ("密碼: \x02Zx9cvbn", "Zx9cvbn"), ("密碼: aaaa9\x02", "aaaa9"),
                             ('{"password": "ab\\u0002cd9 ef"}', "cd9"), ('{"pass\\u0002word": "x", "password": "Zx9cvbn"}', "Zx9cvbn")):
            out, v = mask(text)
            self.assertNotIn(secret, out)
            self.assertIn(text, (v.restore(out), v.restore_args(out), v.restore_args(out).replace("\x02", "\\u0002")))

    def test_value_is_exact_when_encoded_text_precedes_it(self):
        for text in ("name=%22i12345@b.com%22", r"a\ni12345@b.com"):
            self.assertEqual(mask(text)[1].rev["<EMAIL_1>"], "i12345@b.com")

    def test_json_user_list_is_fast(self):
        users = json.dumps([{"id": i, "name": f"u{i}", "email": f"user{i}@corp.example.com", "phone": f"09{i:08d}", "role": "x"} for i in range(1000)])
        t = time.process_time()
        out, v = mask(users)
        self.assertLess(time.process_time() - t, 6)
        self.assertNotIn("@corp", out)
        self.assertEqual(json.loads(v.restore_args(out)), json.loads(users))

    def test_restore_does_not_touch_look_alikes_or_break_commands(self):
        out, v = mask(PEM)
        p = next(iter(v.rev))
        cmd = {"cmd": f"[ -d .ssh ] || mkdir .ssh; echo '{p}' > k"}
        self.assertIn(v.rev[p], json.loads(v.restore_args(json.dumps(cmd)))["cmd"])
        out, v = mask("%3CEMAIL_1%3E a@b.com")
        self.assertEqual(v.restore(out), "%3CEMAIL_1%3E a@b.com")

    def test_ordinary_text_is_untouched(self):
        for text in ("https://vpn.acme.com.tw/login?id=1 10.1.2.3", "api_key = os.getenv('MY_KEY_12345678')", "token: $TOKEN",
                     "grep '-----BEGIN PRIVATE KEY-----' then many ordinary english words follow this line here", "A123456788",
                     "Authorization: Bearer <token>", "sha256 " + "ab12" * 16):
            self.assertEqual(mask(text)[0], text)

    def test_altered_placeholder(self):
        v = mask("k " + KEY + " 公司")[1]
        v.fwd["a&b c"], v.rev["<API_KEY_2>"] = "<API_KEY_2>", "a&b c"
        for got, want in (("%3CAPI_KEY_1%3E", KEY), ("<api_key_1>", KEY), ("&lt;API_KEY_1&gt;", KEY), ("%3cAPI_KEY_2%3e", "a%26b%20c")):
            self.assertEqual(v.restore(got), want)
        self.assertEqual(json.loads(v.restore_args('{"c":"\\u003cAPI_KEY_1\\u003e"}')), {"c": KEY})
        self.assertEqual(v.altered("<API_KEY_9> <OTHER_1>"), {"<API_KEY_9>"})

    def test_speed(self):
        for text in ("-----BEGIN PRIVATE KEY-----" * 9000, "secret_key: " * 20000, "eyJ" * 90000, "-----BEGIN PRIVATE KEY-----" + "\\n" * 100000,
                     "api_key" + " " * 200000, "authorization: bearer " * 10000, "a" * 300000, "0" * 300000, "\\" * 200000, "mysql " * 50000, "%22" * 90000, "\\n" * 100000, "[+]\\na:" * 40000, "[+] " * 70000, "password='" * 30000, "<a" * 100000, "a/" * 100000, "886" * 90000, "電話" * 100000, "02 " * 90000, "a." * 150000, "a@" * 100000, "://" * 90000, "a@" + "b." * 100000):
            t = time.process_time()
            mask(text)
            self.assertLess(time.process_time() - t, 3, text[:30])


class Wire(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.dir.name) / "l.db", 50)
        self.seen, self.replies = [], []

        def gpu(request):
            self.seen.append(request)
            args = self.replies.pop(0) if self.replies else None
            msg = {"role": "assistant", "content": "ok"} if args is None else {"role": "assistant", "content": None, "tool_calls": [
                {"id": "c", "type": "function", "function": {"name": "sh", "arguments": args}}]}
            return httpx.Response(200, json={"choices": [{"index": 0, "message": msg, "finish_reason": "stop"}]})
        self.rules = RuleFile(ROOT / "rules-artex.toml")
        self.proxy = Proxy({"upstream": {"base_url": "http://gpu/v1", "passthrough_key": True}, "gateway": {}, "agents": {}}, self.rules, self.store)
        self.proxy.http = httpx.AsyncClient(transport=httpx.MockTransport(gpu))
        self.c = httpx.AsyncClient(transport=httpx.ASGITransport(self.proxy.app), base_url="http://gw", headers={"Authorization": "Bearer litellm-key"})

    async def asyncTearDown(self):
        await self.c.aclose()
        await self.proxy.http.aclose()
        self.store.db.close()
        self.dir.cleanup()

    async def post(self, content):
        r = await self.c.post("/v1/chat/completions", json={"model": "m", "messages": [{"role": "user", "content": content}],
                              "tools": [{"type": "function", "function": {"name": "sh", "parameters": {"type": "object"}}}]})
        return r, self.store.get(r.headers["x-trace-id"])

    async def test_key_is_forwarded_and_not_logged(self):
        self.replies = ['{"c":"curl -H \'X-Key: <API_KEY_1>\' https://acme.com.tw"}']
        r, row = await self.post(f"{KEY} https://acme.com.tw {ID}")
        self.assertEqual(self.seen[0].headers["authorization"], "Bearer litellm-key")
        sent = self.seen[0].content.decode()
        self.assertIn("https://acme.com.tw", sent)
        self.assertNotIn(KEY, sent + json.dumps(row))
        self.assertNotIn(ID, sent + json.dumps(row))
        self.assertIn(KEY, r.json()["choices"][0]["message"]["tool_calls"][0]["function"]["arguments"])
        self.assertEqual((await self.c.post("/v1/chat/completions", json={"messages": []}, headers={"Authorization": ""})).status_code, 401)

    async def test_check_failure_passes_through_without_logging_the_original(self):
        class Boom:
            error = None

            @property
            def rules(self):
                raise RuntimeError("壞掉 " + KEY)
        self.proxy.rules = Boom()
        r, row = await self.post(KEY)
        self.assertEqual(r.status_code, 200)
        self.assertIn(KEY, self.seen[0].content.decode())
        self.assertTrue(row["error"].startswith("檢查出錯"))
        self.assertEqual(row["status"], "ok")
        self.assertNotIn(KEY, json.dumps(row))

    async def test_hostile_input_cannot_switch_the_filter_off(self):
        text = '{"messages": [{"role": "user", "content": "%s"}, {"role": "tool", "content": [%s]}]}'
        body = text % (KEY, '{"type":"text","d":' * 3000 + "1" + "}" * 3000)
        r = await self.c.post("/v1/chat/completions", content=body)
        self.assertEqual(r.status_code, 200)
        self.assertNotIn(KEY, self.seen[-1].content.decode())
        n = len(self.seen)
        r = await self.c.post("/v1/chat/completions", content=text % (KEY, "[" * 500000 + "]" * 500000))
        self.assertTrue(r.status_code == 400 or KEY not in self.seen[-1].content.decode())
        # 一個字串檢查失敗,不影響其他的
        good = Masker.text
        try:
            Masker.text = lambda m, s, *a: 1 / 0 if s == "bad" else good(m, s, *a)
            r = await self.c.post("/v1/chat/completions", json={"messages": [{"role": "user", "content": KEY}, {"role": "user", "content": "bad"}]})
        finally:
            Masker.text = good
        self.assertGreater(len(self.seen), n)
        self.assertNotIn(KEY, self.seen[-1].content.decode())
        self.assertIn("有一部分", self.store.get(r.headers["x-trace-id"])["error"])

    async def test_broken_rule_file_at_start_passes_through(self):
        p = Path(self.dir.name) / "r.toml"
        p.write_text("[rule")
        self.proxy.rules = RuleFile(p)
        r, row = await self.post("hi")
        self.assertEqual((r.status_code, "檢查出錯" in row["error"]), (200, True))

    async def test_unknown_placeholder_is_retried_then_handed_over(self):
        self.replies = ['{"c":"<API_KEY_7>"}'] * 3
        r, row = await self.post(KEY)
        self.assertEqual((r.status_code, len(self.seen)), (200, 3))
        self.assertIn("照原樣", row["error"])
