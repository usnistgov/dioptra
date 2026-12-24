import type { Page } from "@playwright/test";
import { expect, test } from "./fixtures/test";

import { createQueue } from "./helpers/createResourceHelper";
import { ensureLoggedInAsTestUser } from "./helpers/testUserHelper";

test("create queue", async ({ page }) => {
  const queueName = `e2e_queue_${Date.now()}`;

  await ensureLoggedInAsTestUser(page);
  await createQueue(page, queueName);
});

test("edit queue", async ({ page }) => {
  const queueName = `e2e_queue_${Date.now()}`;
  const updatedQueueName = `${queueName}_update`;

  await ensureLoggedInAsTestUser(page);
  const createdQueue = await createQueue(page, queueName);

  await page.getByRole("table").getByText(String(createdQueue.id), { exact: true }).click();
  await page.getByRole("heading", { name: queueName }).waitFor();
  await expect(page.getByText("View History", { exact: true })).toBeVisible();
  await page.getByRole("textbox", { name: "Name:" }).fill(updatedQueueName);
  const updated = page.waitForResponse(
    (response) =>
      new URL(response.url()).pathname === `/api/v1/queues/${createdQueue.id}` && response.request().method() === "PUT",
  );
  await page.getByRole("button", { name: "Submit" }).click();
  const response = await updated;
  expect(response.ok()).toBe(true);
  expect(response.request().postDataJSON()).toEqual({
    name: updatedQueueName,
    description: createdQueue.description,
  });

  await expect(
    page.getByRole("alert").filter({
      hasText: `Successfully updated '${updatedQueueName}'`,
    }),
  ).toBeVisible();
  await expect(page).toHaveURL(/\/queues$/);
});

