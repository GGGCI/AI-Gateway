"""網域代號化:ebank.bank.com.tw -> sk7f3qz.tm2x9hc.masked。IP 不動。

s 開頭是子網域、t 開頭是註冊網域,模型看得出哪些主機屬於同一個目標,
自己組出 admin.tm2x9hc.masked 也能還原。

Agent 會依還原結果對目標動手,所以寧可還原失敗也不能還原錯:
- 代號是隨機碼並存檔,同一個代號永遠指同一個網域,也猜不到別的。
- 只還原這次 request 自己換過的代號。原文裡本來就有的、其他任務的一律不動。
"""
import base64
import bisect
import os
import re
import secrets
import sqlite3

ALPHABET = "bcdfghjkmnpqrstvwxz23456789"
CODE = f"[{ALPHABET}]{{6}}"
LABEL = r"[A-Za-z0-9_](?:[A-Za-z0-9_-]{0,61}[A-Za-z0-9_])?"

# 主機名可能緊接在編碼或終端機顏色碼後面,要先吃掉,否則 %2Febank 會變成 2Febank
LEFT = (r"(?:(?:\x1b|\\(?:x1[Bb]|u001[Bb]|033|e))\[[0-9;?]*[A-Za-z]|%(?:25)*[0-9A-Fa-f]{2}"
        r"|\\(?:u[0-9A-Fa-f]{4}|x[0-9A-Fa-f]{2}|[0-7]{3})|(?<!\\)\\[nrtbf]|(?<![A-Za-z0-9_-]))")
# 點的各種寫法:regex 跳脫、URL 編碼、[.]、HTML 實體、(dot)
DOTS = (r"\.", r"\\+\.", r"%(?:25)*2[Ee]", r"\[\.\]", r"\\+(?:x|u00)2[Ee]", r"&(?:#46|#[Xx]2[Ee]|period);", r"[\[(](?:dot|DOT)[\])]", r"\(\.\)")
DOT = re.compile("|".join(DOTS))
RUNS = [re.compile(rf"{LEFT}({LABEL}(?P<sep>{d}){LABEL}(?:(?P=sep){LABEL})*)(?![A-Za-z0-9_-])") for d in DOTS]
URL = re.compile(rf"(?::|%(?:25)*3[Aa])(?:\\*/|%(?:25)*2[Ff]){{2}}(?:[^\s/@\"'<>]{{1,200}}@)?({LABEL}(?:(?:{DOT.pattern}){LABEL})*)(?![A-Za-z0-9_-])")
LDAP = re.compile(rf"\bDC=({LABEL}(?P<sep>, ?DC=){LABEL}(?:(?P=sep){LABEL})*)(?![A-Za-z0-9_-])", re.I)
# ++ 不回溯:很長的 base64 才不會變成平方級耗時
WORDS = re.compile(r"(?<![A-Za-z0-9])[A-Za-z0-9]++(?:[._-]++[A-Za-z0-9]++)+")

SEP = r"(?:\\+\.|%(?:25)*2E|\\+(?:x|u00)2E|\[\.\]|&(?:#46|#x2E|period);|[\[(]dot[\])]|\(\.\)|, ?DC=|[._-])"
TOKEN = re.compile(rf"(?:s({CODE})({SEP}))?t({CODE})({SEP})masked", re.I)
CODELIKE = re.compile(rf"[st]{CODE}(?={SEP}(?:t{CODE}|masked))", re.I)
B64 = re.compile(r"(?<![A-Za-z0-9+/_-])[A-Za-z0-9+/_-]{20,}={0,2}")
HEX = re.compile(r"(?<![0-9A-Za-z])(?:[0-9a-f]{2}){12,}(?![0-9A-Za-z])", re.I)
IPV4 = re.compile(r"\d{1,3}(?:\.\d{1,3}){3}")

