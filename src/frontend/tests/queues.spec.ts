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
