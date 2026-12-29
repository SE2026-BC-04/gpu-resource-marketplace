import { writeFileSync } from "node:fs";

import { expect, test } from "@playwright/test";

const workerLogin = process.env.PHASE2_MANAGER_E2E_WORKER_LOGIN;
const clientLogin = process.env.PHASE2_MANAGER_E2E_CLIENT_LOGIN;
const password = process.env.PHASE2_MANAGER_E2E_PASSWORD;
const resultPath = process.env.PHASE2_MANAGER_E2E_RESULT_PATH;

test("T16: browser Worker listing reaches a committed Manager terminal outcome", async ({ page }) => {
  if (!workerLogin || !clientLogin || !password || !resultPath) {
    throw new Error("The disposable Manager E2E harness must provide seeded accounts and a result path.");
  }

  await page.goto("/#/login");
  await page.getByLabel("Tên đăng nhập").fill(workerLogin);
  await page.getByLabel("Mật khẩu").fill(password);
  await page.getByRole("button", { name: "Đăng nhập" }).click();
  await expect(page.getByRole("region", { name: "Tài khoản hiện tại" })).toContainText(workerLogin);

  const listingResponsePromise = page.waitForResponse((response) =>
    response.request().method() === "POST" &&
    new URL(response.url()).pathname === "/api/v1/gpu-listings",
  );
  await page.getByRole("link", { name: "Listing của tôi", exact: true }).click();
  await page.getByRole("button", { name: "Tạo Listing" }).click();
  await page.getByRole("textbox", { name: "Tên model GPU", exact: true }).fill("T16 Browser GPU");
  await page.getByRole("textbox", { name: "VRAM (GB)", exact: true }).fill("80");
  await page.getByRole("textbox", { name: "Tổng số GPU", exact: true }).fill("1");
  await page.getByRole("button", { name: "Lưu Listing" }).click();

  const listingResponse = await listingResponsePromise;
  expect(listingResponse.status()).toBe(201);
  const listingRequestId = listingResponse.headers()["x-request-id"];
  expect(listingRequestId).toMatch(/^[0-9a-f-]{36}$/);
  const listing = await listingResponse.json() as { id: string; status: string };
  expect(listing.status).toBe("ACTIVE");

  await page.getByRole("button", { name: "Đăng xuất" }).click();
  await expect(page.getByRole("heading", { name: "Đăng nhập" })).toBeVisible();
  await page.getByLabel("Tên đăng nhập").fill(clientLogin);
  await page.getByLabel("Mật khẩu").fill(password);
  await page.getByRole("button", { name: "Đăng nhập" }).click();
  await expect(page.getByRole("region", { name: "Tài khoản hiện tại" })).toContainText(clientLogin);

  await page.getByRole("link", { name: "Tổng quan", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Tổng quan" })).toBeVisible();
  await page.getByRole("link", { name: "Chợ GPU", exact: true }).click();
  await expect(page).toHaveURL(/#\/listings$/);
  await expect(
    page.locator(".listings-grid").getByRole("heading", { name: "T16 Browser GPU" }),
  ).toBeVisible();
  await page.getByRole("link", { name: "Thuê GPU", exact: true }).click();
  await expect(page).toHaveURL(/#\/jobs$/);

  const submitResponsePromise = page.waitForResponse((response) =>
    response.request().method() === "POST" &&
    new URL(response.url()).pathname === "/api/v1/jobs",
  );
  await page.getByLabel("GPU / Listing đang cho thuê").selectOption(listing.id);
  await page.getByLabel("Số lượng GPU").fill("1");
  await page.getByLabel("Thời lượng (giây)").fill("60");
  await page.getByRole("button", { name: "Đặt thuê GPU" }).click();
  const submitResponse = await submitResponsePromise;
  expect(submitResponse.status()).toBe(201);
  const jobRequestId = submitResponse.headers()["x-request-id"];
  expect(jobRequestId).toMatch(/^[0-9a-f-]{36}$/);
  const submitted = await submitResponse.json() as {
    id: string;
    status: string;
    listing_id: string;
  };
  expect(submitted.status).toBe("QUEUED");
  expect(submitted.listing_id).toBe(listing.id);

  const writeProgress = (readStatus: string) => writeFileSync(
    resultPath,
    JSON.stringify({
      listingId: listing.id,
      jobId: submitted.id,
      listingRequestId,
      jobRequestId,
      readStatus,
    }),
    "utf8",
  );
  // The Python harness uses this private temp file only if the browser journey
  // fails, so it can report allowlisted DB state without logging identifiers.
  writeProgress(submitted.status);

  const readJobDetail = async () => {
    await page.getByRole("link", { name: "Chợ GPU", exact: true }).click();
    await page.getByRole("link", { name: "Thuê GPU", exact: true }).click();
    const jobButton = page.getByRole("button", { name: new RegExp(submitted.id) });
    await expect(jobButton).toBeVisible();
    const detailResponsePromise = page.waitForResponse((response) =>
      response.request().method() === "GET" &&
      new URL(response.url()).pathname === `/api/v1/jobs/${submitted.id}`,
    );
    await jobButton.click();
    const response = await detailResponsePromise;
    expect(response.status()).toBe(200);
    const detail = await response.json() as { id: string; status: string };
    expect(detail.id).toBe(submitted.id);
    return detail.status;
  };

  const deadline = Date.now() + 110_000;
  const terminalStatuses = new Set(["COMPLETED", "FAILED"]);
  let readStatus = "QUEUED";
  while (!terminalStatuses.has(readStatus) && Date.now() < deadline) {
    readStatus = await readJobDetail();
    writeProgress(readStatus);
    if (!terminalStatuses.has(readStatus)) await page.waitForTimeout(1_000);
  }
  expect(["COMPLETED", "FAILED"]).toContain(readStatus);

});
