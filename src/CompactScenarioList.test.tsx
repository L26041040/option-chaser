import { readFileSync } from "node:fs";
import { resolve } from "node:path";

import { act, fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { BANNED_JARGON } from "./bannedCopy";
import CompactScenarioList from "./CompactScenarioList";
import sampleRow from "../contracts/scenario_row_sample.json";
import type { RefreshFailure, ScenarioSummary } from "./api";

// 跟 `seedWarm.test.ts` 同一個做法：直接讀 CSS 原始碼文字（vitest 不載入樣式）。
const stylesCss = readFileSync(resolve(process.cwd(), "src/styles.css"), "utf-8");


/** 卡片上的「資料時間」都以這個時刻為基準判斷新鮮度。 */
const NOW = new Date("2026-08-04T10:00:00+00:00");

function row(overrides: Partial<ScenarioSummary> = {}): ScenarioSummary {
  return {
    ...(sampleRow as unknown as ScenarioSummary),
    id: "a", symbol: "TLT", target_price: 120, target_month: "2028-05",
    latest_analyzed_at: "2026-08-04T09:30:00+00:00", best_return: 1.234,
    target_anchor: "2028-05-19", days_to_anchor: 653,
    representative_candidate: {
      strategy: "bull-call-spread",
      legs: [{ strike: 118, option_type: "call", side: "buy", quantity: 1 },
            { strike: 122, option_type: "call", side: "sell", quantity: 1 }],
      expiry: "2026-09-18", baseline_return: 1.234,
    },
    ...overrides,
  };
}

function list(
  rows: ScenarioSummary[],
  props: {
    failures?: Record<string, RefreshFailure>;
    updatingIds?: ReadonlySet<string>;
    onArchive?: (id: string) => void;
    onEdit?: (id: string) => void;
    onRetry?: (id: string) => void;
    now?: Date;
    selectMode?: boolean;
    selectedIds?: ReadonlySet<string>;
    onToggleSelect?: (id: string) => void;
    onEnterSelectMode?: () => void;
    onCancelSelectMode?: () => void;
    onConfirmBatchArchive?: () => void;
  } = {},
) {
  return render(
    <CompactScenarioList
      rows={rows}
      failures={props.failures ?? {}}
      updatingIds={props.updatingIds ?? new Set()}
      onArchive={props.onArchive ?? vi.fn()}
      onEdit={props.onEdit ?? vi.fn()}
      onRetry={props.onRetry ?? vi.fn()}
      now={props.now ?? NOW}
      selectMode={props.selectMode ?? false}
      selectedIds={props.selectedIds ?? new Set()}
      onToggleSelect={props.onToggleSelect ?? vi.fn()}
      onEnterSelectMode={props.onEnterSelectMode ?? vi.fn()}
      onCancelSelectMode={props.onCancelSelectMode ?? vi.fn()}
      onConfirmBatchArchive={props.onConfirmBatchArchive ?? vi.fn()}
    />,
  );
}

describe("Compact 劇本列（MVP-v2／#77、#82）", () => {
  it("三層都在：標的/目標/年月/燈號、報酬率/策略/履約價、到期日/距到期/更新時間",
    () => {
      list([row()]);
      const card = screen.getByRole("listitem");

      // 第一層。目標價／年月跟 sr-only 摘要都含「2028-05」字樣，用
      // class 鎖定畫面上那個節點，不靠文字比對消歧義。
      expect(within(card).getByText("TLT")).toBeInTheDocument();
      // QA 修正：現價擠進同一行的目標價前面（`現價 → 目標`）。
      // SW-10（#340，Owner 真機驗收）：補回「還需 +xx%」（Artifact A
      // 首頁劇本卡的既有欄位），跟桌面版 `ScenarioList.tsx` 用同一個
      // `requiredMovePct()`／`formatMove()`。
      // CLAUDE-MOBILE-CARD-VERTICAL-ROWS-001：價格劇本與目標時間各自一排。
      expect(card.querySelector(".compact-price-row")!.textContent)
        .toBe("$100.00 → $120.00");
      expect(card.querySelector(".compact-target-time-row")!.textContent)
        .toBe("2028-05 · 還需 +20.0%");
      // SW-11（#341，Owner 真機驗收）：正常成功狀態不再畫綠點——幾乎
      // 每張卡平常都是這個狀態，額外的 icon 只剩視覺噪音，見下方
      // 「只在需要注意的狀態才顯示 signal-dot」那條測試。
      expect(within(card).queryByTitle("狀態：正常")).not.toBeInTheDocument();

      // 第二層
      expect(within(card).getByText("123.4%")).toBeInTheDocument();
      expect(within(card).getByText(/Bull Call Spread/)).toBeInTheDocument();
      expect(within(card).getByText(/買 118 \/ 賣 122/)).toBeInTheDocument();

      // 第三層
      expect(within(card).getByText(/Exp 2026-09-18/)).toBeInTheDocument();
      expect(within(card).getByText("653 天")).toBeInTheDocument();
      expect(within(card).getByText("8/4 05:30")).toBeInTheDocument();
    });

  // OPTION-CHASER-CLOSEOUT-001／002：手機版 compact row 與桌面版共用
  // 同一份 `formatRepresentativeSummary()`，這裡鏡射
  // ScenarioList.test.tsx 的同一條回歸——Butterfly champion 卡片顯示
  // 緊湊格式「Butterfly 106 / 109 / 112」，不換行不撐高卡片；詳細頁
  // 才顯示完整買賣履約價與口數（見 `detail.test.ts`）。
  it("Butterfly champion 卡片上顯示緊湊格式「Butterfly 106 / 109 / 112」，不換行不撐高卡片", () => {
    list([row({
      best_return: 5.67,
      representative_candidate: {
        strategy: "call-fly",
        legs: [
          { strike: 106, option_type: "call", side: "buy", quantity: 1 },
          { strike: 109, option_type: "call", side: "sell", quantity: 2 },
          { strike: 112, option_type: "call", side: "buy", quantity: 1 },
        ],
        expiry: "2026-09-18", baseline_return: 5.67,
      },
    })]);
    const card = screen.getByRole("listitem");
    expect(within(card).getByText("Butterfly 106 / 109 / 112")).toBeInTheDocument();
    expect(within(card).queryByText(/Call Butterfly/)).not.toBeInTheDocument();
    expect(within(card).queryByText(/買|賣|2×/)).not.toBeInTheDocument();
  });

  it("Single-leg champion 維持完整格式不變（OPTION-CHASER-CLOSEOUT-002）", () => {
    list([row({
      best_return: 0.82,
      representative_candidate: {
        strategy: "long-call",
        legs: [{ strike: 100, option_type: "call", side: "buy", quantity: 1 }],
        expiry: "2026-09-18", baseline_return: 0.82,
      },
    })]);
    const card = screen.getByRole("listitem");
    expect(within(card).getByText(/Long Call/)).toBeInTheDocument();
    expect(within(card).getByText(/買 100/)).toBeInTheDocument();
  });

  it("代表候選為 null 時報酬率與策略欄都顯示「—」，不是編一組假的候選", () => {
    list([row({ best_return: null, latest_analyzed_at: null,
                representative_candidate: null })]);
    const card = screen.getByRole("listitem");
    // 報酬率與策略欄剛好都是「—」，兩處都要出現才算數。
    expect(within(card).getAllByText("—")).toHaveLength(2);
    expect(card.querySelector(".compact-strategy")!.textContent).toBe("—");
  });

  it("依收益率降序、紅燈沉底，沿用 scenarios.sortScenarios 同一套規則", () => {
    list([
      row({ id: "a", symbol: "AAA", best_return: 0.2 }),
      row({ id: "b", symbol: "BBB", best_return: 9.9, expired: true }),
      row({ id: "c", symbol: "CCC", best_return: 2.0 }),
    ]);
    const symbols = screen.getAllByRole("listitem")
      .map((li) => li.querySelector(".compact-symbol")!.textContent);
    expect(symbols).toEqual(["CCC", "AAA", "BBB"]);
  });

  describe("CLAUDE-MOBILE-CARD-OVERLAP-001：策略 pill 不再壓到 Exp 那一列", () => {
    const longCall = () => row({
      best_return: 312.4, days_to_anchor: 806, target_anchor: "2028-12-15",
      representative_candidate: {
        strategy: "long-call",
        legs: [{ strike: 900, option_type: "call", side: "buy", quantity: 1 }],
        expiry: "2028-12-15", baseline_return: 312.4,
      },
    });

    it("pill 在自己獨立的一列：不在右欄（報酬率底下）裡，排在主列與 Exp 列之間", () => {
      list([longCall()]);
      const card = screen.getByRole("listitem");
      const pill = card.querySelector(".compact-strategy-pill") as HTMLElement;
      expect(pill).toHaveTextContent("Long Call");
      expect(pill).toHaveTextContent("買 900");
      // 造成重疊的結構條件：pill 疊在右欄報酬率底下、讓右欄比左欄高。
      expect(card.querySelector(".compact-right .compact-strategy-pill")).toBeNull();
      expect(card.querySelector(".compact-main-row .compact-strategy-pill")).toBeNull();
      const pillRow = pill.parentElement as HTMLElement;
      expect(pillRow).toHaveClass("compact-strategy-row");
      // 文件順序：主列 → pill 列 → Exp 列，三者是同一層的兄弟節點。
      const blocks = Array.from(pillRow.parentElement!.children)
        .map((el) => el.className.split(" ")[0])
        .filter((c) => ["compact-main-row", "compact-strategy-row", "compact-tier3"].includes(c));
      expect(blocks).toEqual(["compact-main-row", "compact-strategy-row", "compact-tier3"]);
      // 報酬率仍留在右欄原位。
      expect(card.querySelector(".compact-right .compact-metric")).toHaveTextContent("31240.0%");
    });

    it("Exp 列完整保留，文案不變", () => {
      list([longCall()]);
      const tier3 = screen.getByRole("listitem").querySelector(".compact-tier3")!;
      expect(tier3).toHaveTextContent(/^Exp 2028-12-15 · 806 天 · /);
      expect(tier3.querySelector(".compact-strategy-pill")).toBeNull();
    });

    it("CSS：pill 列走正常 flow（不是 absolute overlay），pill 規則改掛在新的列上", () => {
      const rule = (selector: string) => {
        const at = stylesCss.indexOf(`\n${selector} {`);
        return at < 0 ? null : stylesCss.slice(at, stylesCss.indexOf("}", at));
      };
      const rowRule = rule(".compact-strategy-row");
      expect(rowRule).not.toBeNull();
      expect(rowRule).toMatch(/display:\s*flex/);
      expect(rowRule).not.toMatch(/position:\s*absolute/);
      // 明確的垂直間距：光是換列，pill 底邊到 Exp 列仍只有父層 1px gap。
      expect(rowRule).toMatch(/margin-bottom:\s*[3-9]px/);
      // 沿用 SW-11 的 pill 尺寸規則（不改字級），選擇器換成新的列。
      expect(stylesCss).toMatch(/\.compact-strategy-row \.compact-strategy-pill,\s*\n\.lib-cell-champion \.compact-strategy-pill \{/);
      expect(stylesCss).not.toMatch(/\.compact-right \.compact-strategy-pill/);
    });
  });

  describe("CLAUDE-MOBILE-CARD-VERTICAL-ROWS-001：資訊一人一排，不再搶橫向空間", () => {
    it("DOM 順序：主列（身分＋報酬率）→ 價格 → 目標時間 → 策略 → Exp，都是同一層的兄弟節點", () => {
      list([row({ target_month: "2028-12" })]);
      const card = screen.getByRole("listitem");
      const tap = card.querySelector(".compact-card-tap") as HTMLElement;
      const rows = [
        ".compact-main-row", ".compact-price-row", ".compact-target-time-row",
        ".compact-strategy-row", ".compact-tier3",
      ];
      // 每一排都是 tap 區的直接子節點，且文件順序由上而下。
      const positions = rows.map((sel) =>
        Array.from(tap.children).findIndex((el) => el.matches(sel)));
      expect(positions.every((i) => i >= 0)).toBe(true);
      expect([...positions].sort((a, b) => a - b)).toEqual(positions);
      // 主列只剩身分＋報酬率：價格、目標時間不再擠在左欄裡跟報酬率搶寬度。
      const main = card.querySelector(".compact-main-row") as HTMLElement;
      expect(main.querySelector(".compact-price-row, .compact-target-time-row, .compact-spot")).toBeNull();
      expect(main.querySelector(".compact-right .compact-metric")).not.toBeNull();
      expect(main.querySelector(".compact-headline")).toHaveTextContent("TLT");
    });

    it("縮字機制已移除：價格／目標時間／策略都沒有 inline font-size", () => {
      list([row()]);
      const card = screen.getByRole("listitem");
      for (const sel of [".compact-price-row", ".compact-target-time-row", ".compact-strategy-pill"]) {
        expect((card.querySelector(sel) as HTMLElement).getAttribute("style")).toBeNull();
      }
    });

    it("CSS：新的兩排沿用原本 12px、單行 ellipsis 只當最後手段；手機 pill 用整排寬度，桌面維持 104px", () => {
      const rule = (selector: string) => {
        const at = stylesCss.indexOf(`\n${selector} {`);
        return at < 0 ? null : stylesCss.slice(at, stylesCss.indexOf("\n}", at));
      };
      const rows = rule(".compact-target-time-row");
      expect(rows).toMatch(/font-size:\s*12px/);
      expect(rows).toMatch(/text-overflow:\s*ellipsis/);
      // 手機 pill 用整排寬度（扣掉右下角動作鈕的避讓）；桌面欄位維持 104px。
      expect(rule(".compact-strategy-row .compact-strategy-pill"))
        .toMatch(/max-width:\s*calc\(100% - var\(--compact-actions-clearance\)\)/);
      // 共用的 SW-11 規則也以這個選擇器開頭一行，桌面專屬的寬度規則是最後一條。
      const desktopAt = stylesCss.lastIndexOf("\n.lib-cell-champion .compact-strategy-pill {");
      expect(stylesCss.slice(desktopAt, stylesCss.indexOf("\n}", desktopAt)))
        .toMatch(/max-width:\s*104px/);
      // 舊兩欄搶寬度的規則已退場。
      expect(rule(".compact-target")).toBeNull();
    });
  });

  it("距到期天數保留但併入第三層，不獨立成一列", () => {
    list([row({ days_to_anchor: -3 })]);
    const card = screen.getByRole("listitem");
    expect(within(card).getByText("已過期 3 天")).toBeInTheDocument();
    // SW-10（#340）：`.compact-tier1`／`.compact-tier2` 合併成單一
    // `.compact-main-row`（見 `styles.css` 同名選擇器說明）後，主要
    // 資訊列＋第三層是兩個區塊，不是三個——沒有第三個獨立的「距到期」
    // 區塊。
    expect(card.querySelectorAll(
      ".compact-main-row, .compact-tier3").length).toBe(2);
  });

  it("整列是真正的連結，可及名稱不被 aria-label 取代掉列上內容", () => {
    list([row()]);
    const link = screen.getByRole("link");
    expect(link).toHaveAttribute("href", "#/s/a");
    expect(link).not.toHaveAttribute("aria-label");
    // 可及名稱仍包含卡片上的關鍵資訊（symbol、報酬率），不是只有一句
    // 「查看詳細」——沿用 V5／#53 既有教訓。
    expect(link).toHaveAccessibleName(/TLT/);
    expect(link).toHaveAccessibleName(/123\.4%/);
  });

  it("封存鈕不巢狀在連結裡（互動元素不可巢狀互動元素），但仍可操作", async () => {
    const onArchive = vi.fn();
    list([row({ id: "a", symbol: "AAA" })], { onArchive });
    const card = screen.getByRole("listitem");
    const link = within(card).getByRole("link");
    const archiveButton = within(card).getByRole("button", { name: /封存/ });

    expect(link).not.toContainElement(archiveButton);
    await userEvent.click(archiveButton);
    expect(onArchive).toHaveBeenCalledWith("a");
  });

  it("刷新失敗顯示分層說明與重試入口，但過期劇本不重複顯示", () => {
    list([row({ id: "a", expired: false })], {
      failures: { a: { stage: "fetch", message: "抓不到 TLT 的報價" } },
    });
    expect(screen.getByText(/抓不到報價/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /重試/ })).toBeInTheDocument();
  });

  it("已過期的劇本不顯示刷新失敗與重試", () => {
    list([row({ id: "a", expired: true })], {
      failures: { a: { stage: "fetch", message: "抓不到" } },
    });
    expect(screen.getByText("已過期，不再刷新")).toBeInTheDocument();
    expect(screen.queryByText(/抓不到報價/)).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /重試/ })).not.toBeInTheDocument();
  });

  it("久未刷新標「舊資料」，正常燈號不畫（SW-11／#341）", () => {
    list([row({ latest_analyzed_at: "2026-08-01T09:30:00+00:00" })]);
    const card = screen.getByRole("listitem");
    expect(within(card).getByText("舊資料")).toBeInTheDocument();
    expect(within(card).queryByTitle("狀態：正常")).not.toBeInTheDocument();
  });

  it("SW-11（#341，Owner 真機驗收）：signal-dot 只在真正需要注意的狀態顯示——刷新失敗畫黃點、已過期畫紅點，正常成功不畫", () => {
    list(
      [row({ id: "a", expired: false }), row({ id: "b", expired: true })],
      { failures: { a: { stage: "fetch", message: "抓不到 TLT 的報價" } } },
    );
    const cards = screen.getAllByRole("listitem");
    expect(within(cards[0]).getByTitle("狀態：刷新失敗")).toBeInTheDocument();
    expect(within(cards[1]).getByTitle("狀態：已過期")).toBeInTheDocument();
  });

  it("一個劇本都沒有時指引使用者往上面的新增入口，不是空白畫面", () => {
    list([]);
    expect(screen.getByText(/還沒有劇本/)).toBeInTheDocument();
    expect(screen.getByText(/建立劇本/)).toBeInTheDocument();
  });

  it("SW-10（#340，Owner 真機驗收）：畫面上不再印計算口徑說明——完整" +
     "說法收進設定→免責聲明", () => {
    list([row()]);
    expect(screen.queryByText(/最差成交價/)).not.toBeInTheDocument();
  });
});

