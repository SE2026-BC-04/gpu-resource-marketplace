import { writeFileSync } from "node:fs";

import { expect, test } from "@playwright/test";

const workerLogin = process.env.PHASE1_E2E_WORKER_LOGIN;
const clientLogin = process.env.PHASE1_E2E_CLIENT_LOGIN;
const password = process.env.PHASE1_E2E_PASSWORD;
const resultPath = process.env.PHASE1_E2E_RESULT_PATH;

test("Public landing and Explorer are reachable without authentication at mobile widths", async ({ page }) => {
  const apiRequests: string[] = [];
  page.on("request", (request) => {
    if (new URL(request.url()).pathname.startsWith("/api/")) apiRequests.push(request.url());
  });

  for (const width of [1440, 768, 390, 320]) {
    await page.setViewportSize({ width, height: 900 });
    await page.goto("/");
    await expect(page.getByRole("heading", { name: /Khám phá tài nguyên GPU/ })).toBeVisible();
    await expect(page.getByRole("main")).toBeVisible();
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);

    if (width === 320) {
      await page.keyboard.press("Tab");
      await expect(page.getByRole("link", { name: "Tới nội dung chính" })).toBeFocused();
      await page.keyboard.press("Enter");
      await expect(page.locator("#public-content")).toBeFocused();
      expect(await page.locator("#public-content").evaluate((element) => getComputedStyle(element).outlineWidth)).toBe("3px");
    }

    const navigation = page.getByRole("navigation", { name: "Điều hướng công khai" });
    await navigation.getByRole("link", { name: "Đăng nhập" }).click();
    await expect(page).toHaveURL(/#\/login$/);
    await expect(page.getByRole("region", { name: "Đăng nhập vào Foxism" })).toBeVisible();
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
    const loginTargets = await page.evaluate(() =>
      Array.from(document.querySelectorAll<HTMLElement>(".fx-public-nav a, .fx-login-panel input, .fx-login-panel button"))
        .map((control) => control.getBoundingClientRect().height));
    expect(loginTargets.length).toBeGreaterThanOrEqual(7);
    expect(loginTargets.every((height) => height >= 44)).toBe(true);

    await navigation.getByRole("link", { name: "Explorer" }).click();
    await expect(page).toHaveURL(/#\/explorer$/);
    await expect(page.getByRole("heading", { name: "Explorer công khai" })).toBeVisible();
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
    await page.getByRole("link", { name: "Trang chủ Foxism" }).click();
    await expect(page).toHaveURL(/#\/home$/);
    await expect(page.getByRole("heading", { name: /Khám phá tài nguyên GPU/ })).toBeVisible();
  }

  expect(apiRequests).toHaveLength(0);
});

test("Worker creates a Listing and Client submits, views, and cancels a Job", async ({ page }) => {
  if (!workerLogin || !clientLogin || !password || !resultPath) {
    throw new Error("The PostgreSQL E2E harness must provide the seeded accounts and result path.");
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
  await page.getByRole("textbox", { name: "Tên model GPU", exact: true }).fill("E2E Browser GPU");
  await page.getByRole("textbox", { name: "VRAM (GB)", exact: true }).fill("80");
  await page.getByRole("textbox", { name: "Tổng số GPU", exact: true }).fill("4");
  await page.getByRole("button", { name: "Lưu Listing" }).click();

  const listingResponse = await listingResponsePromise;
  expect(listingResponse.status()).toBe(201);
  const listing = await listingResponse.json() as { id: string; status: string };
  expect(listing.status).toBe("ACTIVE");
  const listingCard = page.locator(".listings-grid article").filter({
    has: page.getByRole("heading", { name: "E2E Browser GPU" }),
  });
  await expect(
    page.locator(".listings-grid").getByRole("heading", { name: "E2E Browser GPU" }),
  ).toBeVisible();
  await expect(listingCard).toContainText("4 GPU trống (ảnh chụp)");
  await expect(listingCard).toContainText("Chưa có dữ liệu");
  await expect(listingCard).toContainText("Chưa xác nhận");

  // Exercise the real owner read and the inert funded write against PostgreSQL.
  const fundedPath = `/api/v1/gpu-listings/${listing.id}/funded-price`;
  const fundedRead = page.waitForResponse(response =>
    response.request().method() === "GET" && new URL(response.url()).pathname === fundedPath);
  await listingCard.getByRole("button", { name: "Giá thanh toán" }).click();
  expect((await fundedRead).status()).toBe(200);
  const fundedEditor = page.getByRole("region", { name: "Chỉnh sửa giá thanh toán" });
  await expect(fundedEditor).toContainText("Phiên bản Listing: 1");
  for (const width of [768, 390, 320]) {
    await page.setViewportSize({ width, height: 900 });
    await expect(fundedEditor.getByLabel("Giá mỗi GPU giây (đơn vị cơ sở)")).toBeVisible();
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
    const heights = await fundedEditor.locator("input:not(:disabled), button:not(:disabled)").evaluateAll(controls =>
      controls.map(control => control.getBoundingClientRect().height));
    expect(heights.length).toBeGreaterThan(0);
    expect(heights.every(height => height >= 44)).toBe(true);
  }
  await page.setViewportSize({ width: 1440, height: 900 });
  await fundedEditor.getByLabel("Giá mỗi GPU giây (đơn vị cơ sở)").focus();
  await page.keyboard.press("Tab");
  await expect(fundedEditor.getByRole("button", { name: "Đặt giá" })).toBeFocused();
  await fundedEditor.getByLabel("Giá mỗi GPU giây (đơn vị cơ sở)").fill("7");
  const fundedWrite = page.waitForResponse(response =>
    response.request().method() === "PATCH" && new URL(response.url()).pathname === fundedPath);
  const fundedReadback = page.waitForResponse(response =>
    response.request().method() === "GET" && new URL(response.url()).pathname === fundedPath);
  await fundedEditor.getByRole("button", { name: "Đặt giá" }).click();
  expect((await fundedWrite).status()).toBe(503);
  const readback = await fundedReadback;
  expect(readback.status()).toBe(200);
  expect(await readback.json()).toMatchObject({ price_per_gpu_second_base_units: null, listing_version: "1", price_version: "1" });
  await expect(fundedEditor.getByRole("alert")).toContainText("Đã tải lại giá trị đang lưu");
  await fundedEditor.getByRole("button", { name: "Đóng", exact: true }).click();

  // D-ACC/U01 preparation: exercise the real Provider Listing at mobile widths.
  // These are viewport/touch/browser assertions, not funded Quote acceptance.
  for (const width of [390, 320]) {
    await page.setViewportSize({ width, height: 900 });
    await expect(page.getByRole("region", { name: "Tổng hợp Listing trên trang này" })).toBeVisible();
    await expect(page.locator(".listings-grid").getByRole("heading", { name: "E2E Browser GPU" })).toBeVisible();
    const layout = await page.evaluate(() => ({
      documentWidth: document.documentElement.scrollWidth,
      controlHeights: Array.from(document.querySelectorAll<HTMLElement>(
        ".listings-shell button:not(:disabled), .listings-shell input, .listings-shell select",
      )).filter((control) => control.getBoundingClientRect().height > 0)
        .map((control) => control.getBoundingClientRect().height),
    }));
    expect(layout.documentWidth).toBeLessThanOrEqual(width);
    expect(layout.controlHeights.length).toBeGreaterThan(0);
    expect(layout.controlHeights.every((height) => height >= 44)).toBe(true);
  }
  await page.setViewportSize({ width: 1440, height: 900 });

  // Exercise the actual owner transitions before the Client submits a Job.
  for (const [action, expectedStatus, statusLabel, nextAction] of [
    ["pause", "PAUSED", "Đang tạm dừng", "Tiếp tục"],
    ["resume", "ACTIVE", "Đang hoạt động", "Tạm dừng"],
  ] as const) {
    const responsePromise = page.waitForResponse((response) =>
      response.request().method() === "POST" &&
      new URL(response.url()).pathname === `/api/v1/gpu-listings/${listing.id}/${action}`,
    );
    await listingCard.getByRole("button", { name: action === "pause" ? "Tạm dừng" : "Tiếp tục" }).click();
    if (action === "pause") await page.getByRole("button", { name: "Xác nhận tạm dừng" }).click();
    const response = await responsePromise;
    expect(response.status()).toBe(200);
    expect((await response.json() as { status: string }).status).toBe(expectedStatus);
    await expect(listingCard.getByRole("button", { name: nextAction })).toBeVisible();
    await expect(listingCard).toContainText(statusLabel);
    await expect(listingCard).toContainText(action === "pause" ? "Tạm dừng nhận Job mới" : "4 GPU trống (ảnh chụp)");
    const refreshResponsePromise = page.waitForResponse((candidate) =>
      candidate.request().method() === "GET" &&
      new URL(candidate.url()).pathname === "/api/v1/gpu-listings" &&
      new URL(candidate.url()).searchParams.get("scope") === "mine",
    );
    await page.getByRole("button", { name: "Làm mới", exact: true }).click();
    const refreshResponse = await refreshResponsePromise;
    expect(refreshResponse.status()).toBe(200);
    const refreshed = await refreshResponse.json() as { items: { id: string; status: string }[] };
    expect(refreshed.items).toContainEqual(expect.objectContaining({ id: listing.id, status: expectedStatus }));
    await expect(listingCard.getByRole("button", { name: nextAction })).toBeVisible();
    await expect(listingCard).toContainText(statusLabel);
  }

  await page.getByRole("button", { name: "Đăng xuất" }).click();
  await expect(page.getByRole("heading", { name: "Đăng nhập" })).toBeVisible();

  await page.getByLabel("Tên đăng nhập").fill(clientLogin);
  await page.getByLabel("Mật khẩu").fill(password);
  await page.getByRole("button", { name: "Đăng nhập" }).click();
  await expect(page.getByRole("region", { name: "Tài khoản hiện tại" })).toContainText(clientLogin);
  // Sign-out keeps the address of the last page, so go to the Dashboard explicitly.
  await page.goto("/#/workspace");
  await expect(page.getByRole("heading", { name: "Tổng quan" })).toBeVisible();
  await expect(page.getByRole("navigation", { name: "Điều hướng chính" })).toBeVisible();
  await expect(page.getByRole("link", { name: "Tổng quan", exact: true })).toHaveAttribute(
    "aria-current",
    "page",
  );
  await page.keyboard.press("Tab");
  await expect(page.getByRole("link", { name: "Tới nội dung chính" })).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(page.locator("#main-content")).toBeFocused();
  expect(await page.locator("#main-content").evaluate((element) => getComputedStyle(element).outlineWidth)).toBe("3px");

  for (const width of [1440, 768, 390, 320]) {
    await page.setViewportSize({ width, height: 900 });
    const menu = page.getByRole("button", { name: "Menu", exact: true });
    if (await menu.isVisible()) {
      expect((await menu.boundingBox())?.height).toBeGreaterThanOrEqual(44);
      if (await menu.getAttribute("aria-expanded") === "false") await menu.click();
    }
    const shell = await page.evaluate(() => ({
      documentWidth: document.documentElement.scrollWidth,
      navTargets: Array.from(document.querySelectorAll<HTMLElement>(".fx-nav-link"))
        .map((link) => link.getBoundingClientRect().height),
      logoutTarget: document.querySelector<HTMLElement>(".fx-topbar-account button")
        ?.getBoundingClientRect().height ?? 0,
    }));
    expect(shell.documentWidth).toBeLessThanOrEqual(width);
    expect(shell.navTargets).toHaveLength(5);
    expect(shell.navTargets.every((height) => height >= 44)).toBe(true);
    expect(shell.logoutTarget).toBeGreaterThanOrEqual(44);
  }
  await page.setViewportSize({ width: 1440, height: 900 });
  const clientListRequest = page.waitForRequest((request) =>
    request.method() === "GET" && new URL(request.url()).pathname === "/api/v1/gpu-listings",
  );
  await page.getByRole("link", { name: "Khám phá Chợ GPU" }).click();
  const clientRequest = await clientListRequest;
  await expect(page).toHaveURL(/#\/listings$/);
  await expect(
    page.locator(".listings-grid").getByRole("heading", { name: "E2E Browser GPU" }),
  ).toBeVisible();
  await page.setViewportSize({ width: 320, height: 900 });
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(320);
  await expect(page.getByText(/không phải báo giá thanh toán/)).toBeVisible();
  await expect(page.getByRole("button", { name: "Tạo Listing" })).toHaveCount(0);
  const clientCard = page.locator(".listings-grid article").filter({
    has: page.getByRole("heading", { name: "E2E Browser GPU" }),
  });
  await expect(clientCard).toContainText("4 GPU trống (ảnh chụp)");
  await expect(clientCard).toContainText("Chưa có dữ liệu");
  await expect(clientCard).toContainText("Chưa xác nhận");
  await clientCard.getByRole("button", { name: "Xem chi tiết" }).click();
  const detail = page.locator(".listings-panel");
  await expect(detail).toContainText("4 GPU trống (ảnh chụp)");
  await expect(detail).toContainText("Chưa có dữ liệu");
  await expect(detail).toContainText("Chưa xác nhận");
  await detail.getByRole("button", { name: "Đóng chi tiết" }).click();

  // Test-only response substitution checks the zero-free browser state. The
  // real API/DB journey above and below remains authoritative for Listing data.
  const catalogPattern = "**/api/v1/gpu-listings?*";
  await page.route(catalogPattern, async route => {
    const response = await route.fetch();
    const payload = await response.json() as { items: Record<string, unknown>[] };
    await route.fulfill({ response, json: {
      ...payload,
      items: payload.items.map(item => item.id === listing.id
        ? { ...item, allocated_gpu_count: 4, available_gpu_count: 0 }
        : item),
    } });
  });
  await page.getByRole("button", { name: "Làm mới", exact: true }).click();
  await expect(clientCard).toContainText("Không còn GPU trống");
  await expect(clientCard).toContainText("Chưa có dữ liệu");
  await expect(clientCard).toContainText("Chưa xác nhận");
  await page.unroute(catalogPattern);
  await page.getByRole("button", { name: "Làm mới", exact: true }).click();
  await expect(clientCard).toContainText("4 GPU trống (ảnh chụp)");
  await expect(clientCard.getByRole("button", { name: "Chỉnh sửa" })).toHaveCount(0);
  await expect(clientCard.getByRole("button", { name: "Tạm dừng" })).toHaveCount(0);
  await expect(clientCard.getByRole("button", { name: "Tiếp tục" })).toHaveCount(0);
  const authorization = await clientRequest.headerValue("authorization");
  expect(authorization).toBeTruthy();
  const listingUrl = new URL(`/api/v1/gpu-listings/${listing.id}`, clientRequest.url()).toString();
  const denied = await page.request.patch(listingUrl, {
    headers: { Authorization: authorization! },
    data: { total_gpu_count: 2 },
  });
  expect(denied.status()).toBe(403);
  const unchanged = await page.request.get(listingUrl, { headers: { Authorization: authorization! } });
  expect(unchanged.status()).toBe(200);
  expect(await unchanged.json()).toMatchObject({ id: listing.id, status: "ACTIVE", total_gpu_count: 4 });
  await page.setViewportSize({ width: 1440, height: 900 });

  await page.getByRole("link", { name: "Thuê GPU" }).click();
  await expect(page).toHaveURL(/#\/jobs$/);
  await expect(page.getByRole("heading", { name: "Thuê GPU", exact: true })).toBeVisible();
  await page.getByLabel("GPU / Listing đang cho thuê").selectOption(listing.id);
  await page.getByLabel("Số lượng GPU").fill("1");
  await page.getByLabel("Thời lượng (giây)").fill("60");
  const submitResponsePromise = page.waitForResponse((response) =>
    response.request().method() === "POST" &&
    new URL(response.url()).pathname === "/api/v1/jobs",
  );
  await page.getByRole("button", { name: "Đặt thuê GPU" }).click();
  const submitResponse = await submitResponsePromise;
  expect(submitResponse.status()).toBe(201);
  const job = await submitResponse.json() as { id: string; status: string; listing_id: string };
  expect(job.status).toBe("QUEUED");
  expect(job.listing_id).toBe(listing.id);
  await expect(page).toHaveURL(/#\/jobs$/);

  await expect(page.getByText(new RegExp(`Đã tạo yêu cầu thuê GPU \\(Job ${job.id}\\)`))).toBeVisible();
  const jobListItem = page.getByRole("button", { name: new RegExp(job.id) });
  await expect(jobListItem).toBeVisible();
  await expect(jobListItem.getByRole("status")).toHaveText("Đang chờ");
  await expect(page.locator(".job-detail").getByRole("status")).toHaveText("Đang chờ");

  const cancelResponsePromise = page.waitForResponse((response) =>
    response.request().method() === "POST" &&
    new URL(response.url()).pathname === `/api/v1/jobs/${job.id}/cancel`,
  );
  await page.getByRole("button", { name: "Hủy Job" }).click();
  await page.getByRole("button", { name: "Xác nhận hủy" }).click();
  const cancelResponse = await cancelResponsePromise;
  expect(cancelResponse.status()).toBe(200);
  expect((await cancelResponse.json() as { status: string }).status).toBe("CANCELLED");
  await expect(page.locator(".job-detail").getByRole("status")).toHaveText("Đã hủy");

  writeFileSync(resultPath, JSON.stringify({ listingId: listing.id, jobId: job.id }), "utf8");
});