# 不在 URL 裡的網域靠 TLD 判斷,才不會把 main.go、config.json 當網域
TLDS = set("""com net org edu gov mil int arpa biz info name pro mobi asia bank finance insurance money pay
app dev cloud tech online site website shop store xyz top club live vip digital network systems services solutions
io ai co me tv cc ws gg ly
tw cn hk mo jp kr sg my th vn ph id in au nz us uk ca eu de fr nl be ch at it es pt se no fi dk pl cz ru ua tr br mx ar za ae il
local internal intranet intra corp lan home localdomain priv private test example invalid onion""".split())
SECOND = {"com", "org", "net", "gov", "edu", "idv", "co", "ac", "or", "ne", "go", "gob", "mil", "game", "ebiz", "club"}
# 程式碼裡常見、長得像網域的寫法。只影響不在 URL 裡、沒見過的名字。
CODE_TLDS = {"net", "io", "id", "name", "app", "me", "info", "in", "is", "it", "to", "test", "home", "local", "live", "private"}
CODE_WORDS = set("""asp vb ado system java javax socket self this user users u req request res response os sys document window
node module process config data item obj row event e x t a b c i p s""".split())
FILE_TLDS = {"pl", "cc"}
# 掃描工具的佔位字。換成代號的話模型看不懂,還原時大小寫也不能變
SLOT = re.compile(r"FUZ\d?Z|HFUZZ|W\d|SUB|SUBDOMAIN|HOST|HOSTNAME|TARGET|DOMAIN|USER|PARAM|WORD|PAYLOAD")


def is_suffix(labels):
    """com、com.tw 這種公用尾碼不是任何人的網域。"""
    if len(labels) == 1:
        return labels[0] in TLDS
    return len(labels) == 2 and len(labels[1]) == 2 and labels[1].isalpha() and labels[0] in SECOND


def base_of(labels):
    n = 3 if len(labels) > 2 and is_suffix(labels[-2:]) else 2
    return ".".join(labels[-n:])


def allowed(host, allow):
    return any(host == d or host.endswith("." + d) for d in allow)


def generic(words):
    """比對整段都由通用字組成的名稱:vpn、mail01、dev-api。hr-portal 只要有一個字不在清單裡就不算。"""
    if not words:
        return None
    w = "(?:" + "|".join(map(re.escape, sorted(words, key=len, reverse=True))) + r")\d{0,3}"
    w = f"(?>{w})"  # 不回溯:db 和 db1 都在清單裡時才不會變成指數級耗時
    return re.compile(rf"{w}(?:[-_](?>{w}|\d{{1,3}}))*", re.I)


def norm(s):
    return re.sub(r"[._-]", ".", s)


class HostMap:
    """代號對照表。path 為 None 時只在記憶體。"""

    def __init__(self, path=None):
        self.db, self.code, self.value, self.known, self.first = None, {}, {}, {}, set()
        if path:
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            os.close(os.open(path, os.O_CREAT | os.O_RDWR, 0o600))
            self.db = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
            self.db.execute("PRAGMA journal_mode=WAL")  # 一次出現幾千個新主機名時,才不會每筆都等磁碟
            self.db.execute("PRAGMA synchronous=NORMAL")
            self.db.execute("CREATE TABLE IF NOT EXISTS code (code TEXT PRIMARY KEY, value TEXT, UNIQUE (code, value))")
            for code, value in self.db.execute("SELECT code, value FROM code"):
                self._load(code, value)

    def _load(self, code, value):
        self.code[code[0], value], self.value[code] = code, value
        if code[0] == "t" and "." in value:
            self.known[norm(value)] = value
            self.first.add(re.split(r"[._-]", value)[0])

    def get(self, kind, value):
        if (kind, value) not in self.code:
            code = kind + "".join(secrets.choice(ALPHABET) for _ in range(6))
            while code in self.value:
                code = kind + "".join(secrets.choice(ALPHABET) for _ in range(6))
            if self.db:  # 先落地再使用
                self.db.execute("INSERT INTO code VALUES (?, ?)", (code, value))
            self._load(code, value)
        return self.code[kind, value]

    def fork(self):
        """只在記憶體的複本,給測試頁用。"""
        new = HostMap()
        for code, value in self.value.items():
            new._load(code, value)
        return new