describe("批次選取移入垃圾桶（TR6／#91）", () => {
  it("一般狀態：垃圾桶批次選取入口在，封存鈕維持圖示可及名稱", () => {
    list([row()]);
    expect(screen.getByRole("button", { name: "選取要移入垃圾桶的劇本" }))
      .toBeInTheDocument();
    expect(screen.getByRole("button", { name: "封存 TLT 2028-05" }))
      .toBeInTheDocument();
  });

  it("選取模式：封存鈕不見了，換成 checkbox；批次操作列顯示已選數量",
     () => {
    list([row({ id: "a", symbol: "AAA" }), row({ id: "b", symbol: "BBB" })],
         { selectMode: true, selectedIds: new Set(["a"]) });

    expect(screen.queryByRole("button", { name: "封存 AAA 2028-05" }))
      .not.toBeInTheDocument();
    expect(screen.getByText("已選 1 個")).toBeInTheDocument();
  });

  it("點整列是切換選取，不是導向詳細頁", async () => {
    const onToggleSelect = vi.fn();
    list([row({ id: "a", symbol: "AAA" })],
         { selectMode: true, onToggleSelect });

    await userEvent.click(screen.getByRole("link", { name: /AAA/ }));

    expect(onToggleSelect).toHaveBeenCalledWith("a");
  });

  it("已選 0 個時「移入垃圾桶」鈕停用", () => {
    list([row()], { selectMode: true });
    expect(screen.getByRole("button", { name: "移入垃圾桶" })).toBeDisabled();
  });

  it("確認批次移入垃圾桶會呼叫回呼", async () => {
    const onConfirmBatchArchive = vi.fn();
    list([row({ id: "a" })],
         { selectMode: true, selectedIds: new Set(["a"]), onConfirmBatchArchive });

    await userEvent.click(screen.getByRole("button", { name: "移入垃圾桶" }));

    expect(onConfirmBatchArchive).toHaveBeenCalledTimes(1);
  });

  it("取消選取模式會呼叫回呼", async () => {
    const onCancelSelectMode = vi.fn();
    list([row()], { selectMode: true, onCancelSelectMode });

    await userEvent.click(screen.getByRole("button", { name: "取消" }));

    expect(onCancelSelectMode).toHaveBeenCalledTimes(1);
  });
});

