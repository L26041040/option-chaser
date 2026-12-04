"""V3.1-T0（#430）：舊每日排程（`GET /api/cron/consensus-refresh`）已移除——市場資料
的更新只剩補齊、手動單筆、手動全部三種，沒有任何排程或路由會「自己跑一輪」。

整輪驗證（分析師資料更新 → 選擇權背景分析）的核心仍在，並以內部 seam
（`app.state.refresh_pass`，沒有路由）留給測試與 #425 手動掃描共用。這裡把它包成跟
原本 `client.get(...)` 差不多的形狀，讓既有測試只換一行呼叫。
"""
from fastapi.encoders import jsonable_encoder


class PassResult:
    status_code = 200

    def __init__(self, body: dict):
        self._body = body
        self.text = str(body)

    def json(self) -> dict:
        return self._body


def cron(client, **kw) -> PassResult:
    """跑一輪（受 `cron_run_budget` 約束），回傳跟舊排程端點同一份結果。`options=False`＝只做
    分析師資料那一半（不跑選擇權分析）。"""
    return PassResult(jsonable_encoder(client.app.state.refresh_pass(**kw)))
