import { describe, expect, it } from "vitest";

import { pooledText } from "./OpportunityDetail";

describe("共識依據（雙股別，FINAL-B3／#461）", () => {
  it("白名單內雙股別：寫出合併的兩個代號、同一家券商只算一次、現價與策略仍是自己的", () => {
    const t = pooledText({ dual_class: { pooled_from: ["GOOG", "GOOGL"] } });
    expect(t).toContain("GOOG＋GOOGL");
    expect(t).toContain("同一家券商只算一次");
    expect(t).toContain("現價、選擇權鏈與策略是這一檔自己的");
  });

  it("沒有合併（絕大多數股票）或只有自己一個代號：不顯示任何字", () => {
    expect(pooledText(null)).toBeNull();
    expect(pooledText(undefined)).toBeNull();
    expect(pooledText({})).toBeNull();
    expect(pooledText({ dual_class: { pooled_from: ["GOOG"] } })).toBeNull();
  });
});
