// 用本机 Edge 渲染值守台截图（UI 验收用）
// 用法: node tools/ui_shot.js <url> <png路径> [等待毫秒] [宽x高]
function loadPlaywright() {
  try {
    return require("playwright");
  } catch (e) {
    const root = process.env.PLAYWRIGHT_NODE_MODULES;
    if (root) return require(require("path").join(root, "playwright"));
    throw e;
  }
}
const { chromium } = loadPlaywright();

(async () => {
  const [url, out, waitMs, size] = process.argv.slice(2);
  const [width, height] = (size || "1440x1000").split("x").map(Number);
  const browser = await chromium.launch({ channel: "msedge", headless: true });
  const page = await browser.newPage({ viewport: { width, height } });
  await page.goto(url, { waitUntil: "networkidle", timeout: 30000 });
  await page.waitForTimeout(Number(waitMs || 4000));
  await page.screenshot({ path: out, fullPage: true });
  await browser.close();
  console.log("screenshot ->", out);
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
