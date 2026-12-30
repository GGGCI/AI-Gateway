"""規則載入、比對、代號替換與還原。"""
import bisect
import html
import json
import re
import tomllib
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

from . import ner
from .hosts import HostView, generic

# 全形 ASCII 轉半形。一對一轉換,所以比對到的位置可以直接用在原文上。
HALF = {c: c - 0xFEE0 for c in range(0xFF01, 0xFF5F)} | {0x3000: 0x20}
PLACEHOLDER = re.compile(r"<[A-Z][A-Z0-9_]*_\d+>")
# 模型改寫過的代號:URL 編碼、JSON 跳脫、HTML 實體、小寫
LOOSE = re.compile(r"(<|%3C|(?<!\\)\\++u003c|&lt;)([A-Z][A-Z0-9_]*_\d+)(>|%3E|\\+u003e|&gt;)", re.I)
# 比對前先解開的寫法:顏色碼、\\n、%22、\\u0022
CODED = re.compile(r"(?:\x1b|\\(?:x1b|u001b|033|e))\[[0-9;?]{0,20}[A-Za-z]|\\u00(?:22|27|3c|3e|3d|26)|(?<![^A-Za-z][A-Za-z]:)(?<!^[A-Za-z]:)\\[nrt]|\x00"
                   r"|%(?:25)?(?:0A|0D|20|22|27|3A|3C|3D|3E|5B|5D|7B|7D)", re.I)
# API 自己的欄位,換掉的話 GPU 會看不懂
STRUCT = {"role", "type", "id", "tool_call_id", "tool_choice", "finish_reason"}
CONTEXT_CHARS = 20
LOGIN = re.compile(r"(?i)(?![nrt](?:pass|pwd|sid|otp|cvv|session|token|secret|api|user|dob|plate|key|e?mail|name|phone|tel)[a-z0-9_-]*:)[A-Z0-9_.$-]{1,40}:(?=\S)")
DOMAIN = re.compile(r"\[\+\] +[A-Za-z0-9_.-]{1,40}$")
END = "\x02"  # 標出 JSON 欄位值的頭尾
# 看不見的字元換成 \0,比對時當成不存在,塞在「pass|word」中間也認得出來。留下 tab、換行和顏色碼的 ESC。
# 原文的 \0 當成空白:/proc/*/environ 用它分隔欄位
CONTROL = {c: "\0" for c in (*range(1, 32), 127, 0xAD, *range(0x200B, 0x2010), 0x2060, 0xFEFF) if c not in (9, 10, 13, 27)} | {0: " "}


def decode(raw):
    """解開後的文字,和把其中一段換算回 raw 位置的函式。"""
    text, at, spans, pos, size = [], [], [], 0, 0
    for m in CODED.finditer(raw):
        a, b = m.span()
        s = m.group().lower()
        if len(s) == 2 and LOGIN.match(raw, a + 1) and DOMAIN.search(raw, max(0, a - 60), a):
            continue  # [+] CORP\\nancy:密碼 的 \\n 是帳號開頭,不是換行
        c = "" if s == "\0" else {"n": "\n", "r": " ", "t": "\t"}[s[1]] if len(s) == 2 else " " if "[" in s else chr(int(s[-2:], 16)).replace("\r", " ")
        text += [raw[pos:a], c]
        at += [size, size + a - pos]
        spans += [(pos, 0), (a, b)]  # 原文片段、解開的一個字
        size += a - pos + len(c)
        pos = b
    if not at:
        return raw, lambda a, b: (a, b)
    text.append(raw[pos:])
    at.append(size)
    spans.append((pos, 0))

    def one(p):
        n = bisect.bisect_right(at, p) - 1
        a, b = spans[n]
        return (a, b) if b else (a + p - at[n], a + p - at[n] + 1)
    return "".join(text), lambda a, b: (one(a)[0], one(b - 1)[1])


