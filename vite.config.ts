import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

// 版本資訊（VERSION-DISPLAY-HOTFIX-001）：每次部署的建置當下壓進前端——Vercel 沒有執行期的
// 「部署時間」環境變數，建置時間就是這一次部署的時間；commit 取自 Vercel 系統環境變數。
const buildTime = new Date().toISOString();
const buildCommit = (process.env.VERCEL_GIT_COMMIT_SHA ?? "").slice(0, 7);

export default defineConfig({
  plugins: [react()],
  define: {
    __BUILD_TIME__: JSON.stringify(buildTime),
    __BUILD_COMMIT__: JSON.stringify(buildCommit),
  },
  test: {
    environment: "jsdom",
    globals: true,
    setupFiles: ["./src/test-setup.ts"],
    include: ["src/**/*.test.{ts,tsx}"],
  },
});