test("autosave queue edits to one revision draft after a second without edits", async ({ page }) => {
  await ensureLoggedInAsTestUser(page);
  const queue = await createQueue(page, `e2e_queue_${Date.now()}`);
  const path = `/queues/${queue.id}`;
  const draftEndpoint = `/api/v1${path}/draft`;
  const name = page.getByRole("textbox", { name: "Name:" });
  const description = page.getByRole("textbox", { name: "Description:" });
  const status = page.getByRole("status").filter({ hasText: /Revision Draft|Autosave failed/ });
  const writes: string[] = [];
  page.on("request", (request) => {
    if (new URL(request.url()).pathname === draftEndpoint && request.method() !== "GET") writes.push(request.method());
  });

  await page.clock.install();
  await page.goto(path);
  await expect(name).toHaveValue(queue.name);
  await page.clock.pauseAt(new Date(Date.now() + 2000));
  expect(writes).toEqual([]);

  // Editing a second field restarts the same timer.
  const draftName = `${queue.name}_draft`;
  await name.fill(draftName);
  await page.clock.fastForward(700);
  await description.fill("First draft");
  await page.clock.fastForward(999);
  expect(writes).toEqual([]);
  await expect(status).toBeHidden();

  const created = page.waitForResponse(`**${draftEndpoint}`);
  await page.clock.fastForward(1);
  const createResponse = await created;
  expect(createResponse.ok()).toBe(true);
  // Even a fast response keeps the spinner visible for a full second.
  await page.clock.fastForward(999);
  await expect(status).toContainText("Autosaving to Revision Draft");
  await page.clock.fastForward(1);
  await expect(status).toContainText("Saved to Revision Draft");
  await page.clock.fastForward(1999);
  await expect(status).toBeVisible();
  await page.clock.runFor(300); // Let the fade finish.
  await expect(status).toBeHidden();
  expect(createResponse.request().postDataJSON()).toEqual({ name: draftName, description: "First draft" });
  expect(writes).toEqual(["POST"]);
  await expect(page.getByRole("button", { name: "Submit" })).toBeEnabled();

  await description.fill("Second draft");
  const updated = page.waitForResponse(`**${draftEndpoint}`);
  await page.clock.fastForward(1000);
  const updateResponse = await updated;
  expect(updateResponse.ok()).toBe(true);
  expect(updateResponse.request().postDataJSON()).toEqual({
    resourceSnapshot: queue.snapshot,
    resourceData: { name: draftName, description: "Second draft" },
  });
  expect(writes).toEqual(["POST", "PUT"]);
  await page.clock.fastForward(1000);
  await expect(status).toContainText("Saved to Revision Draft");
  await description.fill("Another edit");
  await expect(status).toBeHidden();

  // Reopening the published queue should reuse the draft on the next edit.
  const draftLookup = page.waitForResponse(`**${draftEndpoint}`);
  await page.reload();
  expect((await draftLookup).ok()).toBe(true);
  await expect(name).toHaveValue(queue.name);
  await expect(description).toHaveValue(queue.description);
  await expect(status).toBeHidden();
  await name.fill(draftName);
  const reused = page.waitForResponse(`**${draftEndpoint}`);
  await page.clock.fastForward(1000);
  expect((await reused).ok()).toBe(true);
  expect(writes).toEqual(["POST", "PUT", "PUT"]);

  // Hold a failed response so we can check the spinner before and after the request finishes.
  const release = Promise.withResolvers<void>();
  await page.route(
    `**${draftEndpoint}`,
    async (route) => {
      await release.promise;
      await route.fulfill({ status: 500 });
    },
    { times: 1 },
  );
  await description.fill("Failed save");
  await page.clock.fastForward(1000);
  // A slower request keeps the spinner until it finishes, with no extra wait.
  await page.clock.fastForward(1500);
  await expect(status).toContainText("Autosaving to Revision Draft");
  await expect(status.locator(".q-spinner")).toBeVisible();
  release.resolve();
  await expect(page.getByText("Could not autosave the revision draft.")).toBeVisible();
  await expect(status).toContainText("Autosave failed");
  await page.clock.fastForward(5000);
  await expect(status).toContainText("Autosave failed");
  await description.fill("Try again");
  await expect(status).toBeHidden();

  await page.goto(`${path}/revisionDraft`);
  await expect(name).toHaveValue(draftName);
  await name.fill(`${draftName}_manual`);
  await page.clock.fastForward(1500);
  expect(writes).toEqual(["POST", "PUT", "PUT", "PUT"]);
});

async function createQueueWithOutdatedDraft(page: Page) {
  await ensureLoggedInAsTestUser(page);
  const queue = await createQueue(page, `e2e_queue_${Date.now()}`);
  const path = `/queues/${queue.id}`;
  const endpoint = `**/api/v1${path}/draft`;
  const description = page.getByRole("textbox", { name: "Description:" });

  // Create a draft, then publish a newer snapshot of the queue.
  await page.goto(path);
  await expect(description).toHaveValue(queue.description);
  const created = page.waitForResponse(endpoint);
  await description.fill("Draft description");
  expect((await created).ok()).toBe(true);
  await description.fill("Published description");
  await page.getByRole("button", { name: "Submit" }).click();
  await expect(page).toHaveURL(/\/queues$/);
  return { queue, path, endpoint, description };
}