describe("更新中徽章＋鎖定（T08／#196 P1 首次引入；PC-05／#202 恢復反灰＋" +
        "不可點入）", () => {
  afterEach(() => {
    window.location.hash = "";
  });

  it("更新中的列項標「更新中」、反灰，但仍顯示上一輪的舊資料", () => {
    const { container } = list([row({ id: "a", best_return: 2.5 })],
                               { updatingIds: new Set(["a"]) });

    expect(screen.getByText("更新中")).toBeInTheDocument();
    expect(container.querySelector(".compact-card.locked")).toBeInTheDocument();
    expect(screen.getByText("250.0%")).toBeInTheDocument();
  });

  it("PC-05（#202）：點更新中的列項不會導向詳細頁——href 仍在，但點擊" +
     "被攔截", async () => {
    window.location.hash = "";
    list([row({ id: "a", symbol: "AAA" })], { updatingIds: new Set(["a"]) });

    const link = screen.getByRole("link", { name: /AAA/ });
    expect(link).toHaveAttribute("href", "#/s/a");
    await userEvent.click(link);

    expect(window.location.hash).toBe("");
  });

  it("不是更新中的列項點下去正常導向詳細頁（對照組）", async () => {
    window.location.hash = "";
    list([row({ id: "a", symbol: "AAA" })], { updatingIds: new Set() });

    await userEvent.click(screen.getByRole("link", { name: /AAA/ }));

    expect(window.location.hash).toBe("#/s/a");
  });

  it("不是更新中的列項顯示一般燈號，不是「更新中」，也不帶 locked class", () => {
    const { container } = list([row({ id: "a" })], { updatingIds: new Set() });
    expect(screen.queryByText("更新中")).not.toBeInTheDocument();
    expect(container.querySelector(".locked")).not.toBeInTheDocument();
  });

  it("批次選取模式下，更新中的列項一樣點得到 checkbox 切換選取", async () => {
    const onToggleSelect = vi.fn();
    list([row({ id: "a", symbol: "AAA" })], {
      updatingIds: new Set(["a"]), selectMode: true, onToggleSelect,
    });

    await userEvent.click(screen.getByRole("link", { name: /AAA/ }));

    expect(onToggleSelect).toHaveBeenCalledWith("a");
  });
});

