"""Log 存本機 SQLite。只寫入替換後的內容,不寫對照表。"""
import json
import os
import sqlite3
import time

COLS = ("id", "ts", "agent", "session", "model", "stream", "status", "http", "ms", "ttft_ms",
        "hits", "tools", "unrestored", "error", "request", "response")
JSON_COLS = {"hits", "tools", "unrestored", "request", "response"}
SUMMARY = [c for c in COLS if c not in ("request", "response")]


class Store:
    def __init__(self, path, max_rows):
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.close(os.open(path, os.O_CREAT | os.O_RDWR, 0o600))
        self.db = sqlite3.connect(path, isolation_level=None)
        self.max_rows = max_rows
        self.db.execute(f"CREATE TABLE IF NOT EXISTS log ({', '.join(COLS)}, PRIMARY KEY (id))")
        self.db.execute("CREATE INDEX IF NOT EXISTS log_ts ON log (ts)")
        # 上次關閉時還沒完成的
        self.db.execute("UPDATE log SET status='aborted', error='gateway 中途停止' WHERE status='pending'")

    @staticmethod
    def _enc(row):
        return {k: json.dumps(v, ensure_ascii=False) if k in JSON_COLS else v for k, v in row.items()}

    @staticmethod
    def _dec(cols, row):
        return {k: json.loads(v) if k in JSON_COLS and v else v for k, v in zip(cols, row)}

    def write(self, sql, args):
        """寫不進去(例如磁碟滿了)只少一筆 log,不影響 agent。"""
        try:
            self.db.execute(sql, args)
        except sqlite3.Error as e:
            print(f"log 寫入失敗:{e}", flush=True)

    def add(self, **row):
        row = self._enc({"ts": time.time(), **row})
        self.write(f"INSERT INTO log ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})", [*row.values()])
        self.write("DELETE FROM log WHERE ts < (SELECT ts FROM log ORDER BY ts DESC LIMIT 1 OFFSET ?)",
                        (self.max_rows - 1,))

    def update(self, id, **row):
        row = self._enc(row)
        self.write(f"UPDATE log SET {', '.join(k + '=?' for k in row)} WHERE id=?", [*row.values(), id])

    def list(self, q="", status="", rule="", limit=200):
        where, args = ["1"], []
        if status:
            where.append("status=?")
            args.append(status)
        if rule:
            where.append("EXISTS (SELECT 1 FROM json_each(hits) WHERE json_extract(value, '$.rule')=?)")
            args.append(rule)
        if q:
            where.append("(instr(lower(request), lower(?)) OR instr(lower(response), lower(?)) OR id=?)")
            args += [q, q, q]
        rows = self.db.execute(
            f"SELECT {', '.join(SUMMARY)} FROM log WHERE {' AND '.join(where)} ORDER BY ts DESC LIMIT ?", [*args, limit])
        return [self._dec(SUMMARY, r) for r in rows]

    def get(self, id):
        r = self.db.execute(f"SELECT {', '.join(COLS)} FROM log WHERE id=?", (id,)).fetchone()
        return r and self._dec(COLS, r)
