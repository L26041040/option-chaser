/**
 * 手機頂欄（FIX-01／#476）：角色徽章在窄手機改簡寫，但完整名稱一直在 DOM（讀屏器、複製、既有查詢都是完整字），
 * 簡寫那份對讀屏器隱藏；Normal 沒有徽章；刷新按鈕與品牌字都在。版面不溢出是真實瀏覽器的事——見 `e2e/smoke.spec.ts`。
 */
import { render, screen, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import MobileTopBar from "./MobileTopBar";

let mockRole: "normal" | "superuser" | "superadmin" = "normal";
vi.mock("./useAuthRole", () => ({
  ROLE_LABELS: { normal: "Normal User", superuser: "Super User", superadmin: "Super Admin" },
  useAuthRole: () => mockRole,
}));

const renderBar = () => render(<MobileTopBar count={3} busy={false} runSummary={null} onRefresh={() => {}} />);

describe("MobileTopBar 角色徽章", () => {
  beforeEach(() => { mockRole = "normal"; });

  it("Normal：沒有徽章；品牌字與刷新按鈕都在", () => {
    renderBar();
    const nav = document.querySelector(".mnav") as HTMLElement;
    expect(nav.querySelector(".role")).toBeNull();
    expect(within(nav).getByText("Option Chaser")).toBeInTheDocument();
    expect(within(nav).getByRole("button", { name: "重新整理" })).toBeInTheDocument();
  });

  it.each([["superuser", "Super User", "SU"], ["superadmin", "Super Admin", "SA"]] as const)(
    "%s：完整名稱在 DOM、簡寫 %s 對讀屏器隱藏，圓點裝飾性隱藏", (role, full, short) => {
      mockRole = role;
      renderBar();
      const chip = document.querySelector(".mnav .role") as HTMLElement;
      expect(chip).toHaveClass(`role-${role}`);
      expect(within(chip).getByText(full)).toBeInTheDocument();
      expect(chip.querySelector(".role-label")).toHaveTextContent(full);
      expect(chip.querySelector(".role-short")).toHaveTextContent(short);
      expect(chip.querySelector(".role-short")).toHaveAttribute("aria-hidden", "true");
      expect(chip.querySelector(".dot")).toHaveAttribute("aria-hidden", "true");
      expect(screen.getAllByText(full)).toHaveLength(1);                     // 完整名稱只出現一次
    });

  it("右側徽章＋刷新按鈕在同一組（.mnav-end），品牌字在 .brand-name（最後關頭才會省略）", () => {
    mockRole = "superuser";
    renderBar();
    const end = document.querySelector(".mnav > .mnav-end") as HTMLElement;
    expect(end.querySelector(".role")).not.toBeNull();
    expect(end.querySelector(".mnav-refresh")).not.toBeNull();
    expect(document.querySelector(".mnav .brand .brand-name")).toHaveTextContent("Option Chaser");
    expect(document.querySelector(".mnav > .spacer")).toBeNull();
  });
});