describe("刷新失敗卡片兩態（OD-03／#242，REPAIR-05）", () => {
  afterEach(() => {
    window.location.hash = "";
  });

  it("A：曾經至少成功分析過——卡片反灰、頭條說明是舊結果、仍可點入" +
     "詳細頁、保留重試", async () => {
    window.location.hash = "";
    const { container } = list(
      [row({ id: "a", symbol: "AAA", best_return: 1.5 })],
      { failures: { a: { stage: "fetch", message: "抓不到 AAA 的報價" } } },
    );

    expect(container.querySelector(".compact-card.failed")).toBeInTheDocument();
    // 更新中那個 `.locked` 不該同時出現——updating 與 failure 是兩個
    // 獨立 state，這裡壓根沒有 updating。
    expect(container.querySelector(".compact-card.locked")).not.toBeInTheDocument();
    expect(screen.getByText("更新失敗，目前顯示上一次成功結果"))
      .toBeInTheDocument();
    expect(screen.getByText(/抓不到 AAA 的報價/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /重試/ })).toBeInTheDocument();

    // 仍是完全可點的連結——舊結果本身還在，點進去看得到。
    const link = screen.getByRole("link", { name: /AAA/ });
    expect(link).toHaveAttribute("href", "#/s/a");
    await userEvent.click(link);
    expect(window.location.hash).toBe("#/s/a");
  });

  it("B：從未成功分析過——卡片反灰、頭條說明尚無可用結果、仍可點入" +
     "詳細頁（落到既有「尚未分析」空狀態）、保留重試", async () => {
    window.location.hash = "";
    const { container } = list(
      [row({ id: "a", symbol: "AAA", best_return: null,
            latest_analyzed_at: null, representative_candidate: null })],
      { failures: { a: { stage: "fetch", message: "抓不到 AAA 的報價" } } },
    );

    expect(container.querySelector(".compact-card.failed")).toBeInTheDocument();
    expect(screen.getByText("尚無可用分析結果")).toBeInTheDocument();
    expect(screen.getByText(/抓不到 AAA 的報價/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /重試/ })).toBeInTheDocument();

    // 沒有既有結果可看，但連結沒有被停用——落到詳細頁既有的「尚未
    // 分析」空狀態（`ScenarioDetail.tsx`），不是死路。
    const link = screen.getByRole("link", { name: /AAA/ });
    expect(link).toHaveAttribute("href", "#/s/a");
    await userEvent.click(link);
    expect(window.location.hash).toBe("#/s/a");
  });

  it("更新中時即使留著舊的失敗紀錄，也不顯示失敗兩態——這次嘗試還沒有" +
     "結論", () => {
    const { container } = list(
      [row({ id: "a", symbol: "AAA", best_return: 1.5 })],
      {
        failures: { a: { stage: "fetch", message: "抓不到 AAA 的報價" } },
        updatingIds: new Set(["a"]),
      },
    );

    expect(container.querySelector(".compact-card.failed")).not.toBeInTheDocument();
    expect(screen.queryByText("更新失敗，目前顯示上一次成功結果"))
      .not.toBeInTheDocument();
    expect(screen.queryByText(/抓不到 AAA 的報價/)).not.toBeInTheDocument();
    expect(screen.getByText("更新中")).toBeInTheDocument();
  });

  it("已過期時不顯示失敗兩態——沿用 #68 紅燈優先於黃燈", () => {
    const { container } = list(
      [row({ id: "a", symbol: "AAA", expired: true })],
      { failures: { a: { stage: "fetch", message: "抓不到 AAA 的報價" } } },
    );

    expect(container.querySelector(".compact-card.failed")).not.toBeInTheDocument();
    expect(screen.queryByText(/抓不到 AAA 的報價/)).not.toBeInTheDocument();
  });
});

