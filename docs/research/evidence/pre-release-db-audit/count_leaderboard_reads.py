"""PRE-RELEASE-DB-AUDIT-001 實測：一次 `GET /api/opportunity/leaderboard` 實際呼叫了哪些 Storage 讀取、各讀幾檔。

用測試 app（記憶體 Storage，呼叫序列與 Postgres adapter 相同——都是 main.py 呼叫同一組 Storage 方法）；
每個方法的「每檔位元組」取自 Production 唯讀量測（psycopg 預設文字格式，JSONB 以文字傳輸）。
用法：PYTHONPATH=. .venv/bin/python <this file>
"""
from __future__ import annotations

import json
from collections import defaultdict

from api_app.analyst_source import FixtureAnalystSource
from api_app.storage.memory import MemoryStorage
from tests.test_api_opportunity_consensus import FIXTURE, _app, _use_custom_universe

WATCHED = ("latest_consensus_snapshots", "consensus_snapshots_by_id", "published_consensus",
           "opportunity_analyses", "consensus_refresh_states", "consensus_details_by_ids",
           "get_consensus_detail_by_id", "get_settings", "opportunity_watch_symbols",
           "latest_published_scan")


def main():
    storage = MemoryStorage()
    calls: dict[str, list[int]] = defaultdict(list)
    for name in WATCHED:
        orig = getattr(storage, name)

        def wrapper(*a, __orig=orig, __name=name, **k):
            arg = a[0] if a else None
            n = len(list(arg)) if isinstance(arg, (list, tuple, set)) else (-1 if arg is None else 1)
            calls[__name].append(n)
            return __orig(*a, **k)
        setattr(storage, name, wrapper)
    client = _app(storage, source=FixtureAnalystSource(FIXTURE))
    _use_custom_universe(client)
    client.post("/api/opportunity/consensus/refresh")         # 讓固定資料有共識版本
    calls.clear()
    r = client.get("/api/opportunity/leaderboard")
    assert r.status_code == 200, r.text
    print(json.dumps({"status": r.status_code,
                      "calls": {k: {"count": len(v), "symbols_per_call": v} for k, v in calls.items()}},
                     indent=2))


if __name__ == "__main__":
    main()
