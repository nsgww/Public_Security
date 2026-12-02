function loadPlaywright() {
  try {
    return require("playwright");
  } catch (error) {
    const root = process.env.PLAYWRIGHT_NODE_MODULES;
    if (root) return require(require("path").join(root, "playwright"));
    throw error;
  }
}

const { chromium } = loadPlaywright();

(async () => {
  const [url, shot] = process.argv.slice(2);
  const browser = await chromium.launch({ channel: "msedge", headless: true });
  const page = await browser.newPage({ viewport: { width: 1440, height: 1100 } });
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
  await page.click('.scene-tab[data-camera="cam-square"]');
  await page.click("#zone-toggle");
  await page.waitForSelector("#zone-toolbar:not([hidden])");
  await page.waitForFunction(
    () => Array.from(document.getElementById("zone-select").options)
      .some((item) => item.textContent.includes("人员聚集区")),
    null, { timeout: 15000 });

  await page.click("#zone-add");
  await page.selectOption("#zone-kind", "rect");
  await page.selectOption("#zone-category", "watch");
  await page.evaluate(() => {
    const input = document.getElementById("zone-name");
    input.value = "第二聚集区";
    input.dispatchEvent(new Event("input", { bubbles: true }));
    input.dispatchEvent(new Event("change", { bubbles: true }));
  });

  const canvas = page.locator("#zone-canvas");
  const box = await canvas.boundingBox();
  const x1 = box.x + box.width * 0.35;
  const y1 = box.y + box.height * 0.34;
  const x2 = box.x + box.width * 0.56;
  const y2 = box.y + box.height * 0.62;

  await page.mouse.move(x1, y1);
  await page.mouse.down();
  await page.mouse.move(x2, y2, { steps: 8 });
  await page.mouse.up();
  await page.waitForTimeout(300);
  const created = await page.evaluate(() =>
    Array.from(document.getElementById("zone-select").options)
      .some((item) => item.textContent.includes("第二聚集区 [rect]")));
  if (!created) throw new Error("second watch rectangle was not created");

  await page.click("#zone-save");
  await page.waitForFunction(
    () => document.getElementById("zone-status").textContent === "已保存",
    null, { timeout: 15000 });

  const centerX = (x1 + x2) / 2;
  const centerY = (y1 + y2) / 2;
  await page.mouse.move(centerX, centerY);
  await page.mouse.down();
  await page.mouse.move(centerX + 18, centerY + 12, { steps: 6 });
  await page.mouse.up();
  await page.waitForTimeout(200);

  const vertexX = x1 + 18;
  const vertexY = y1 + 12;
  await page.mouse.move(vertexX, vertexY);
  await page.mouse.down();
  await page.mouse.move(vertexX + 12, vertexY + 10, { steps: 6 });
  await page.mouse.up();
  await page.waitForTimeout(200);

  await page.click("#zone-save");
  await page.waitForFunction(
    () => document.getElementById("zone-status").textContent === "已保存",
    null, { timeout: 15000 });

  const metrics = await page.evaluate(() => ({
    status: document.getElementById("zone-status").textContent,
    selected: document.getElementById("zone-select").selectedOptions[0].textContent,
    zones: Array.from(document.getElementById("zone-select").options)
      .map((item) => item.textContent),
    category: document.getElementById("zone-category").value,
    kind: document.getElementById("zone-kind").value,
  }));
  await page.screenshot({ path: shot, fullPage: true });
  await browser.close();
  if (errors.length) throw new Error(errors.join("\n"));
  if (metrics.category !== "watch" || metrics.kind !== "rect" ||
      !metrics.zones.some((item) => item.includes("第二聚集区 [rect]"))) {
    throw new Error(JSON.stringify(metrics));
  }
  console.log(JSON.stringify(metrics));
})().catch((error) => {
  console.error(error);
  process.exit(1);
});
