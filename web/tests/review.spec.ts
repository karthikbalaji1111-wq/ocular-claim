import { expect, test } from "@playwright/test";

test("shows protected photo overlay and exports an adjuster override", async ({ page }) => {
  await page.goto("/");
  await expect(page.getByText("Synthetic demo")).toBeVisible();
  await page.getByRole("button", { name: /DEMO-101-CRACK/ }).click();
  await expect(page.getByRole("heading", { name: "DEMO-101-CRACK" })).toBeVisible();
  await expect(page.getByAltText("Claim photo p-screen, screen closeup")).toBeVisible();
  await expect(page.locator("#photo-p-screen .detection")).toContainText("screen crack");
  await expect(page.getByRole("link", { name: "Message m-01" })).toHaveAttribute("href", "#message-m-01");
  const decision = page.getByLabel("Decision", { exact: true });
  await expect(decision).toHaveValue("");
  await page.getByLabel("Decision reason").fill("The device identifier requires an adjuster check.");
  await expect(page.getByRole("button", { name: "Record disposition" })).toBeDisabled();
  await decision.selectOption("MANUAL_REVIEW");
  await page.getByLabel("Override reason").fill("The device identifier requires an adjuster check.");
  await page.getByRole("button", { name: "Record disposition" }).click();
  await expect(page.getByText(/Revision \d+ · Export Completed/)).toBeVisible({ timeout: 20_000 });
  await expect(page.getByRole("heading", { name: "Evidence assessment" })
    .locator("..").locator("..").getByText("damage localized")).toBeVisible();
});

test("adds requested evidence and keeps the earlier assessment", async ({ page, request }) => {
  const headers = { Authorization: "Bearer demo-adjuster" };
  const queue = await request.get("/api/v1/claims", { headers });
  expect(queue.ok()).toBeTruthy();
  const rows = await queue.json() as { id: string; external_id: string }[];
  const source = rows.find((row) => row.external_id === "DEMO-101-CRACK");
  expect(source).toBeDefined();
  const sourceDetail = await request.get(`/api/v1/claims/${source!.id}`, { headers });
  const detail = await sourceDetail.json() as { photos: { id: string; upload_id: string }[] };
  const photo = detail.photos.find((item) => item.upload_id === "p-screen");
  expect(photo).toBeDefined();
  const path = `/api/v1/claims/${source!.id}/photos/${photo!.id}`;
  const grant = await request.post(path + "/access", { headers });
  const { token } = await grant.json() as { token: string };
  const png = await request.get(path, { headers: { ...headers, "X-Photo-Grant": token } });
  expect(png.ok()).toBeTruthy();

  await page.goto("/");
  await page.getByRole("button", { name: /DEMO-103-INCOMPLETE/ }).click();
  await page.getByLabel("Photo file").setInputFiles({
    name: "clear-closeup.png", mimeType: "image/png", buffer: await png.body(),
  });
  await page.getByRole("button", { name: "Upload photo" }).click();
  await expect(page.getByText("Evidence revision 2", { exact: false }).first()).toBeVisible();
  await expect(page.getByText("Evidence revision 1 · More evidence required")).toBeVisible();
  await expect(page.getByText("damage localized")).toBeVisible();
});
