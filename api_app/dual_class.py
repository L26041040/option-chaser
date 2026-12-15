"""雙股別白名單（FINAL-B3／#461，Owner 採認 R2：白名單內合併共識）。

同一家公司的兩個股別（例：GOOGL／GOOG）常常由同一批分析師各發**一個**目標價，Yahoo 卻把事件分散在兩個代號下：
GOOG 只剩 6 家有效券商、GOOGL 33 家（回報#186：同一券商同一天對兩個類別的目標價 447/447 相同）。
白名單內的配對共用**分析師事件與共識統計**；每個股別仍用**自己的**現價、選擇權鏈與策略計算，排行榜仍是兩列。

**逐組確認才進白名單**（不得無條件合併）。每一組都要有：
- `economics`：經濟權益的官方文件依據（兩個股別的股利／清算權益相同，差別只在投票權）；
- `evidence`：官方文件網址（SEC 申報或公司章程）；
- `target_basis`：目標價適用性（量測：同一券商同一天兩個類別的目標價是否相同）。
白名單以外的股票完全不受影響（不多抓任何請求、結果逐欄位不變）。新增配對必須先補這三項，並過 `tests/test_dual_class.py` 的守門。
"""
from __future__ import annotations

from dataclasses import dataclass

from option_chaser.symbols import canonical_symbol


@dataclass(frozen=True)
class DualClassGroup:
    company: str
    members: tuple[str, ...]            # canonical 代號；順序只用於顯示
    economics: str
    evidence: tuple[str, ...]
    target_basis: str
    confirmed_on: str                   # 台灣日期


GROUPS: tuple[DualClassGroup, ...] = (
    DualClassGroup(
        company="Alphabet", members=("GOOGL", "GOOG"),
        economics=("Class A 與 Class C 的權利與特權相同、在所有事項上等同，唯一差別是投票權"
                   "（Class A 每股 1 票、Class C 無投票權）；合併或收購時 Class C 每股取得與 Class A 相同的對價與形式。"),
        evidence=("https://abc.xyz/investor/board-and-governance/certificate-of-incorporation/",
                  "https://www.sec.gov/Archives/edgar/data/1652044/000119312526252362/d152107d424b5.htm"),
        target_basis="倒檔量測：同一券商同一天兩類別都有事件 444/444 目標價相同（回報#186）。",
        confirmed_on="2026-12-16"),
    DualClassGroup(
        company="Fox Corporation", members=("FOXA", "FOX"),
        economics=("Class A 與 Class B 的普通股股利必須以每股等額宣告；差別是投票權"
                   "（Class A 只在有限情形可投票、不選董事，Class B 每股 1 票）。"),
        evidence=("https://www.sec.gov/Archives/edgar/data/1754301/000162828026053960/fox-20260630.htm",
                  "https://media.investor.foxcorporation.com/wp-content/uploads/2026/09/17202232/FOX-2026-Annual-Report.pdf"),
        target_basis="倒檔量測：同日同券商兩類別事件 2/2 目標價相同（樣本小，結構上同一公司同一權益）。",
        confirmed_on="2026-12-16"),
    DualClassGroup(
        company="News Corp", members=("NWSA", "NWS"),
        economics=("Class A 與 Class B 的普通股股利必須以每股等額宣告；差別是投票權"
                   "（Class A 只在股利已宣告未付時或法律要求時可投票，Class B 每股 1 票）。"),
        evidence=("https://www.sec.gov/Archives/edgar/data/1564708/000156470821000029/ex-42xdescriptionofsecurit.htm",
                  "https://www.sec.gov/Archives/edgar/data/1564708/000119312515288946/d55323d10k.htm"),
        target_basis="倒檔量測：同日同券商兩類別事件 1/1 目標價相同（樣本小，結構上同一公司同一權益）。",
        confirmed_on="2026-12-16"),
)

_BY_SYMBOL: dict[str, DualClassGroup] = {m: g for g in GROUPS for m in g.members}


def group_of(symbol: str) -> DualClassGroup | None:
    return _BY_SYMBOL.get(canonical_symbol(symbol))


def siblings(symbol: str) -> tuple[str, ...]:
    """同一家公司、同一白名單組內的**其他**股別代號；不在白名單 → 空。"""
    sym = canonical_symbol(symbol)
    g = _BY_SYMBOL.get(sym)
    return tuple(m for m in g.members if m != sym) if g else ()