class HostView:
    """一個 request 的視角:記住換過哪些代號,回覆時只還原這些。"""

    def __init__(self, hosts=None):
        self.map = hosts or HostMap()
        self.used, self.seen, self.keep, self.names = set(), set(), None, []

    # ---- 送出前 ----

    def _token(self, parts, sep, var=False, sep1=None):
        """parts 是照原文大小寫切開的各段,var 表示前面有 $(shell 變數)。"""
        keep = []
        while len(keep) < 5 and len(parts) > 2 and (var or SLOT.fullmatch(parts[0])) and not is_suffix([x.lower() for x in parts[1:]]):
            keep.append(parts[0])
            parts, var = parts[1:], False
        upper = "".join(parts).isupper()
        labels = [x.lower() for x in parts]
        # 登記過的網域最多三段,只看尾端,很長的輸入才不會變成平方級耗時
        base = next((b for i in range(max(0, len(labels) - 4), len(labels) - 1)
                     if ("t", b := ".".join(labels[i:])) in self.map.code), base_of(labels))
        sub = parts[:len(parts) - base.count(".") - 1]
        if [x.lower() for x in sub] == ["www"]:  # 不洩漏什麼,留著給模型看;照原樣保留
            keep, sub = keep + sub, []
        n = 0  # vpn、jenkins 這類通用名稱也是。限制段數,惡意的長字串才不會拖慢
        while self.keep and n < min(len(sub), 5) and self.keep.fullmatch(sub[n]) and not any(x.search(sub[n]) for x in self.names):
            n += 1
        keep, sub = keep + sub[:n], sub[n:]
        sub = ".".join(sub)
        codes = ([self.map.get("s", sub.lower() if upper else sub)] if sub else []) + [self.map.get("t", base)]
        self.used.update(codes)
        self.seen.add(".".join(labels))
        # sep1 是子網域和註冊網域之間的寫法,可能和後面不同,例如 ebank%2eacme.com
        out = (codes[0] + (sep1 or sep) if sub else "") + codes[-1] + sep + "masked"
        return "".join(k + (sep1 or sep) for k in keep) + (out.upper() if upper else out)

    def find(self, text, allow, keep=None, names=()):
        """回傳 (起點, 終點, 代號)。keep 是 generic() 的結果。"""
        self.keep, self.names = keep, names
        out, taken = [], []

        def add(a, b, sep=".", parts=None, sep1=None):
            i = bisect.bisect(taken, (a, b))
            if (i and taken[i - 1][1] > a) or (i < len(taken) and taken[i][0] < b):
                return
            taken.insert(i, (a, b))
            out.append((a, b, self._token(parts or text[a:b].split(sep), sep, text[a - 1:a] == "$", sep1)))

        for m in URL.finditer(text):
            parts, dots = DOT.split(m.group(1)), DOT.findall(m.group(1))
            end = m.end(1)
            if len(set(dots)) > 1:  # 前半段自己就是完整網域時只取前半,否則整段一起換,避免漏掉
                n = next(i for i, d in enumerate(dots) if d != dots[0])
                head = [x.lower() for x in parts[:n + 1]]
                if head[-1] in TLDS and not is_suffix(head):
                    parts, dots = parts[:n + 1], dots[:n]
                    end = m.start(1) + sum(map(len, parts + dots))
            host = ".".join(parts).lower()
            if not (IPV4.fullmatch(host) or host == "localhost" or TOKEN.search(host) or is_suffix(host.split("."))
                    or allowed(host, allow)):
                add(m.start(1), end, dots[-1] if dots else ".", parts, dots[0] if dots else None)
        for dot, rx in zip(DOTS, RUNS):
            if not re.search(f"[A-Za-z0-9_](?:{dot})", text):
                continue
            for m in rx.finditer(text):
                a, b, sep = *m.span(1), m.group("sep")
                a = self._fix_escape(text, a, b, sep)
                orig = text[a:b]
                labels = orig.lower().split(sep.lower())
                host = ".".join(labels)
                if (labels[-1] in TLDS and not is_suffix(labels) and not IPV4.fullmatch(host)
                        and not allowed(host, allow) and not self._looks_like_code(text, a, b, orig, labels)):
                    add(a, b, sep, re.split(re.escape(sep), orig, flags=re.I))
        for m in LDAP.finditer(text):
            parts = re.split(re.escape(m.group("sep")), m.group(1), flags=re.I)
            if not is_suffix([x.lower() for x in parts]):
                add(*m.span(1), m.group("sep"), parts)
        self._find_known(text, allow, add)
        return out

    def _fix_escape(self, text, a, b, sep):
        r"""\nas.x.com 可能是換行 + as,也可能是 UNC 的 nas。看哪個主機在別處出現過。"""
        def seen(i):
            return text[i:b].lower().replace(sep.lower(), ".") in self.seen
        if text[a - 2:a - 1] == "\\" and text[a - 1:a] in tuple("nrtbf") and not seen(a) and seen(a - 1):
            return a - 1
        if text[a - 1:a] == "\\" and text[a] in "nrtbf" and not seen(a) and seen(a + 1):
            return a + 1
        return a

    def _looks_like_code(self, text, a, b, orig, labels):
        tld = labels[-1]
        if ".".join(labels) in self.seen or ("t", base_of(labels)) in self.map.code or text[a - 1:a] == "@":
            return False
        if tld in FILE_TLDS:
            return len(labels) == 2
        if tld not in CODE_TLDS:
            return False
        mixed_tld = not orig.isupper() and not orig[-len(tld):].islower()
        return text[b:b + 1] == "(" or mixed_tld or (len(labels) == 2 and labels[0] in CODE_WORDS)

    def _find_known(self, text, allow, add):
        """已登記的網域夾在檔名或更長的字串裡,例如 ebank.acme.com_443.txt、acme_com。"""
        if not self.map.first:
            return
        for m in WORDS.finditer(text):
            words = [w.span() for w in re.finditer(r"[A-Za-z0-9]+", m.group())]
            low = m.group().lower()
            names = [low[x:y] for x, y in words]
            i = 0
            while i < len(names) - 1:
                hit = None
                if names[i] in self.map.first:
                    for j in range(min(len(names), i + 10), i + 1, -1):
                        value = self.map.known.get(".".join(names[i:j]))
                        if value is None:
                            continue
                        got = low[words[i][0]:words[j - 1][1]]
                        sep = next((s for s in "._-" if got == value.replace(".", s)), None)
                        if sep and not allowed(value, allow):
                            hit = (j, sep)
                            break
                if not hit:
                    i += 1
                    continue
                j, sep = hit
                a, b = words[i][0], words[j - 1][1]
                if sep == "." and m.group()[a - 1:a] == ".":  # 前面的子網域一起換
                    for part in reversed(m.group()[max(0, a - 250):a - 1].split(".")):
                        if not re.fullmatch(LABEL, part):
                            break
                        a -= len(part) + 1
                add(m.start() + a, m.start() + b, sep)
                i = j

    # ---- 收回後 ----

    def restore(self, text):
        if "masked" in text.lower():
            text = TOKEN.sub(self._one, text)
        text = B64.sub(self._b64, text)
        return HEX.sub(self._hex, text)

    def _one(self, m):
        s, sep1, t, sep2 = m.groups()
        if s and sep1 != sep2 and (sep1 in "-_" or sep2 in "-_"):
            return m.group()  # s-t.masked 會變成 ebank-acme.com,是別人的網域。留給 leftover 要求重寫
        up = m.group().isupper()
        t = "t" + t.lower()
        if t not in self.used or (s and "s" + s.lower() not in self.used):
            return m.group()
        base = self.map.value[t]
        sub = self.map.value["s" + s.lower()] if s else ""
        if up:
            base, sub = base.upper(), sub.upper()
        return (sub.replace(".", sep1) + sep1 if s else "") + base.replace(".", sep2)

    def _plain(self, raw):
        """解開後的內容有代號才還原,沒有就回傳 None。"""
        if b"masked" not in raw.lower():
            return None
        old = raw.decode("latin-1")
        new = TOKEN.sub(self._one, old)
        return None if new == old else new.encode("latin-1")

    def _b64(self, m):
        def one(s):
            body = s.rstrip("=")
            alt = b"-_" if "-" in body or "_" in body else b"+/"
            try:
                raw = base64.b64decode(body + "=" * (-len(body) % 4), altchars=alt, validate=True)
            except ValueError:
                return None
            new = self._plain(raw)
            if new is None:
                return None
            enc = base64.b64encode(new, altchars=alt).decode()
            return enc if s != body or len(body) % 4 == 0 else enc.rstrip("=")
        whole = one(m.group())
        return whole or "/".join(one(p) or p if len(p) >= 20 else p for p in m.group().split("/"))

    def _hex(self, m):
        new = self._plain(bytes.fromhex(m.group()))
        return m.group() if new is None else new.hex().upper() if m.group().isupper() else new.hex()

    def leftover(self, text):
        """還原後仍殘留的代號。"""
        low = text.lower()
        return {m.group() for m in CODELIKE.finditer(text)} | ({c for c in self.used if c in low} if self.used else set())
