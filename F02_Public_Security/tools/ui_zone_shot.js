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
  const page = await browser.newPage({ viewport: { width: 1440, height: 1100 } });
  const pageErrors = [];
  page.on("pageerror", (error) => pageErrors.push(String(error)));
  await page.goto(url, { waitUntil: "domcontentloaded", timeout: 30000 });
  await page.waitForSelector("#zone-toggle");
  await page.evaluate(() => {
    const input = document.getElementById("token");
    input.value = "demo-admin-token";
    input.dispatchEvent(new Event("change", { bubbles: true }));
  });
  await page.click("#zone-toggle");
  await page.waitForSelector("#zone-toolbar:not([hidden])");
  await page.waitForFunction(
    () => document.querySelectorAll("#zone-camera option").length > 1,
    null, { timeout: 15000 });
  await page.selectOption("#zone-camera", "cam-square");
  await page.waitForFunction(
    () => document.querySelectorAll("#zone-select option").length > 0 &&
      document.getElementById("zone-select").options[0].value !== "-1",
    null, { timeout: 15000 });
  await page.selectOption("#zone-select", "0");
  await page.waitForTimeout(1200);
  await page.selectOption("#zone-kind", "rect");
  await page.evaluate(() => {
    const input = document.getElementById("zone-name");
    input.value = "人员聚集区";
    input.dispatchEvent(new Event("input", { bubbles: true }));
    input.dispatchEvent(new Event("change", { bubbles: true }));
  });
  const canvas = page.locator("#zone-canvas");
  const box = await canvas.boundingBox();
  await page.mouse.move(box.x + box.width * 0.5, box.y + box.height * 0.6);
  await page.mouse.down();
  await page.mouse.move(
    box.x + box.width * 0.5 + 18, box.y + box.height * 0.6 + 8,
    { steps: 5 });
  await page.mouse.up();
  await page.waitForTimeout(300);
  const drawStatus = await page.locator("#zone-status").textContent();
  await page.click("#zone-save");
  try {
    await page.waitForFunction(
      () => document.getElementById("zone-status").textContent === "已保存",
      null, { timeout: 15000 });
  } catch (error) {
    console.error("save status:", await page.locator("#zone-status").textContent());
    await page.screenshot({ path: out + ".error.png", fullPage: true });
    throw error;
  }
  await page.click("#zone-add");
  await page.selectOption("#zone-kind", "rect");
  await page.evaluate(() => {
    const input = document.getElementById("zone-name");
    input.value = "测试矩形";
    input.dispatchEvent(new Event("input", { bubbles: true }));
    input.dispatchEvent(new Event("change", { bubbles: true }));
  });
  await page.mouse.move(box.x + box.width * 0.44, box.y + box.height * 0.45);
  await page.mouse.down();
  await page.mouse.move(
    box.x + box.width * 0.58, box.y + box.height * 0.62, { steps: 6 });
  await page.mouse.up();
  await page.waitForTimeout(300);
  const newRectCreated = await page.evaluate(() =>
    Array.from(document.getElementById("zone-select").options)
      .some((item) => item.textContent.includes("测试矩形 [rect]")));
  await page.click("#zone-delete");
  await page.click("#zone-save");
  await page.waitForFunction(
    () => document.getElementById("zone-status").textContent === "已保存",
    null, { timeout: 15000 });
  const metrics = await page.evaluate(() => ({
    status: document.getElementById("zone-status").textContent,
    camera: document.getElementById("zone-camera").value,
    scenario: document.getElementById("zone-scenario").value,
    zones: Array.from(document.getElementById("zone-select").options)
      .map((item) => item.textContent),
    canvas: [
      document.getElementById("zone-canvas").width,
      document.getElementById("zone-canvas").height,
    ],
  }));
  await page.screenshot({ path: out, fullPage: true });
  if (pageErrors.length) throw new Error(pageErrors.join("\n"));
  if (drawStatus !== "未保存") throw new Error("canvas click did not mark dirty");
  if (!newRectCreated) throw new Error("new rectangle was not created");
  console.log(JSON.stringify(metrics));
  await browser.close();
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