describe("限流失敗（SCALE-05／#260）", () => {
  const blockedUntil = "2026-08-04T10:01:00+00:00";   // NOW + 60s

  // `useCountdownSeconds()` 讀的是真實系統時鐘（`Date.now()`），不是
  // `list()` 的 `now` prop（那個只影響 `isStale()` 的新鮮度判斷）——
  // 每個限流測試都要把系統時鐘釘在 `NOW`，倒數秒數才是可預期的值。
  beforeEach(() => {
    vi.useFakeTimers();
    vi.setSystemTime(NOW);
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it("AC-2：顯示結構化倒數與 headline，不是直接印 message 原文", () => {
    const { container } = list(
      [row({ id: "a", symbol: "AAA", best_return: 1.5 })],
      {
        failures: {
          a: {
            stage: "rate_limited", message: "AAA 的報價來源目前受限流",
            rateLimit: {
              blocked_until: blockedUntil, retry_after_seconds: 60,
              remaining_seconds: 60, last_success_at: null, incident: false,
            },
          },
        },
        now: NOW,
      },
    );

    expect(container.querySelector(".compact-card.failed")).toBeInTheDocument();
    expect(screen.getByText(/Cboe 資料來源目前限流中/)).toBeInTheDocument();
    expect(screen.getByText(/還要等約 60 秒才能重試/)).toBeInTheDocument();
    // AC-2：不解析 message 字串就知道還要等多久——message 原文不會
    // 出現在畫面上（那句話被結構化的倒數取代了）。
    expect(screen.queryByText(/AAA 的報價來源目前受限流/)).not.toBeInTheDocument();
  });

  it("持續性事故（incident）用不同的文案，指名 Cboe 而非本站問題", () => {
    list(
      [row({ id: "a", symbol: "AAA", best_return: 1.5 })],
      {
        failures: {
          a: {
            stage: "rate_limited", message: "x",
            rateLimit: {
              blocked_until: blockedUntil, retry_after_seconds: 60,
              remaining_seconds: 60, last_success_at: null, incident: true,
            },
          },
        },
        now: NOW,
      },
    );

    expect(screen.getByText(/Cboe 資料來源持續受限/)).toBeInTheDocument();
  });

  it("AC-4：限流失敗不影響既有兩態機制——曾成功過的劇本仍顯示上一次" +
     "成功結果與資料時間，不是被限流專屬文案蓋掉", () => {
    const { container } = list(
      [row({ id: "a", symbol: "AAA", best_return: 1.5,
            latest_analyzed_at: "2026-08-04T09:30:00+00:00" })],
      {
        failures: {
          a: {
            stage: "rate_limited", message: "x",
            rateLimit: {
              blocked_until: blockedUntil, retry_after_seconds: 60,
              remaining_seconds: 60, last_success_at: null, incident: false,
            },
          },
        },
        now: NOW,
      },
    );

    expect(container.querySelector(".compact-card.failed")).toBeInTheDocument();
    // 既有「known」兩態頭條照常出現——限流只是換掉分層說明那一句，
    // 不取代「這是不是舊結果」的既有告知。
    expect(screen.getByText("更新失敗，目前顯示上一次成功結果"))
      .toBeInTheDocument();
    // 上一次成功結果的報酬率（150.0%＝1.5）仍在畫面上，資料沒被清掉。
    expect(screen.getByText("150.0%")).toBeInTheDocument();
    expect(screen.getByText(/Cboe 資料來源目前限流中/)).toBeInTheDocument();
  });

  it("Regression Red Line：backoff 視窗內重試鈕 disabled，不允許 retry storm", () => {
    list(
      [row({ id: "a", symbol: "AAA", best_return: 1.5 })],
      {
        failures: {
          a: {
            stage: "rate_limited", message: "x",
            rateLimit: {
              blocked_until: blockedUntil, retry_after_seconds: 60,
              remaining_seconds: 60, last_success_at: null, incident: false,
            },
          },
        },
        now: NOW,
      },
    );

    expect(screen.getByRole("button", { name: /重試/ })).toBeDisabled();
  });

  it("AC-3：到期後倒數歸零、重試鈕恢復可按——用假時鐘推進到 blocked_until 之後", () => {
    list(
      [row({ id: "a", symbol: "AAA", best_return: 1.5 })],
      {
        failures: {
          a: {
            stage: "rate_limited", message: "x",
            rateLimit: {
              blocked_until: "2026-08-04T10:00:05+00:00",
              retry_after_seconds: 5, remaining_seconds: 5,
              last_success_at: null, incident: false,
            },
          },
        },
        now: NOW,
      },
    );

    expect(screen.getByRole("button", { name: /重試/ })).toBeDisabled();
    expect(screen.getByText(/還要等約 5 秒才能重試/)).toBeInTheDocument();

    act(() => {
      vi.advanceTimersByTime(6000);
    });

    expect(screen.getByRole("button", { name: /重試/ })).toBeEnabled();
    expect(screen.getByText(/可以重試了/)).toBeInTheDocument();
  });

  it("非限流失敗不受影響——重試鈕隨時可按", () => {
    list(
      [row({ id: "a", symbol: "AAA", best_return: 1.5 })],
      { failures: { a: { stage: "fetch", message: "抓不到 AAA 的報價" } } },
    );

    expect(screen.getByRole("button", { name: /重試/ })).toBeEnabled();
  });
});

describe("劇本庫的概覽欄位（QA 修正）", () => {
  it("現價跟目標價並排——卡片上要有比較基準，不然一排目標價沒有意義", () => {
    list([row({ spot: 82.11 })]);
    const card = screen.getByRole("listitem");
    expect(card.querySelector(".compact-spot")!.textContent).toBe("$82.11");
  });

  it("還沒分析過（沒有現價）顯示破折號，不是 0", () => {
    list([row({ spot: null, latest_analyzed_at: null, best_return: null,
                representative_candidate: null })]);
    const card = screen.getByRole("listitem");
    expect(card.querySelector(".compact-spot")!.textContent).toBe("—");
  });

  it("有填最高／最低就顯示出來", () => {
    list([row({ spot: 82.11, best_price: 120, worst_price: 100 })]);
    const card = screen.getByRole("listitem");
    const range = card.querySelector(".compact-range")!;
    expect(range.textContent).toContain("最低 $100.00");
    expect(range.textContent).toContain("最高 $120.00");
  });

  it("只填一端時另一端顯示破折號，那一行仍然出現", () => {
    list([row({ best_price: 120, worst_price: null })]);
    const range = screen.getByRole("listitem").querySelector(".compact-range")!;
    expect(range.textContent).toContain("最高 $120.00");
    expect(range.textContent).toContain("最低 —");
  });

  it("兩端都沒填就整行不畫——compact row 的密度不該被空資料吃掉", () => {
    list([row({ best_price: null, worst_price: null })]);
    expect(screen.getByRole("listitem").querySelector(".compact-range"))
      .toBeNull();
  });
});

describe("方向標籤（OG-09／#319）", () => {
  it("目標價高於現價顯示「看漲」，套用 up 修飾類", () => {
    list([row({ spot: 100, target_price: 120 })]);
    const card = screen.getByRole("listitem");
    const tag = within(card).getByText("看漲");
    expect(tag).toHaveClass("tag", "up");
  });

  it("目標價低於現價顯示「看跌」，套用 down 修飾類", () => {
    list([row({ spot: 100, target_price: 80 })]);
    const card = screen.getByRole("listitem");
    const tag = within(card).getByText("看跌");
    expect(tag).toHaveClass("tag", "down");
  });

  it("目標價恰好等於現價顯示「持平」，套用 flat 修飾類（T17／#234 既有" +
     "持平劇本語意，無容忍帶）", () => {
    list([row({ spot: 100, target_price: 100 })]);
    const card = screen.getByRole("listitem");
    const tag = within(card).getByText("持平");
    expect(tag).toHaveClass("tag", "flat");
  });

  it("尚未成功分析過（spot 為 null）不畫任何方向標籤——不是猜一個假的" +
     "方向", () => {
    list([row({ spot: null, latest_analyzed_at: null, best_return: null,
                representative_candidate: null })]);
    const card = screen.getByRole("listitem");
    expect(within(card).queryByText("看漲")).not.toBeInTheDocument();
    expect(within(card).queryByText("看跌")).not.toBeInTheDocument();
    expect(within(card).queryByText("持平")).not.toBeInTheDocument();
  });
});

describe("Logo 404 留白（OG-09／#319，row 層級覆蓋——`StockLogo.test.tsx`" +
        "只驗過元件本身孤立情境，AC 要求手機列上也要覆蓋到）", () => {
  it("Logo.dev 404 後 <img> 整個從列項消失，只留代號文字，不畫任何" +
     "替代圖形", () => {
    const { container } = list([row()]);
    const card = screen.getByRole("listitem");
    const img = container.querySelector("img")!;
    expect(img).toBeInTheDocument();

    fireEvent.error(img);

    expect(container.querySelector("img")).not.toBeInTheDocument();
    // 代號文字仍在，卡片其餘內容不受影響。
    expect(within(card).getByText("TLT")).toBeInTheDocument();
  });
});

describe("文案去術語（SW-09／#339 全站掃描，手機劇本庫）", () => {
  it("清單文字不含開發者詞彙", () => {
    const { container } = list([row()]);
    const text = container.textContent ?? "";
    for (const banned of BANNED_JARGON) {
      expect(text).not.toContain(banned);
    }
  });
});

describe("策略已被全域政策停用的劇本（V3.1-T1／#421）", () => {
  it("存的策略全被停用：卡片標示「策略已停用，僅保留歷史結果」", () => {
    list([row({ strategy_policy: { active: [], disabled: ["butterfly"], all_disabled: true } })]);
    expect(screen.getByText("策略已停用，僅保留歷史結果")).toBeInTheDocument();
  });

  it("還有啟用中的策略（只是部分被停用）：不顯示停用標示", () => {
    list([row({ strategy_policy: { active: ["single-leg"], disabled: ["butterfly"], all_disabled: false } })]);
    expect(screen.queryByText("策略已停用，僅保留歷史結果")).not.toBeInTheDocument();
  });

  it("舊版回應沒有 strategy_policy 欄位：照常顯示、不報錯", () => {
    list([row()]);
    expect(screen.queryByText("策略已停用，僅保留歷史結果")).not.toBeInTheDocument();
  });
});