test("warn about an older revision draft until autosave updates its base snapshot", async ({ page }) => {
  const { path, endpoint, description } = await createQueueWithOutdatedDraft(page);
  const warning = page.getByText("Revision Draft not saved off latest snapshot");

  await page.clock.install();
  await page.goto(path);
  await expect(warning).toBeVisible();
  await expect(description).toHaveValue("Published description");
  await page.clock.pauseAt(new Date(Date.now() + 2000));

  // Save messages take priority. A failed save leaves the old draft in place.
  await page.route(endpoint, (route) => route.fulfill({ status: 500 }), { times: 1 });
  await description.fill("Unsaved description");
  await expect(warning).toBeVisible();
  await page.clock.fastForward(1000);
  await expect(page.getByText("Autosaving to Revision Draft")).toBeVisible();
  await expect(warning).toBeHidden();
  await page.clock.fastForward(1000);
  await expect(page.getByText("Autosave failed")).toBeVisible();
  await expect(warning).toBeHidden();

  await description.fill("Updated draft description");
  await expect(warning).toBeVisible();
  const updated = page.waitForResponse(endpoint);
  await page.clock.fastForward(1000);
  expect((await updated).ok()).toBe(true);
  await page.clock.fastForward(1000);
  await expect(page.getByText("Saved to Revision Draft")).toBeVisible();
  await expect(warning).toBeHidden();
  await page.clock.fastForward(2000);
  await page.clock.runFor(300);
  await expect(page.getByText("Saved to Revision Draft")).toBeHidden();
  await expect(warning).toBeHidden();

  // History should omit the draft now that it is based on the latest snapshot.
  await page.clock.resume();
  const lookup = page.waitForResponse(endpoint);
  await page.getByText("View History", { exact: true }).click();
  expect((await lookup).ok()).toBe(true);
  await expect(page.locator("[data-snapshot-id]")).toHaveCount(2);
  await expect(page.getByRole("row").filter({ hasText: "Revision Draft" })).toHaveCount(0);
});

test("history keeps an outdated draft above its base snapshot without selecting it", async ({ page }) => {
  const { queue, path, endpoint, description } = await createQueueWithOutdatedDraft(page);
  const history = page.getByText("View History", { exact: true });
  const warning = page.getByText("Revision Draft not saved off latest snapshot");
  const draft = page.getByRole("row").filter({ hasText: "Revision Draft" });
  const base = page.locator(`[data-snapshot-id="${queue.snapshot}"]`);
  const baseAfterDraft = page.locator(`tr:has-text("Revision Draft") + tr [data-snapshot-id="${queue.snapshot}"]`);

  await page.goto(path);
  await expect(warning).toBeVisible();
  await history.click();
  await expect(draft).toContainText(`(based on snapshot ${queue.snapshot})`);
  await expect(baseAfterDraft).toBeVisible();
  const latestUrl = page.url();
  await draft.click();
  await expect(page).toHaveURL(latestUrl);
  await expect(description).toHaveValue("Published description");

  // Arrow keys move directly between real snapshots, skipping the informational row.
  await page.getByRole("table").press("ArrowDown");
  await expect(page).toHaveURL(`${path}?snapshotId=${queue.snapshot}`);
  await expect(description).toHaveValue(queue.description);
  // Quasar cycles from descending through unsorted to ascending.
  const createdOn = page.getByRole("columnheader", { name: /Created On/i });
  await createdOn.click();
  await createdOn.click();
  await expect(page.locator("[data-snapshot-id]").first()).toHaveAttribute("data-snapshot-id", String(queue.snapshot));
  await expect(baseAfterDraft).toBeVisible();

  // Reopening history must clear the old draft row even if the new lookup fails.
  await history.click();
  await expect(warning).toBeVisible();
  await page.route(endpoint, (route) => route.fulfill({ status: 500 }), { times: 1 });
  const lookup = page.waitForResponse(endpoint);
  await history.click();
  expect((await lookup).status()).toBe(500);
  await expect(draft).toHaveCount(0);
  await base.click();
  await expect(description).toHaveValue(queue.description);
});

