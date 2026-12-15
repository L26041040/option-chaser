"""V3.5 FINAL-B5（#463）：共識版本修剪——給 Owner 手動執行的 dry-run／刪除入口（排程用的是同一個 `api_app/consensus_prune.py`）。

預設 **dry-run：零寫入刪除**，只印完整盤點（總版本數與容量、各保護原因的筆數、預計刪除的筆數與容量）；
這次執行會在 `maintenance_runs` 留一列紀錄（模式 dry_run）。`--confirm` 才真的刪，且仍遵守同一套保護規則、
同一個交易內重新確認、有掃描進行時整次不刪。**輸出只有計數與容量，不含任何使用者資料。**

    DATABASE_URL=postgresql://... python scripts/prune_consensus_versions.py
    DATABASE_URL=postgresql://... python scripts/prune_consensus_versions.py --confirm
    （可選）--retention-days 30 --keep-latest 3

Exit code：0＝完成（dry-run 或已清理）；2＝缺少 DATABASE_URL。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from api_app import consensus_prune  # noqa: E402
from api_app.storage.postgres import PostgresStorage  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--confirm", action="store_true", help="真的刪（預設只盤點）")
    ap.add_argument("--retention-days", type=int, default=consensus_prune.DEFAULT_RETENTION_DAYS)
    ap.add_argument("--keep-latest", type=int, default=consensus_prune.DEFAULT_KEEP_LATEST)
    args = ap.parse_args(argv)
    dsn = os.environ.get("DATABASE_URL")
    if not dsn:
        print("缺少環境變數 DATABASE_URL", file=sys.stderr)
        return 2
    policy = consensus_prune.PrunePolicy(
        mode="delete" if args.confirm else "dry_run",
        retention_days=max(args.retention_days, consensus_prune.MIN_RETENTION_DAYS),
        keep_latest=max(args.keep_latest, consensus_prune.MIN_KEEP_LATEST))
    report = consensus_prune.run(PostgresStorage(dsn), now=datetime.now(timezone.utc), policy=policy,
                                 trigger="script")
    mb = lambda n: round(n / 1_000_000, 2)
    print(json.dumps({**report, "bytes_total_mb": mb(report["bytes_total"]),
                      "deletable_mb": mb(report["deletable_bytes"]), "deleted_mb": mb(report["deleted_bytes"])},
                     ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
