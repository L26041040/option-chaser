"""V3.4-A（#452）：「開始掃描 → 關閉所有瀏覽器 → 後端仍持續」真瀏覽器驗證用的本機站（由 `scan_background_verify.mjs` 啟動）。

包住 `scan_resume_verify_server.py`（同一套安全網：只連本機 Postgres、行程內網路閘擋掉一切對外連線、`/__verify/stats`
金絲雀、S&P 500 代號 fixture、每次呼叫只更新 2 檔），只多做兩件事，**都只存在這支驗證腳本裡，不動產品程式**：

- 注入 `InMemoryWake` 當 Queue 的替身（產品在 Vercel 上用 `VercelQueueWake`）。
- 一條背景執行緒扮演 Vercel 的推送消費端：喚醒到期就對**同一個 HTTPS 站**呼叫 `GET /api/cron/scan-wake`
  （與 `api/queues/scan-wake.ts` 做的事一樣：帶 `CRON_SECRET`），**完全不經過任何瀏覽器**。
- `scan_wake.WAKE_BUDGET_SECONDS` 縮短，讓一輪掃描要分好幾次喚醒才做完（驗證才看得到「接續」）；判斷邏輯不變。
"""
from __future__ import annotations

import argparse
import os
import ssl
import sys
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def main() -> None:
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--port", type=int, required=True)
    ours, _rest = parser.parse_known_args()                 # 不吃掉參數，原樣交給下一層

    from api_app import main as main_module
    from api_app import scan_wake

    scan_wake.WAKE_BUDGET_SECONDS = 4.0
    wake = scan_wake.InMemoryWake(now=time.time)
    real_create_app = main_module.create_app

    def create_app(**kw):
        kw.setdefault("wake_scheduler", wake)
        return real_create_app(**kw)

    main_module.create_app = create_app

    def consumer() -> None:
        """Queue 推送消費端的替身：到期的喚醒 → 呼叫內部端點（`CRON_SECRET`），沒有瀏覽器參與。"""
        ctx = ssl._create_unverified_context()              # 驗證站用自簽憑證，只連 127.0.0.1
        secret = os.environ["OC_VERIFY_CRON_SECRET"]
        while True:
            for scan_id, seq in wake.pop_due():
                query = urllib.parse.urlencode({"scan_id": scan_id, "seq": seq})
                req = urllib.request.Request(
                    f"https://127.0.0.1:{ours.port}/api/cron/scan-wake?{query}",
                    headers={"Authorization": f"Bearer {secret}"})
                try:
                    body = urllib.request.urlopen(req, context=ctx, timeout=300).read().decode()
                    print(f"WAKE seq={seq} -> {body[:160]}", flush=True)
                except Exception as exc:                    # noqa: BLE001 — 驗證腳本：失敗就印出，由驗證端判定
                    print(f"WAKE seq={seq} FAILED {type(exc).__name__}", flush=True)
            time.sleep(0.3)

    threading.Thread(target=consumer, daemon=True, name="wake-consumer").start()
    import scripts.scan_resume_verify_server as resume
    resume.main()


if __name__ == "__main__":
    main()
