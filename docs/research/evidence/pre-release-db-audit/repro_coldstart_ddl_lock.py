"""PRE-RELEASE-DB-AUDIT-001 重現：冷啟動 `_MIGRATIONS` 的 `ALTER TABLE ... ADD COLUMN IF NOT EXISTS`（欄位早已存在）
是否仍要拿 ACCESS EXCLUSIVE 鎖？若是，當另一個交易正持有該表的鎖時，冷啟動會排隊等待，並把排在它後面的一般 SELECT 一起卡住。

只連本機測試 Postgres，不寫任何資料列。
"""
from __future__ import annotations

import json
import os
import threading
import time

import psycopg

URL = os.environ["OC_TEST_DATABASE_URL"]
assert "127.0.0.1" in URL or "localhost" in URL, "本腳本只准連本機測試庫"


def main():
    out = {}
    holder = psycopg.connect(URL)                      # 交易 A：一般讀取，持有 ACCESS SHARE 直到 commit
    holder.execute("SELECT count(*) FROM scan_runs").fetchone()
    ddl_result = {}

    def cold_start():                                  # 交易 B：冷啟動遷移的同一句 DDL（欄位已存在）
        with psycopg.connect(URL, autocommit=True) as c:
            c.execute("SET lock_timeout = '3s'")
            t = time.perf_counter()
            try:
                c.execute("ALTER TABLE scan_runs ADD COLUMN IF NOT EXISTS v32 JSONB")
                ddl_result["outcome"] = "completed"
            except psycopg.errors.LockNotAvailable:
                ddl_result["outcome"] = "lock_timeout (waited for ACCESS EXCLUSIVE)"
            ddl_result["waited_ms"] = round((time.perf_counter() - t) * 1000)

    reader_result = {}

    def reader():                                      # 請求 C：排在 DDL 之後的一般 SELECT
        time.sleep(0.5)
        with psycopg.connect(URL, autocommit=True) as c:
            c.execute("SET statement_timeout = '10s'")
            t = time.perf_counter()
            c.execute("SELECT count(*) FROM scan_runs").fetchone()
            reader_result["waited_ms"] = round((time.perf_counter() - t) * 1000)

    tb, tc = threading.Thread(target=cold_start), threading.Thread(target=reader)
    tb.start(); tc.start()
    time.sleep(1.0)
    with psycopg.connect(URL, autocommit=True) as c:
        out["locks_while_waiting"] = [
            {"mode": r[0], "granted": r[1]} for r in c.execute(
                "SELECT mode, granted FROM pg_locks WHERE relation = 'scan_runs'::regclass "
                "ORDER BY granted DESC, mode").fetchall()]
    tb.join()
    holder.commit(); holder.close()
    tc.join()
    out["cold_start_ddl"] = ddl_result
    out["select_queued_behind_ddl"] = reader_result
    print(json.dumps(out, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
