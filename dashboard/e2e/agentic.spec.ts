import { test, expect } from "@playwright/test";

/**
 * AGNT — the agent-control screen. Runs against the live stack like the
 * other specs. Network failures of individual endpoints (a router still
 * being built answers 404) are not page errors; everything else on the
 * console is.
 */
const isNetworkNoise = (t: string) => /Failed to load resource|net::ERR_|status of 404/i.test(t);

test("/agent renders CTRL, QUEUE, ACTV and ALRT with no console errors", async ({ page }) => {
  const errors: string[] = [];
  page.on("console", (m) => {
    if (m.type() === "error" && !isNetworkNoise(m.text())) errors.push(m.text());
  });
  page.on("pageerror", (e) => errors.push(e.message));

  await page.goto("/agent", { waitUntil: "networkidle" });

  for (const id of ["panel-ctrl", "panel-queue", "panel-actv", "panel-alrt", "panel-log"]) {
    await expect(page.getByTestId(id), id).toBeVisible();
  }
  // Panel titles carry their function codes.
  for (const code of ["CTRL", "QUEUE", "ACTV", "ALRT"]) {
    await expect(page.locator(".panel-code", { hasText: new RegExp(`^${code}$`) }).first()).toBeVisible();
  }
  // Both order windows expose an AUTO / APPROVE control.
  await expect(page.getByTestId("mode-execute").getByRole("button", { name: "APPROVE" })).toBeVisible();
  await expect(page.getByTestId("mode-midday").getByRole("button", { name: "AUTO" })).toBeVisible();

  expect(errors, errors.join(" | ")).toEqual([]);
});

test("PAUSE kill switch is in the top bar and in CTRL, and needs a hold", async ({ page }) => {
  await page.goto("/agent", { waitUntil: "networkidle" });
  const top = page.getByTestId("pause-switch");
  await expect(top).toBeVisible();
  await expect(page.getByTestId("pause-switch-big")).toBeVisible();
  // A single click never arms it (press-and-hold ~700 ms is required).
  const before = await top.getAttribute("data-paused");
  if (before === "false" && (await top.isEnabled())) {
    await top.click();
    await page.waitForTimeout(400);
    await expect(top).toHaveAttribute("data-paused", "false");
  }
});

test("Alt+8 opens AGNT from the Launchpad", async ({ page }) => {
  await page.goto("/", { waitUntil: "domcontentloaded" });
  await expect(page.getByTestId("pause-switch")).toBeVisible(); // hydrated: hotkeys are bound
  await page.keyboard.press("Alt+Digit8");
  await expect(page).toHaveURL(/\/agent$/);
  await expect(page.getByTestId("panel-queue")).toBeVisible();
});
