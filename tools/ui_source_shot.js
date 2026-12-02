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
  const [url, out] = process.argv.slice(2);
  const browser = await chromium.launch({ channel: "msedge", headless: true });
  const page = await browser.newPage({ viewport: { width: 1440, height: 1000 } });
  const errors = [];
  page.on("pageerror", (error) => errors.push(String(error)));
  await page.goto(url, { waitUntil: "domcontentloaded", timeout: 30000 });
  await page.waitForFunction(
    () => document.querySelectorAll(".scene-tab").length >= 4,
    null, { timeout: 15000 });
  await page.evaluate(() => {
    const input = document.getElementById("token");
    input.value = "demo-admin-token";
    input.dispatchEvent(new Event("change", { bubbles: true }));
  });
  await page.click('.scene-tab[data-camera="cam-school"]');
  await page.waitForFunction(
    () => document.getElementById("video-source").textContent
      .includes("cam-school"),
    null, { timeout: 15000 });
  await page.click("#source-toggle");
  await page.waitForSelector("#source-toolbar:not([hidden])");
  await page.waitForFunction(
    () => document.getElementById("source-scene").textContent
      .includes("cam-school"),
    null, { timeout: 15000 });
  const metrics = await page.evaluate(() => ({
    scene: document.getElementById("source-scene").textContent,
    sourceType: document.getElementById("source-type").value,
    source: document.getElementById("source-uri").value,
    filePath: document.getElementById("source-path").value,
    placeholder: document.getElementById("source-uri").placeholder,
    status: document.getElementById("source-status").textContent,
    tokenClass: document.getElementById("token").className,
    tokenTitle: document.getElementById("token").title,
  }));
  await page.screenshot({ path: out, fullPage: true });
  await browser.close();
  if (errors.length) throw new Error(errors.join("\n"));
  if (!metrics.scene.includes("护学让行") ||
      metrics.sourceType !== "rtsp" ||
      metrics.status !== "未接入" ||
      metrics.tokenClass !== "token admin") {
    throw new Error(JSON.stringify(metrics));
  }
  console.log(JSON.stringify(metrics));
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
