/**
 * BottomNav（UI-IMPL-002／#092 既有元件）——本檔案是 code review 跟進
 * （OG-09／#319，Spec 軸）新增：AC「底部分頁各自導向正確 hash，當前
 * tab 有指示」先前只有「hash 正確」半邊有測試（散落在 `App.test.tsx`
 * 的各種導覽流程裡），「當前 tab 指示」（`.mtab.on` class ＋
 * `aria-current="page"`）全站零測試涵蓋——即使機制本身在 OG-09 之前
 * 就已經正確存在。這裡直接測 `BottomNav` 這個小型展示元件本身，不必
 * 透過整個 `App` 掛載。
 *
 * SW-04（#333，Seed Warm）：「建立」分頁移除——見 `BottomNav.tsx`
 * 檔頭說明，唯一建立入口收斂到劇本庫首頁標題列。
 */
import { render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import BottomNav, { type BottomNavActive } from "./BottomNav";
import type { Role } from "./superuser";

// Normal 看得到的兩格（「分析師」只給 SU/SA，見檔尾那組測試；垃圾桶入口在劇本庫標題列，UX-01／#474）。
const ALL: Exclude<BottomNavActive, "opportunity">[] = ["library", "settings"];
const LABEL: Record<(typeof ALL)[number], string> = {
  library: "劇本庫",
  settings: "設定",
};

describe("BottomNav：兩格（Normal）、當前 tab 指示（OG-09／#319；SW-04／#333 起無建立分頁；UX-01／#474 起無垃圾桶）", () => {
  it.each(ALL)("active=%s 時只有那一個 tab 帶 .mtab.on 與 aria-current=\"page\"", (active) => {
    render(<BottomNav active={active} />);
    for (const tab of ALL) {
      const link = screen.getByRole("link", { name: new RegExp(LABEL[tab]) });
      if (tab === active) {
        expect(link.className).toBe("mtab on");
        expect(link).toHaveAttribute("aria-current", "page");
      } else {
        expect(link.className).toBe("mtab");
        expect(link).not.toHaveAttribute("aria-current");
      }
    }
  });

  it("Normal 只有兩個分頁（劇本庫、設定），沒有第二個建立入口，也沒有垃圾桶", () => {
    render(<BottomNav active="library" />);
    expect(screen.getAllByRole("link")).toHaveLength(2);
    expect(screen.queryByRole("link", { name: /垃圾桶/ })).not.toBeInTheDocument();
    expect(screen.queryByRole("link", { name: /建立/ })).not.toBeInTheDocument();
  });

  it("設定是真實 hash 連結", () => {
    render(<BottomNav active="library" />);
    expect(screen.getByRole("link", { name: /設定/ })).toHaveAttribute("href", "#/settings");
  });

  it("導覽本身有 aria-label 可辨識", () => {
    render(<BottomNav active="library" />);
    expect(screen.getByRole("navigation", { name: "主要導覽" })).toBeInTheDocument();
  });

  it("SW-11（#341，Owner 真機驗收）：`.mtabs` 改用 fixed 定位（root cause 見" +
     "檔頭說明）後，元件多渲染一個 `.mtabs-spacer` 補回原本 sticky 版本" +
     "佔用的版面空間——兩者是手足關係，spacer 排在 nav 前面", () => {
    const { container } = render(<BottomNav active="library" />);
    const spacer = container.querySelector(".mtabs-spacer");
    const nav = screen.getByRole("navigation", { name: "主要導覽" });

    expect(spacer).toBeInTheDocument();
    expect(spacer).toHaveAttribute("aria-hidden", "true");
    // Spacer 在文件順序上排在 nav 之前——CSS `height` 才補得回原本
    // sticky 版本留在文件流裡的那份空間，順序顛倒就沒有意義。
    expect(
      spacer!.compareDocumentPosition(nav) & Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
  });
});

describe("BottomNav：分析師分頁只給 Super User／Super Admin（OS-05／#394；UX-01／#474 改名）", () => {
  function stubRole(role: Role) {
    vi.stubGlobal("fetch", vi.fn(async () => ({
      ok: true, status: 200, headers: new Headers(), json: async () => ({ role }),
    }) as Response));
  }

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it.each(["superuser", "superadmin"] as const)("%s：三格「劇本庫｜分析師｜設定」，「分析師」連到分析師頁", async (role) => {
    stubRole(role);
    render(<BottomNav active="opportunity" />);
    const tab = await screen.findByRole("link", { name: /分析師/ });
    expect(tab).toHaveAttribute("href", "#/opportunity");
    expect(tab).toHaveAttribute("aria-current", "page");
    expect(screen.getAllByRole("link").map((a) => a.textContent))
      .toEqual(["劇本庫", "分析師", "設定"]);
    expect(screen.queryByText("機會")).not.toBeInTheDocument();
  });

  it("normal：兩格、沒有分析師分頁", async () => {
    stubRole("normal");
    render(<BottomNav active="library" />);
    await new Promise((r) => setTimeout(r, 0));
    expect(screen.queryByRole("link", { name: /分析師/ })).not.toBeInTheDocument();
    expect(screen.getAllByRole("link")).toHaveLength(2);
  });
});
