"""DB-01（#469）量測：一次 `GET /api/opportunity/leaderboard` 在 Production 規模的本機 Postgres 上，實際送了幾個 SQL、從資料庫讀回多少位元組。

Production 規模（回報#188 實測值）：503 檔 S&P 500 共識已發布、快照文字約 3.1 KB／明細約 11.7 KB（Production 平均 3.55／14.5 KB，
這裡用 fixture 的真實快照形狀，略小）、約 20 檔有未發布的更新版本、關注 7 檔、策略結果 49 檔（每檔約 25 KB）、每頁 10 檔。
讀回位元組＝每個結果值的文字大小（JSONB 以 `json.dumps` 估，與 Postgres 的 jsonb 文字輸出同形）——不是 TCP 位元組（沒有協定開銷），
所以拿來比「前後」，不拿來和 Neon 帳單絕對值比。只連本機測試 Postgres（有 localhost 斷言），會 TRUNCATE 共識／分析相關表。

用法：PYTHONPATH=. OC_TEST_DATABASE_URL=postgresql://postgres@127.0.0.1:55432/octest .venv/bin/python <this file> [out.json]
"""
from __future__ import annotations

import dataclasses
import json
import os
import re
import sys
from collections import Counter

import psycopg

from tests.test_leaderboard_read_path import (BOARD, FIXTURE_SYMBOLS, TEST_DB_URL, _analyze_fixtures, _client,
                                              _postgres, _sp500_clones)
from tests._universe import set_custom_universe, set_watchlist

assert TEST_DB_URL and ("127.0.0.1" in TEST_DB_URL or "localhost" in TEST_DB_URL), "只准連本機測試庫"
SQL_LOG: list[list] = []
_IDX: dict[int, int] = {}
_orig = {}


def _size(value) -> int:
    if value is None:
        return 0
    if isinstance(value, (dict, list)):
        return len(json.dumps(value, ensure_ascii=False).encode())
    return len(str(value).encode())


def _row_bytes(row) -> int:
    return sum(_size(v) for v in row)


def freeze_like_the_tests() -> None:
    """與 `tests/conftest.py`＋`tests/test_leaderboard_read_path.py` 相同的凍結：紐約日期與 UTC 現在時刻（沒有它，fixture 的分析師資料會是「過期」）。"""
    from datetime import datetime, timezone
    from api_app import clock
    from tests._frozen_clock import FROZEN_NY_TODAY
    from tests.test_leaderboard_read_path import FROZEN_EPOCH
    frozen_ny, original_ny, original_now = (lambda: FROZEN_NY_TODAY), clock.ny_today, clock.now_utc_iso
    frozen_now = datetime.fromtimestamp(FROZEN_EPOCH, timezone.utc).isoformat(timespec="seconds")
    for module in list(sys.modules.values()):
        if getattr(module, "ny_today", None) is original_ny:
            module.ny_today = frozen_ny
        if getattr(module, "now_utc_iso", None) is original_now:
            module.now_utc_iso = lambda: frozen_now


def install() -> None:
    cur = psycopg.Cursor
    _orig.update(fetchone=cur.fetchone, fetchall=cur.fetchall, fetchmany=cur.fetchmany, execute=cur.execute)

    def execute(self, query, *a, **k):
        text = query if isinstance(query, str) else str(query)
        SQL_LOG.append([re.sub(r"\s+", " ", text)[:90], 0])
        _IDX[id(self)] = len(SQL_LOG) - 1            # psycopg 的 Cursor 用 __slots__，不能掛屬性；結果讀取緊接在 execute 之後
        return _orig["execute"](self, query, *a, **k)

    def fetchone(self):
        row = _orig["fetchone"](self)
        if row is not None and id(self) in _IDX:
            SQL_LOG[_IDX[id(self)]][1] += _row_bytes(row)
        return row

    def fetchall(self):
        rows = _orig["fetchall"](self)
        if id(self) in _IDX:
            SQL_LOG[_IDX[id(self)]][1] += sum(_row_bytes(r) for r in rows)
        return rows

    def fetchmany(self, *a, **k):
        rows = _orig["fetchmany"](self, *a, **k)
        if id(self) in _IDX:
            SQL_LOG[_IDX[id(self)]][1] += sum(_row_bytes(r) for r in rows)
        return rows

    cur.execute, cur.fetchone, cur.fetchall, cur.fetchmany = execute, fetchone, fetchall, fetchmany


def seed(client, storage) -> dict:
    set_custom_universe(client, FIXTURE_SYMBOLS)
    _analyze_fixtures(client, storage)
    set_custom_universe(client, [], universe_id="sp500")
    clones = _sp500_clones(storage, n_published=497, n_newer=20, n_unpublished=3)
    set_watchlist(client, [clones[1], clones[3], clones[7], clones[30], clones[60], clones[400], "AAA"])
    # 策略結果：把一筆真實的分析結果複製到 39 檔——**放在畫面上的檔（系統推薦＋我的關注）**：Production 的分析結果本來就只會為
    # 推薦與關注的股票產生，這樣量到的是「分析結果列全部都被畫面用到」的保守情況（Production 49 檔 × 約 28 KB／列 ≈ 1.39 MB；
    # fixture 的結果每列約 35 KB，所以用 39 檔對到同樣的總量）。
    rec = next(r for r in storage.opportunity_analyses().values() if r.result)      # 任一筆真實的分析結果
    board = client.get(BOARD).json()
    on_screen = list(dict.fromkeys([*board["watch"]["symbols"], *board["picks"]["symbols"]]))
    for sym in on_screen[:39]:
        storage.save_opportunity_analysis(dataclasses.replace(rec, symbol=sym))
    pad_to_production_sizes()
    return {"symbols": len(clones), "analysis_rows": len(storage.opportunity_analyses()),
            "analysis_result_bytes_avg": _size(rec.result)}


def pad_to_production_sizes() -> None:
    """把 fixture 的快照與明細撐到 Production 平均大小（回報#188 實測：快照文字 3,551 B、明細 14,495 B），讓前後比較的總量貼近 7.15 MB。"""
    with psycopg.connect(TEST_DB_URL, autocommit=True) as conn:
        for table, col, target in (("consensus_versions", "snapshot", 3551), ("consensus_detail_versions", "detail", 14495)):
            conn.execute(f"UPDATE {table} SET {col} = {col} || jsonb_build_object('_pad', repeat('x', "
                         f"GREATEST(0, %s - octet_length({col}::text) - 12)))", (target,))      # 逐列補到目標大小


def main(out_path: str | None) -> None:
    freeze_like_the_tests()
    storage = _postgres()
    client = _client(storage)
    info = seed(client, storage)
    install()
    SQL_LOG.clear()
    r = client.get(BOARD)
    assert r.status_code == 200, r.text
    log = [tuple(x) for x in SQL_LOG]
    by = Counter()
    for sql, nbytes in log:
        by[sql] += 1
    per_sql = {}
    for sql, nbytes in log:
        a = per_sql.setdefault(sql, {"calls": 0, "bytes": 0})
        a["calls"] += 1
        a["bytes"] += nbytes
    result = {"seed": info, "sql_statements": len(log), "bytes_read_from_db": sum(b for _, b in log),
              "response_bytes": len(r.content),
              "per_statement": [{"sql": k, **v} for k, v in sorted(per_sql.items(), key=lambda kv: -kv[1]["bytes"])]}
    print(json.dumps(result, indent=2, ensure_ascii=False))
    if out_path:
        open(out_path, "w").write(json.dumps(result, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else None)
