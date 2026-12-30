"""讓 log 頁面修改規則檔裡的清單。直接改原本的檔案,其他規則和清單外的註解不動。"""
import json
import os
import re
import sys
import tomllib
from pathlib import Path

from .filters import HALF, parse_rules
from .hosts import is_suffix

ARRAY = r"\[(?:\s|,|#[^\n]*\n|\"(?:\\.|[^\"\\\n])*\"|'[^'\n]*')*\]"
DOMAIN = re.compile(r"(?=.{1,253}$)([a-z0-9_]([a-z0-9_-]{0,61}[a-z0-9_])?\.)+[a-z0-9-]{2,63}")
INVISIBLE = re.compile("[\u200b-\u200f\u2028-\u202e\u2060\ufeff\u00ad\x00-\x08\x0b-\x1f\x7f\ud800-\udfff]")  # 從網頁複製時常夾帶
ORG = '\n[[rule]]\nname = "ORG"\nlabel = "公司名稱"\naction = "mask"\nterms = []\n'


def _hosts(raw):
    return next((r for r in raw.get("rule", []) if r.get("detector") == "hosts"), None)


def _org(raw):
    return next((r for r in raw.get("rule", []) if r.get("name") == "ORG" and "terms" in r), None)


def _custom(org):
    """ORG 被手動改成不一定會遮蔽的寫法,頁面就不該說「已生效」。"""
    return bool(org) and (org.get("action") != "mask" or "context" in org or "check" in org)


def _rest(raw):
    """清單以外的所有內容,用來確認存檔沒有動到別的規則。"""
    return [{k: v for k, v in r.items() if not (r.get("detector") == "hosts" and k in ("keep", "allow"))}
            for r in raw["rule"] if not (r.get("name") == "ORG" and "terms" in r)]


def read(path):
    """目前的三份清單。不能在頁面上改的項目是 None。"""
    text = path.read_text("utf-8")
    raw = tomllib.loads(text)
    host, org = _hosts(raw), _org(raw)
    return {"terms": None if _custom(org) else org["terms"] if org else [], "keep": host and host.get("keep", []), "allow": host and host.get("allow", []),
            "version": str(path.stat().st_mtime_ns)}


def _clean(value, name):
    if not isinstance(value, list) or not all(isinstance(x, str) for x in value) or len(value) > 5000:
        raise ValueError(f"{name}的格式不對")
    return list(dict.fromkeys(y for x in value if (y := INVISIBLE.sub("", x).strip())))


def _set(text, name, key, values):
    """換掉 name 這條規則裡的 key 清單,沒有這個欄位就加在最後。"""
    starts = [m.start() for m in re.finditer(r"^\[\[rule\]\]", text, re.M)] + [len(text)]
    for a, b in zip(starts, starts[1:]):
        block = text[a:b]
        if not re.search(rf"^name\s*=\s*[\"']{name}[\"']", block, re.M):
            continue
        lines, row = [], ""
        for v in values:
            item = json.dumps(v, ensure_ascii=False) + ", "
            if len(row) + len(item) > 110:
                lines.append("  " + row.rstrip())
                row = ""
            row += item
        lines += ["  " + row.rstrip()] if row else []
        new = f"{key} = [\n" + "\n".join(lines) + "\n]" if lines else f"{key} = []"
        m = re.search(rf"^{key}\s*=\s*{ARRAY}", block, re.M)
        if m:
            return text[:a] + block[:m.start()] + new + block[m.end():] + text[b:]
        head = re.match(r"\[\[rule\]\]\n(?:[^\n]*\S[^\n]*\n)*", block)  # 規則本體到第一個空行為止
        return text[:a] + head.group() + new + "\n" + block[head.end():] + text[b:]
    raise ValueError("規則檔的寫法被改過,請直接編輯檔案")


def write(path, data):
    if data.get("version") != str(path.stat().st_mtime_ns):
        raise ValueError("規則檔剛被別處改過,請重新整理頁面再改一次")
    text = path.read_text("utf-8")
    raw = tomllib.loads(text)
    host, org = _hosts(raw), _org(raw)
    terms = org["terms"] if _custom(org) else _clean(data.get("terms"), "公司名稱")
    for t in (x.translate(HALF) for x in terms):
        if len(t) < (3 if t.isascii() else 2):
            raise ValueError(f"「{t}」太短,會誤換到其他文字。英數至少 3 個字,中文至少 2 個字")
    want = {"terms": terms}
    if host:
        want["keep"] = _clean(data.get("keep"), "通用名稱")
        want["allow"] = [x.lower().strip(".") for x in _clean(data.get("allow"), "不替換的網域")]
        for d in want["allow"]:
            if not DOMAIN.fullmatch(d) or is_suffix(d.split(".")):
                raise ValueError(f"「{d}」不是完整的網域。要寫成 example.com 這種形式")
        for key in ("keep", "allow"):
            text = _set(text, host["name"], key, want[key])
    if _custom(org):
        pass
    elif terms:
        if not org:
            text = text.rstrip("\n") + "\n" + ORG
        text = _set(text, "ORG", "terms", terms)
    elif org:  # terms 不能是空的,整條拿掉
        text, n = re.subn(rf"\n?^\[\[rule\]\]\nname = \"ORG\"\nlabel = [^\n]*\naction = [^\n]*\nterms = {ARRAY}\n?", "", text, flags=re.M)
        if n != 1:
            raise ValueError("公司名稱這條規則的寫法被改過,請直接從檔案刪除")
    new = tomllib.loads(text)
    parse_rules(new)
    # 確認寫出來的就是要的,才換掉檔案
    host, org = _hosts(new), _org(new)
    if _rest(new) != _rest(raw) or (org["terms"] if org else []) != terms or (host and any(host.get(k) != want[k] for k in ("keep", "allow"))):
        raise ValueError("規則檔的寫法被改過,請直接編輯檔案")
    text = text.encode("utf-8")
    tmp = path.with_name(path.name + ".new")
    fd = os.open(tmp, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, path.stat().st_mode & 0o777)
    with os.fdopen(fd, "wb") as f:
        f.write(text)
    os.replace(tmp, path)


def upgrade(folder, shipped):
    """換成新版規則,保留頁面上填的清單。規則本身被手動改過就不動,新版另存成 .new,回傳 False。"""
    path, base = folder / "rules-artex.toml", folder / ".shipped.toml"
    load = lambda p: tomllib.loads(p.read_text("utf-8"))
    clean = base.exists() and not _custom(_org(load(path))) and _rest(load(path)) == _rest(load(base))
    old = {k: v or [] for k, v in read(path).items()}
    tmp = folder / ".upgrade.toml"
    tmp.write_bytes(shipped.read_bytes())
    new = read(tmp)
    write(tmp, {k: new[k] if new[k] is None or (k != "terms" and not old[k]) else old[k] for k in ("terms", "keep", "allow")}
          | {"version": new["version"]})
    os.replace(tmp, path if clean else path.with_name(path.name + ".new"))
    return clean


if __name__ == "__main__":
    sys.exit(0 if upgrade(Path(sys.argv[1]), Path(sys.argv[2])) else 3)
