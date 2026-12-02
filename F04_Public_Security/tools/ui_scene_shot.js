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
  await page.click('.scene-tab[data-camera="cam-gate"]');
  await page.waitForFunction(
    () => document.getElementById("video-source").textContent
      .includes("cam-gate"),
    null, { timeout: 15000 });
  await page.waitForTimeout(1200);
  const metrics = await page.evaluate(() => ({
    active: document.querySelector(".scene-tab.active")?.getAttribute("data-camera"),
    selectedRow: document.querySelector(".cam.selected")?.getAttribute("data-camera"),
    scene: document.getElementById("video-scene").textContent,
    source: document.getElementById("video-source").textContent,
    preview: document.getElementById("preview").src,
  }));
  await page.screenshot({ path: out, fullPage: true });
  await browser.close();
  if (errors.length) throw new Error(errors.join("\n"));
  if (metrics.active !== "cam-gate" || metrics.selectedRow !== "cam-gate" ||
      !metrics.preview.includes("camera_id=cam-gate")) {
    throw new Error(JSON.stringify(metrics));
  }
  console.log(JSON.stringify(metrics));
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
