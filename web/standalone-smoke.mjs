import {chromium, expect} from "@playwright/test";

const [executablePath, url, title, mode] = process.argv.slice(2);
const browser = await chromium.launch({executablePath, chromiumSandbox: true, timeout: 20000,
  proxy: {server: "http://127.0.0.1:9", bypass: "127.0.0.1"}});
try {
  const page = await browser.newPage();
  await page.goto(url);
  const project = page.locator(".library-row").filter({has: page.getByRole("heading", {name: title, exact: true})});
  await expect(project).toBeVisible();
  if (mode === "video") {
    await project.getByRole("button", {name: "Open approved video", exact: true}).click();
    await page.getByRole("button", {name: "Watch full video", exact: true}).click();
    const video = page.getByLabel("Current full episode video", {exact: true});
    await expect.poll(() => video.evaluate(el => el.readyState))
      .toBeGreaterThan(0);
    await video.evaluate(async el => { el.muted = true; await el.play(); });
    await expect.poll(() => video.evaluate(el => el.currentTime)).toBeGreaterThan(.1);
  }
  console.log("Fresh browser displayed the saved job" + (mode === "video" ? " and decoded its video." : "."));
} finally {
  await browser.close();
}
