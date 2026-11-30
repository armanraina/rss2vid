import {chromium, expect} from "@playwright/test";

const [executablePath, url, title, mode] = process.argv.slice(2);
const browser = await chromium.launch({executablePath, chromiumSandbox: true, timeout: 20000,
  proxy: {server: "http://127.0.0.1:9", bypass: "127.0.0.1"}});
try {
  const page = await browser.newPage();
  await page.goto(url);
  const project = page.getByRole("button").filter({hasText: title});
  await expect(project).toBeVisible();
  if (mode === "video") {
    await project.click();
    await page.getByText("Fine tune look, audio, clips and review", {exact:true}).click();
    await page.getByRole("tab", {name: /^review$/i}).click();
    await expect.poll(() => page.locator(".artifacts video").first().evaluate(video => video.readyState))
      .toBeGreaterThan(0);
  }
  console.log("Fresh browser displayed the saved job" + (mode === "video" ? " and decoded its video." : "."));
} finally {
  await browser.close();
}