def tw_id(s):
    s = s.upper()
    n = dict(zip("ABCDEFGHJKLMNPQRSTUVXYWZIO", range(10, 36)))[s[0]]
    d = [int(c) if c.isdigit() else ord(c) - 65 for c in s[1:]]  # 舊式居留證第二碼是 A-D,等於 0-3
    return (n // 10 + n % 10 * 9 + sum(x * w for x, w in zip(d, (8, 7, 6, 5, 4, 3, 2, 1, 1)))) % 10 == 0


def tw_tax_id(s):
    total = sum(sum(divmod(int(c) * w, 10)) for c, w in zip(s, (1, 2, 1, 2, 1, 2, 4, 1)))
    return total % 5 == 0 or (s[6] == "7" and (total + 1) % 5 == 0)


def luhn(s):
    d = [int(c) for c in s if c.isdigit()][::-1]
    return (sum(d[::2]) + sum(sum(divmod(x * 2, 10)) for x in d[1::2])) % 10 == 0


CHECKS = {"tw_id": tw_id, "tw_tax_id": tw_tax_id, "luhn": luhn}
DETECTORS = ("ckip-base", "ckip-tiny", "hosts")


@dataclass
class Rule:
    name: str
    label: str
    action: str
    regex: re.Pattern | None
    check: str | None
    context: list
    detector: ner.Ner | None = None
    hosts: bool = False
    allow: tuple = ()
    keep: re.Pattern | None = None
    terms: bool = False

    @property
    def partial(self):
        """靠前後文認出來的值(api_key=...)。同一個值單獨出現時也要換。"""
        return bool(self.regex) and "value" in self.regex.groupindex

    def find(self, text):
        if self.detector:
            yield from self.detector.find(text)
            return
        for m in self.regex.finditer(text):
            g = "value" if "value" in self.regex.groupindex else 0
            a, b = m.span(g)
            if a == b or (self.check and not CHECKS[self.check](m.group(g))):
                continue
            if self.context:
                near = text[max(0, a - CONTEXT_CHARS):b + CONTEXT_CHARS].lower()
                if not any(c in near for c in self.context):
                    continue
            yield a, b


def parse_rules(raw):
    if set(raw) != {"rule"} or not raw["rule"]:
        # 空檔案多半是編輯到一半或拼錯。當成錯誤,才不會在沒有 filter 的狀態下照送。
        raise ValueError("檔案裡沒有任何 [[rule]],或有拼錯的區塊名稱")
    rules, seen = [], set()
    for i, r in enumerate(raw.get("rule", []), 1):
        name = r.get("name", "")
        where = f"第 {i} 條規則 {name}"
        unknown = set(r) - {"name", "label", "action", "pattern", "terms", "check", "context", "detector", "allow", "keep"}
        if unknown:
            raise ValueError(f"{where}:不認得的欄位 {', '.join(sorted(unknown))}")
        if not re.fullmatch(r"[A-Z][A-Z0-9_]{0,40}", name):
            raise ValueError(f"{where}:name 只能用大寫英數和底線,41 字以內")
        if name in seen:
            raise ValueError(f"{where}:name 重複")
        seen.add(name)
        if r.get("action") not in ("mask", "block", "observe"):
            raise ValueError(f"{where}:action 要是 mask、block 或 observe")
        if sum(k in r for k in ("pattern", "terms", "detector")) != 1:
            raise ValueError(f"{where}:pattern、terms、detector 要剛好寫一個")
        if "detector" in r:
            if r["detector"] not in DETECTORS:
                raise ValueError(f"{where}:detector 要是 {' 或 '.join(DETECTORS)}")
            if "check" in r or "context" in r:
                raise ValueError(f"{where}:detector 不能搭配 check 或 context")
            if r["detector"] == "hosts":
                if r["action"] != "mask":
                    raise ValueError(f"{where}:hosts 只支援 mask")
                allow = tuple(d.lower().strip(".") for d in r.get("allow", []))
                if not all(allow):
                    raise ValueError(f"{where}:allow 不能有空字串")
                keep = r.get("keep", [])
                if not isinstance(keep, list) or not all(isinstance(w, str) and re.fullmatch(r"[A-Za-z][A-Za-z0-9]*", w) for w in keep):
                    raise ValueError(f"{where}:keep 要是單字的清單,只能用英文字母和數字")
                rules.append(Rule(name, r.get("label", name), "mask", None, None, [], None, True, allow, generic(keep)))
                continue
            try:
                model = ner.load(r["detector"])
            except Exception as e:
                raise ValueError(f"{where}:模型載入失敗 {e}") from e
            rules.append(Rule(name, r.get("label", name), r["action"], None, None, [], model))
            continue
        if "allow" in r or "keep" in r:
            raise ValueError(f"{where}:allow 和 keep 只能搭配 detector = \"hosts\"")
        if r.get("check") and r["check"] not in CHECKS:
            raise ValueError(f"{where}:沒有 {r['check']} 這個 check")
        try:
            if "terms" in r:
                terms = sorted((t.translate(HALF) for t in r["terms"]), key=len, reverse=True)
                if not terms or not all(t.strip() for t in terms):
                    raise ValueError(f"{where}:terms 不能是空的")
                rx = re.compile("|".join(map(re.escape, terms)), re.I)
            else:
                rx = re.compile(r["pattern"])
        except re.error as e:
            raise ValueError(f"{where}:regex 錯誤 {e}") from e
        context = [c.translate(HALF).lower() for c in r.get("context", [])]
        rules.append(Rule(name, r.get("label", name), r["action"], rx, r.get("check"), context, terms="terms" in r))
    return rules


class RuleFile:
    def __init__(self, path):
        self.path, self.stamp, self.error = Path(path), None, None
        self._rules = []
        self.rules
        if self.error:  # 照使用者的決定:檢查出錯時放行。介面和 log 會顯示
            print(f"注意:規則檔有錯,目前沒有任何過濾。{self.path}: {self.error}", flush=True)

    @property
    def rules(self):
        try:
            st = self.path.stat()
            stamp = (st.st_mtime_ns, st.st_size)
            if stamp != self.stamp:
                self.stamp = stamp
                self._rules = parse_rules(tomllib.loads(self.path.read_text("utf-8")))
                self.error = None
        except (OSError, ValueError, TypeError, AttributeError) as e:
            self.error = str(e)
        return self._rules


class Vault:
    """真實值與代號的對照表,只存在記憶體。網域另外由 hosts 管,會存檔。"""

    def __init__(self, hosts=None):
        self.hosts = HostView(hosts)
        self.fwd, self.rev, self.count = {}, {}, {}
        self.index = {}  # 規則 -> 開頭長度 -> 開頭幾個字 -> 全長 -> 值
        self.literal = set()  # 原文本來就有、長得像代號的字串

    def for_request(self):
        """同一個 session 共用對照表,但網域代號只認這個 request 換過的。"""
        new = Vault(self.hosts.map)
        new.fwd, new.rev, new.count = self.fwd, self.rev, self.count
        new.index = self.index
        return new

    def known(self, name, text, short):
        """這條規則換過的值在 text 裡的位置。用開頭幾個字查表,值再多也不會變慢。"""
        for size, table in self.index.get(name, {}).items():
            if size < short:
                continue
            for i in range(len(text) - size + 1):
                found = table.get(text[i:i + size])
                for n in sorted(found, reverse=True) if found else ():
                    v = text[i:i + n]
                    # 太短的英數字到處都是,不能單獨拿來換。中文姓名三個字就夠特別
                    if v in found[n] and (size >= 12 or not v.isascii()):
                        yield i, i + n
                        break  # 只取最長的,不然重複的字會產生大量命中

    def placeholder(self, name, value, avoid):
        if value not in self.fwd:
            while True:
                self.count[name] = n = self.count.get(name, 0) + 1
                p = f"<{name}_{n}>"
                if p not in avoid:  # 原文剛好有一樣的字串就跳號
                    break
            self.fwd[value], self.rev[p] = p, value
            v = value.translate(CONTROL).translate(HALF)
            self.index.setdefault(name, {}).setdefault(min(len(v), 12), {}).setdefault(v[:12], {}).setdefault(len(v), set()).add(v)
        return self.fwd[value]

    def restore(self, text, in_json=False):
        def sub(m):
            v = self.rev.get(m.group())
            if v is None:
                return m.group()
            return json.dumps(v, ensure_ascii=False)[1:-1] if in_json else v

        def loose(m):
            v = None if m.group() in self.literal else self.rev.get(f"<{m.group(2).upper()}>")
            if v is None:
                return m.group()
            left = m.group(1).lower()
            v = quote(v, safe="") if left == "%3c" else html.escape(v) if left == "&lt;" else v
            return json.dumps(v, ensure_ascii=False)[1:-1] if in_json or "u003c" in left else v
        return self.hosts.restore(LOOSE.sub(loose, PLACEHOLDER.sub(sub, text)))

    def restore_args(self, text, nested=False):
        """還原 tool call 參數。"""
        if not any(f"<{m.group(2).upper()}>" in self.rev for m in LOOSE.finditer(text)):
            return self.hosts.restore(text)  # 網域不含特殊字元,直接換,JSON 排版不動

        # 其他值可能含引號或反斜線,先解開 JSON 再換
        def walk(v):
            if isinstance(v, str):
                return self.restore_args(v, True) if v.lstrip()[:1] in ("{", "[") else self.restore(v)
            if isinstance(v, list):
                return [walk(x) for x in v]
            if isinstance(v, dict):
                return {self.restore(k): walk(x) for k, x in v.items()}
            return v
        try:
            data = json.loads(text, object_pairs_hook=_no_dup)
            new = walk(data)
            return text if new == data else json.dumps(new, ensure_ascii=False)
        except (ValueError, RecursionError):
            return self.restore(text, not nested)  # [ -d x ] && ... 只是長得像 JSON 的指令

    def altered(self, text):
        """還原後仍殘留、名稱是這個 session 發過的代號。"""
        return {m.group() for m in LOOSE.finditer(text)
                if m.group(2).upper().rsplit("_", 1)[0] in self.count and m.group() not in self.literal}

    def unknown(self, text):
        """text 還原後仍無法辨識的代號。"""
        return sorted((set(PLACEHOLDER.findall(text)) - set(self.rev)) | self.hosts.leftover(self.restore(text)))


def _no_dup(pairs):
    d = dict(pairs)
    if len(d) != len(pairs):
        raise ValueError("duplicate key")
    return d


class Masker:
    """處理一個 request。結果的 hits 不含真實值。"""

    def __init__(self, rules, vault, avoid=""):
        self.rules, self.vault = rules, vault
        vault.literal = {m.group() for m in LOOSE.finditer(avoid)}
        self.avoid = {f"<{m.group(2).upper()}>" for m in LOOSE.finditer(avoid)}
        # 公司名稱剛好也是通用名稱時(oracle、nexus),以公司名稱為準
        self.names = [r.regex for r in rules if r.terms]
        self._hits, self.errors = {}, set()

    @property
    def hits(self):
        return list(self._hits.values())

    def run(self, fn, value):
        """fn 是 self.text 或 self.body。

        模型看上下文判斷,同一個人名可能這句抓到、那句漏掉。
        所以跑兩次:第二次把已知的人名、網域在所有地方都換掉。
        """
        def known():
            return (len(self.vault.fwd) if any(r.detector or r.partial for r in self.rules) else 0, len(self.vault.hosts.seen))
        before = known()
        out = fn(value)
        if known() != before:
            self._hits.clear()
            out = fn(value)
        return out

    @property
    def blocked(self):
        return [h for h in self.hits if h["action"] == "block"]

    def _hit(self, rule, placeholder, where):
        h = self._hits.setdefault((rule.name, placeholder, where), {
            "rule": rule.name, "label": rule.label, "action": rule.action,
            "placeholder": placeholder, "where": where, "count": 0})
        h["count"] += 1

    def scan(self, text, where="", key=""):
        """key 是 JSON 欄位名稱,接在前面一起比對,{"密碼": "..."} 才抓得到。"""
        prefix = f"{key}: {END}" if key else ""
        cut = len(prefix)
        name = f"{key}: ".translate(CONTROL) + END if key else ""
        raw = (name + text.translate(CONTROL) + (END if key else "")).translate(HALF)
        norm, back = decode(raw)
        spans = []
        for rule in self.rules:
            found = (self.vault.hosts.find(raw, rule.allow, rule.keep, self.names) if rule.hosts
                     else [(*back(*s), None) for s in rule.find(norm)])
            if (rule.detector or rule.partial) and rule.action == "mask":
                found += [(*s, None) for s in self.vault.known(rule.name, raw, 2 if rule.detector else 3)]
            for a, b, token in found:
                a, b = max(a - cut, 0), min(b - cut, len(text))
                if b <= a:
                    continue
                if rule.action == "observe":
                    self._hit(rule, None, where)
                else:
                    spans.append((a, b, rule, token))
        # 重疊的命中合併成一段,避免露出沒被蓋到的尾巴;block 優先
        spans.sort(key=lambda s: (s[0], -s[1]))
        merged = []
        for a, b, rule, token in spans:
            if merged and a < merged[-1][1]:
                pa, pb, pr, pt = merged[-1]
                merged[-1] = (pa, max(b, pb), rule if rule.action == "block" else pr, pt if b <= pb else None)
            else:
                merged.append((a, b, rule, token))
        out, pos = [], 0
        for a, b, rule, token in merged:
            p = (f"[BLOCKED:{rule.name}]" if rule.action == "block"
                 else token or self.vault.placeholder(rule.name, text[a:b], self.avoid))
            self._hit(rule, p, where)
            out += [text[pos:a], p]
            pos = b
        return "".join(out) + text[pos:]

    def text(self, s, where="", key=""):
        """字串本身是 JSON 時逐欄處理,避免 \\uXXXX 跳脫讓中文規則失效。"""
        if s.lstrip()[:1] in ("{", "[") and ("\\" in s or any(not r.hosts for r in self.rules)):
            try:
                data = json.loads(s, object_pairs_hook=_no_dup)
                new = self._json(data, where, key)
                return s if new == data else json.dumps(new, ensure_ascii=False)
            except (ValueError, RecursionError):
                pass
        return self.scan(s, where, key)

    def _json(self, v, where, key):
        if isinstance(v, str):
            return self.text(v, where, key)
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            new = self.scan(str(v), where, key)
            return v if new == str(v) else new
        if isinstance(v, list):
            return [self._json(x, where, key) for x in v]
        if isinstance(v, dict):
            name = next((v[k] for k in ("name", "key") if isinstance(v.get(k), str)), "")  # {"name": "api_key", "value": "..."}
            new = {self.scan(k, where): self._json(x, where, name[:100] if k == "value" and name else k) for k, x in v.items()}
            if len(new) != len(v):  # 兩個欄位換完同名(ACME.com、acme.com),改用純文字處理
                raise ValueError("key collision")
            return new
        return v

    def body(self, v, where=""):
        """走訪 request 本體的所有字串。欄位名稱和數字參數不動。

        不用遞迴,巢狀再深也不會出錯。某個字串檢查失敗時只有那一個照原樣送,其他的照常處理。
        """
        root = [None]
        stack = [(root, 0, v, where)]
        while stack:
            out, k, x, w = stack.pop()
            if isinstance(x, str):
                try:
                    out[k] = self.text(x, w)
                except Exception as e:
                    out[k] = x
                    self.errors.add(type(e).__name__)
            elif isinstance(x, (list, dict)):
                deep = len(w) > 200  # 位置只是給 log 看的,太長就不再加
                tool = w.endswith("function")
                out[k] = new = [None] * len(x) if isinstance(x, list) else dict.fromkeys(x)
                items = [(new, i, y, w if deep else f"{w}[{i}]") for i, y in enumerate(x)] if isinstance(x, list) else \
                    [(new, i, y, w if deep else f"{w}.{i}" if w else i) for i, y in x.items()]
                for item in reversed(items):  # 照原本的順序處理,編號才會一致
                    if isinstance(x, dict) and isinstance(item[2], str) and (item[1] in STRUCT or (tool and item[1] == "name")):
                        new[item[1]] = item[2]
                    else:
                        stack.append(item)
            else:
                out[k] = x
        return root[0]