test("switching between queue histories keeps row keys unique", async ({ page }) => {
  await ensureLoggedInAsTestUser(page);
  const first = await createQueue(page, `first_queue_${Date.now()}`);
  const second = await createQueue(page, `second_queue_${Date.now()}`);
  const warnings: string[] = [];
  page.on("console", (message) => {
    if (message.text().includes("Duplicate keys found during update")) warnings.push(message.text());
  });

  // Reuse the same drawer, replacing a short history with a longer one.
  const history = page.getByText("View History", { exact: true });
  await page.goto(`/queues/${first.id}`);
  await history.click();
  await expect(page.locator(`[data-snapshot-id="${first.snapshot}"]`)).toBeVisible();
  await page
    .getByRole("navigation", { name: "Breadcrumb" })
    .getByRole("link", { name: /queues/i })
    .click();

  const snapshots = Array.from({ length: 6 }, (_, index) => ({
    ...second,
    snapshot: second.snapshot + index,
    latestSnapshot: index === 5,
  }));
  await page.route(`**/api/v1/queues/${second.id}/snapshots?*`, (route) =>
    route.fulfill({ json: { data: snapshots } }),
  );
  await page.getByRole("table").getByText(String(second.id), { exact: true }).click();
  await history.click();
  await expect(page.locator("[data-snapshot-id]")).toHaveCount(snapshots.length);
  expect(warnings).toEqual([]);
});

test("a slow autosave cannot show a saved message for a newer edit", async ({ page }) => {
  await ensureLoggedInAsTestUser(page);
  const queue = await createQueue(page, `e2e_queue_${Date.now()}`);
  const endpoint = `**/api/v1/queues/${queue.id}/draft`;
  const description = page.getByRole("textbox", { name: "Description:" });
  const saved = page.getByText("Saved to Revision Draft");

  await page.clock.install();
  await page.goto(`/queues/${queue.id}`);
  await expect(description).toHaveValue(queue.description);
  await page.clock.pauseAt(new Date(Date.now() + 2000));

  const release = Promise.withResolvers<void>();
  await page.route(endpoint, async (route) => {
    if (route.request().method() === "POST") await release.promise;
    await route.fulfill({ json: {} });
  });
  await description.fill("First edit");
  await page.clock.fastForward(1000);
  await expect(page.getByText("Autosaving to Revision Draft")).toBeVisible();
  await description.fill("Newer edit");
  const first = page.waitForResponse(endpoint);
  release.resolve();
  await first;
  await page.clock.fastForward(999);
  await expect(saved).toBeHidden();

  const next = page.waitForResponse(endpoint);
  await page.clock.fastForward(1);
  const request = (await next).request();
  expect(request.method()).toBe("PUT");
  expect(request.postDataJSON().resourceData.description).toBe("Newer edit");
  await page.clock.fastForward(1000);
  await expect(saved).toBeVisible();
});

test("edit and delete a queue draft in a new tab", async ({ page, context }) => {
  const queueName = `e2e_draft_${Date.now()}`;
  await ensureLoggedInAsTestUser(page);

  await page.goto("/queues/new");
  await page.getByRole("textbox", { name: "Name:" }).fill(queueName);
  const saved = page.waitForResponse(
    (response) =>
      new URL(response.url()).pathname === "/api/v1/queues/drafts/" && response.request().method() === "POST",
  );
  await page.getByRole("button", { name: "Save As Draft" }).click();
  const response = await saved;
  expect(response.ok()).toBe(true);
  const { id } = await response.json();
  await expect(page).toHaveURL(/\/queues\?tab=drafts$/);
  await expect(page.getByRole("button", { name: "Drafts", exact: true })).toHaveAttribute("aria-pressed", "true");

  const newTab = context.waitForEvent("page");
  await page.getByRole("table").getByText(String(id), { exact: true }).click({ button: "middle" });

  const draftPage = await newTab;
  await expect(draftPage).toHaveURL(new RegExp(`/queues/${id}/draft$`));
  await expect(draftPage.getByRole("heading", { name: queueName })).toBeVisible();
  await expect(draftPage.getByText("View History", { exact: true })).toBeHidden();
  await expect(page).toHaveURL(/\/queues\?tab=drafts$/);

  await page.getByRole("button", { name: "Queues", exact: true }).click();
  await expect(page).toHaveURL(/\/queues$/);
  await page.getByRole("button", { name: "Drafts", exact: true }).click();
  await expect(page).toHaveURL(/\/queues\?tab=drafts$/);
  await expect(page.getByRole("table").getByText(String(id), { exact: true })).toBeVisible();

  const updatedName = `${queueName}_updated`;
  await draftPage.getByRole("textbox", { name: "Name:" }).fill(updatedName);
  await draftPage.getByRole("button", { name: "Submit" }).click();
  await expect(draftPage).toHaveURL(/\/queues\?tab=drafts$/);
  await expect(draftPage.getByRole("button", { name: "Drafts", exact: true })).toHaveAttribute("aria-pressed", "true");

  await draftPage.getByRole("table").getByText(String(id), { exact: true }).click();
  await expect(draftPage.getByRole("heading", { name: updatedName })).toBeVisible();
  await draftPage.getByRole("button", { name: "Delete Queue" }).click();
  await draftPage.getByRole("button", { name: "Confirm" }).click();
  await expect(draftPage).toHaveURL(/\/queues\?tab=drafts$/);
  await expect(draftPage.getByRole("button", { name: "Drafts", exact: true })).toHaveAttribute("aria-pressed", "true");
});

