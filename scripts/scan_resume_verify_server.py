"""V3.3-A（#447）：「中斷 → 重新進入 → 繼續」真瀏覽器驗證用的本機站（由 `scan_resume_verify.mjs` 啟動）。

包住 `opportunity_verify_server.py`（同一套安全網：只連本機 Postgres、行程內網路閘擋掉一切對外連線、
`/__verify/stats` 金絲雀），只改驗證需要的三件事，**都只存在這支驗證腳本裡，不動產品程式**：

- 分析師資料：把 fixture 的代號換成真的 S&P 500 代號（同 `tests/_scan_env.py`），這樣「我的關注」＝這幾檔
  才在分析師資料的更新範圍內；每次呼叫只更新 2 檔（`CONSENSUS_REFRESH_BATCH_SIZE=2`），掃描才有「做到一半」可以中斷。
- 選擇權報價：同一份固定 chain 的長天期版本（同 pytest 的 `Env`），每次抓鏈等 `--chain-delay` 秒。
- `--stale-seconds`：把「進度停了多久算離開頁面」從 120 秒縮短，驗證才不必真的等兩分鐘；判斷邏輯不變。
"""
from __future__ import annotations

import argparse
import dataclasses
import os
import sys
from datetime import timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def main() -> None:
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--stale-seconds", type=float, default=120.0)
    ours, rest = parser.parse_known_args()
    sys.argv = [sys.argv[0], *rest]

    os.environ["CONSENSUS_REFRESH_BATCH_SIZE"] = "2"
    os.environ["CONSENSUS_CALL_SPACING_SECONDS"] = "0"

    import scripts.opportunity_verify_server as base
    from api_app import scan
    from tests._scan_env import ANALYST_FIXTURE
    from tests._chain import load_long_dated

    base.ANALYST_FIXTURE = Path(ANALYST_FIXTURE)
    import option_chaser.data.snapshot as snapshot
    snapshot.load_snapshot = lambda path: load_long_dated(str(path))
    scan.STALE_RUNNING = timedelta(seconds=ours.stale_seconds)
    base.main()


if __name__ == "__main__":
    main()