test("convert an unchanged queue draft without saving it again", async ({ page }) => {
  const name = `e2e_draft_${Date.now()}`;
  await ensureLoggedInAsTestUser(page);
  await page.goto("/queues/new");
  await page.getByRole("textbox", { name: "Name:" }).fill(name);
  const saved = page.waitForResponse(
    (response) =>
      new URL(response.url()).pathname === "/api/v1/queues/drafts/" && response.request().method() === "POST",
  );
  await page.getByRole("button", { name: "Save As Draft" }).click();
  const response = await saved;
  expect(response.ok()).toBe(true);
  const { id: draftId } = await response.json();
  await expect(page).toHaveURL(/\/queues\?tab=drafts$/);

  await page.goto(`/queues/${draftId}/draft`);
  await expect(page.getByRole("heading", { name })).toBeVisible();
  const draftEndpoint = `/api/v1/queues/drafts/${draftId}`;
  const commitEndpoint = `/api/v1/workflows/draftCommit/${draftId}`;
  const mutations: string[] = [];
  page.on("request", (request) => {
    const path = new URL(request.url()).pathname;
    if (path === draftEndpoint || path === commitEndpoint) mutations.push(request.method());
  });
  const committed = page.waitForResponse(
    (response) => new URL(response.url()).pathname === commitEndpoint && response.request().method() === "POST",
  );
  await page.getByRole("button", { name: "Convert to Resource" }).click();
  const commitResponse = await committed;
  expect(commitResponse.ok()).toBe(true);
  await expect(page).toHaveURL(/\/queues$/);
  expect(mutations).toEqual(["POST"]);

  const {
    id: [queueId],
  } = await commitResponse.json();
  await page.goto(`/queues/${queueId}`);
  await expect(page.getByRole("heading", { name })).toBeVisible();
});

test("open the revision draft form from the queue button's context menu", async ({ page, context }) => {
  const queueName = `e2e_queue_${Date.now()}`;
  await ensureLoggedInAsTestUser(page);
  const { id } = await createQueue(page, queueName);
  const queueRow = page.getByRole("row").filter({ has: page.getByText(String(id), { exact: true }) });

  await queueRow.getByText(String(id), { exact: true }).click({ button: "right" });
  await expect(page.getByText("Open", { exact: true })).toBeVisible();
  await page.keyboard.press("Escape");

  await queueRow.getByRole("button", { name: "Create Revision Draft" }).click({ button: "right" });
  await expect(page.getByText("Create Revision Draft", { exact: true })).toBeVisible();
  await expect(page.getByText("Open", { exact: true })).toBeHidden();

  const newTab = context.waitForEvent("page");
  await page.getByText("Open in New Tab", { exact: true }).click();
  await expect(await newTab).toHaveURL(new RegExp(`/queues/${id}/revisionDraft/new$`));
  await expect(page).toHaveURL(/\/queues$/);
});

test("edit and convert a queue revision draft using its loaded snapshot", async ({ page }) => {
  const queueName = `e2e_queue_${Date.now()}`;
  const draftName = `${queueName}_draft`;
  await ensureLoggedInAsTestUser(page);
  const { id } = await createQueue(page, queueName);
  const draftPage = `/queues/${id}/revisionDraft`;
  const draftEndpoint = `/api/v1/queues/${id}/draft`;
  const name = page.getByRole("textbox", { name: "Name:" });
  const submit = page.getByRole("button", { name: "Submit" });
  const convert = page.getByRole("button", { name: "Convert to Resource" });

  await page.goto(`${draftPage}/new`);
  await expect(page.getByRole("heading", { name: "Create Revision Draft", exact: true })).toBeVisible();
  await expect(page.getByText("View History", { exact: true })).toBeHidden();
  await expect(convert).toBeHidden();
  await name.fill(draftName);
  const created = page.waitForResponse(
    (response) => new URL(response.url()).pathname === draftEndpoint && response.request().method() === "POST",
  );
  await submit.click();
  const createResponse = await created;
  expect(createResponse.ok()).toBe(true);
  const { id: draftId, resourceSnapshot } = await createResponse.json();
  expect(resourceSnapshot).toEqual(expect.any(Number));
  await expect(page).toHaveURL(/\/queues$/);

  await page.goto(`${draftPage}?snapshotId=${resourceSnapshot}`);
  await expect(name).toHaveValue(draftName);
  await expect(page.getByText("View History", { exact: true })).toBeHidden();
  const title = page.getByRole("heading", { name: draftName, exact: true });
  await expect(title).toBeVisible();
  await name.fill(`${draftName}_updated`);
  await expect(title).toBeVisible();
  await page.getByRole("textbox", { name: "Description:" }).fill("Updated draft");
  const updated = page.waitForResponse(
    (response) => new URL(response.url()).pathname === draftEndpoint && response.request().method() === "PUT",
  );
  await submit.click();
  const updateResponse = await updated;
  expect(updateResponse.ok()).toBe(true);
  expect(updateResponse.request().postDataJSON()).toEqual({
    resourceSnapshot,
    resourceData: { name: `${draftName}_updated`, description: "Updated draft" },
  });
  await expect(page).toHaveURL(/\/queues$/);

  await page.goto(draftPage);
  await expect(name).toHaveValue(`${draftName}_updated`);
  const convertedName = `${draftName}_converted`;
  await name.fill(convertedName);
  const savedBeforeCommit = page.waitForResponse(
    (response) => new URL(response.url()).pathname === draftEndpoint && response.request().method() === "PUT",
  );
  const committed = page.waitForResponse(
    (response) =>
      new URL(response.url()).pathname === `/api/v1/workflows/draftCommit/${draftId}` &&
      response.request().method() === "POST",
  );
  await convert.click();
  expect((await savedBeforeCommit).ok()).toBe(true);
  expect((await committed).ok()).toBe(true);
  await expect(page).toHaveURL(/\/queues$/);

  await page.goto(`/queues/${id}`);
  await expect(name).toHaveValue(convertedName);
});

test("delete queue", async ({ page }) => {
  const queueName = `e2e_queue_${Date.now()}`;

  await ensureLoggedInAsTestUser(page);
  const createdQueue = await createQueue(page, queueName);

  await page.goto(`/queues/${createdQueue.id}`);
  await page.getByRole("heading", { name: queueName }).waitFor();
  await page.getByRole("button", { name: "Delete Queue" }).click();
  await page.getByRole("button", { name: "Confirm" }).click();

  await expect(
    page.getByRole("alert").filter({
      hasText: `Successfully deleted '${queueName}'`,
    }),
  ).toBeVisible();
  await expect(page).toHaveURL(/\/queues$/);
});
