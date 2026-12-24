import { expect, test } from "./fixtures/test";

import { createEntrypoint, createPlugin, createPluginFile, createQueue } from "./helpers/createResourceHelper";
import { ensureLoggedInAsTestUser } from "./helpers/testUserHelper";

test("create entrypoint", async ({ page }) => {
  const timestamp = Date.now();
  const queueName = `e2e_queue_${timestamp}`;
  const entrypointName = `e2e_entrypoint_${timestamp}`;

  await ensureLoggedInAsTestUser(page);
  await createQueue(page, queueName);
  await createEntrypoint(page, entrypointName, queueName);
});

test("save an incomplete entrypoint as a draft", async ({ page }) => {
  const name = `e2e_draft_${Date.now()}`;
  await ensureLoggedInAsTestUser(page);
  await page.goto("/entrypoints/new");

  const saveDraft = page.getByRole("button", { name: "Save As Draft" });
  await expect(saveDraft).toBeDisabled();
  await page.getByRole("textbox", { name: "Name:" }).fill(name);

  const saved = page.waitForResponse(
    (response) =>
      new URL(response.url()).pathname === "/api/v1/entrypoints/drafts/" && response.request().method() === "POST",
  );
  await saveDraft.click();
  const response = await saved;
  expect(response.ok()).toBe(true);
  expect(response.request().postDataJSON()).toMatchObject({
    name,
    group: expect.any(Number),
    taskGraph: "",
    artifactGraph: "",
    artifactParameters: [],
    artifactPlugins: [],
  });

  const { id, resource } = await response.json();
  expect(resource).toBeNull();
  await expect(page).toHaveURL(/\/entrypoints\?tab=drafts$/);
  await expect(page.getByRole("table").getByText(String(id), { exact: true })).toBeVisible();
});

test("validate a standalone entrypoint draft as a new resource", async ({ page }) => {
  await ensureLoggedInAsTestUser(page);
  const apiUrl = process.env.DIOPTRA_E2E_API_URL ?? "http://localhost:5000";
  const name = `e2e_validate_draft_${Date.now()}`;
  const plugin = await createPlugin(page, `${name}_plugin`);
  await createPluginFile(page, plugin.id, "tasks.py");
  const group = plugin.group.id;

  const saved = await page.request.post(`${apiUrl}/api/v1/entrypoints/drafts/`, {
    data: { name, group, taskGraph: "step:\n  task: e2e_task\n", plugins: [plugin.id], artifactPlugins: [] },
  });
  expect(saved.ok(), await saved.text()).toBe(true);
  const { id } = await saved.json();

  await page.goto(`/entrypoints/${id}/draft`);
  await expect(page.getByRole("heading", { name })).toBeVisible();
  const validation = page.waitForResponse((response) => {
    const url = new URL(response.url());
    return response.request().method() === "POST" && url.pathname === "/api/v1/entrypoints/";
  });
  await page.getByRole("button", { name: "Validate", exact: true }).click();
  const response = await validation;
  expect(response.ok(), await response.text()).toBe(true);
  expect(new URL(response.url()).searchParams.get("validateOnly")).toBe("true");
  expect(response.request().postDataJSON()).toMatchObject({ name, group, plugins: [plugin.id], artifactPlugins: [] });
  expect(response.request().postDataJSON()).not.toHaveProperty("pluginSnapshotIds");
  expect(await response.json()).not.toHaveProperty("id");
  await expect(page.getByRole("alert").filter({ hasText: "Entrypoint is valid!" })).toBeVisible();
  await expect(page).toHaveURL(`/entrypoints/${id}/draft`);
});

test("edit entrypoint", async ({ page }) => {
  const timestamp = Date.now();
  const queueName = `e2e_queue_${timestamp}`;
  const entrypointName = `e2e_entrypoint_${timestamp}`;
  const updatedEntrypointName = `${entrypointName}_update`;

  await ensureLoggedInAsTestUser(page);
  await createQueue(page, queueName);
  const createdEntrypoint = await createEntrypoint(page, entrypointName, queueName);

  await page.goto(`/entrypoints/${createdEntrypoint.id}`);
  await page.getByRole("heading", { name: entrypointName }).waitFor();
  await page.getByRole("textbox", { name: "Name:" }).fill(updatedEntrypointName);
  await page.getByRole("button", { name: "Submit EntryPoint" }).click();

  await expect(
    page.getByRole("alert").filter({
      hasText: `Successfully updated '${updatedEntrypointName}'`,
    }),
  ).toBeVisible();
  await expect(page).toHaveURL(/\/entrypoints$/);
});

test("autosave entrypoint edits and flag the draft when a newer snapshot is published", async ({ page }) => {
  const name = `e2e_entrypoint_${Date.now()}`;
  await ensureLoggedInAsTestUser(page);
  const queue = await createQueue(page, `${name}_queue`);
  const entrypoint = await createEntrypoint(page, name, queue.name);
  const path = `/entrypoints/${entrypoint.id}`;
  const endpoint = `**/api/v1${path}/draft`;
  const description = page.getByRole("textbox", { name: "Description:" });
  const submit = page.getByRole("button", { name: "Submit EntryPoint" });
  const saved = page.getByText("Saved to Revision Draft");

  await page.clock.install();
  await page.goto(path);
  await expect(page.getByRole("heading", { name })).toBeVisible();
  await page.clock.pauseAt(new Date(Date.now() + 2000));
  await expect(submit).toBeDisabled();

  await description.fill("Draft description");
  await page.clock.fastForward(700);
  const taskGraph = "updated_step:\n  task: e2e_task";
  await page.locator(".cm-content").first().fill(taskGraph);
  await page.clock.fastForward(999);
  await expect(page.getByText("Autosaving to Revision Draft")).toBeHidden();
  const created = page.waitForResponse(endpoint);
  await page.clock.fastForward(1);
  const response = await created;
  expect(response.ok(), await response.text()).toBe(true);
  expect(response.request().method()).toBe("POST");
  const content = {
    name,
    description: "Draft description",
    taskGraph,
    artifactGraph: "",
    parameters: [],
    artifactParameters: [],
    queues: [queue.id],
  };
  expect(response.request().postDataJSON()).toEqual(content);
  await expect(page.getByText("Autosaving to Revision Draft")).toBeVisible();
  await page.clock.fastForward(1000);
  await expect(saved).toBeVisible();
  await expect(submit).toBeEnabled();

  await description.fill("Updated draft");
  await expect(saved).toBeHidden();
  const updated = page.waitForResponse(endpoint);
  await page.clock.fastForward(1000);
  const update = await updated;
  expect(update.ok(), await update.text()).toBe(true);
  expect(update.request().method()).toBe("PUT");
  expect(update.request().postDataJSON()).toEqual({
    resourceSnapshot: entrypoint.snapshot,
    resourceData: { ...content, description: "Updated draft" },
  });

  await page.clock.resume();
  await submit.click();
  await expect(page).toHaveURL("/entrypoints");
  await page.goto(path);
  await expect(page.getByText("Revision Draft not saved off latest snapshot")).toBeVisible();
  await page.getByText("View History", { exact: true }).click();
  await expect(page.getByText(`(based on snapshot ${entrypoint.snapshot})`)).toBeVisible();
});

test("save edits before converting an entrypoint revision draft", async ({ page }) => {
  const entrypointName = `e2e_entrypoint_${Date.now()}`;
  const queueName = `${entrypointName}_queue`;
  await ensureLoggedInAsTestUser(page);
  await createQueue(page, queueName);
  const { id } = await createEntrypoint(page, entrypointName, queueName);
  const draftPage = `/entrypoints/${id}/revisionDraft`;
  const draftEndpoint = `/api/v1/entrypoints/${id}/draft`;
  const name = page.getByRole("textbox", { name: "Name:" });
  const convert = page.getByRole("button", { name: "Convert to Resource" });
  const draftName = `${entrypointName}_draft`;

  await page.goto(`${draftPage}/new`);
  await expect(convert).toBeHidden();
  await name.fill(draftName);
  const queue = page.getByRole("combobox", { name: "Queues:" });
  await queue.fill(queueName);
  await page.getByRole("option", { name: queueName }).click();
  await page.locator(".cm-content").first().click();
  await page.keyboard.insertText("e2e_step:\n  task: e2e_task\n");

  const created = page.waitForResponse(
    (response) => new URL(response.url()).pathname === draftEndpoint && response.request().method() === "POST",
  );
  await page.getByRole("button", { name: "Submit EntryPoint" }).click();
  const createResponse = await created;
  expect(createResponse.ok()).toBe(true);
  const { id: draftId, resourceSnapshot } = await createResponse.json();
  await expect(page).toHaveURL(/\/entrypoints$/);

  await page.goto(draftPage);
  await expect(name).toHaveValue(draftName);
  const convertedName = `${draftName}_converted`;
  await name.fill(convertedName);
  const saved = page.waitForResponse(
    (response) => new URL(response.url()).pathname === draftEndpoint && response.request().method() === "PUT",
  );
  const committed = page.waitForResponse(
    (response) =>
      new URL(response.url()).pathname === `/api/v1/workflows/draftCommit/${draftId}` &&
      response.request().method() === "POST",
  );
  await convert.click();
  const saveResponse = await saved;
  expect(saveResponse.ok()).toBe(true);
  expect(saveResponse.request().postDataJSON()).toMatchObject({
    resourceSnapshot,
    resourceData: { name: convertedName },
  });
  expect((await committed).ok()).toBe(true);
  await expect(page).toHaveURL(/\/entrypoints$/);

  await page.goto(`/entrypoints/${id}`);
  await expect(name).toHaveValue(convertedName);
});

test("delete entrypoint", async ({ page }) => {
  const timestamp = Date.now();
  const queueName = `e2e_queue_${timestamp}`;
  const entrypointName = `e2e_entrypoint_${timestamp}`;

  await ensureLoggedInAsTestUser(page);
  await createQueue(page, queueName);
  const createdEntrypoint = await createEntrypoint(page, entrypointName, queueName);

  await page.goto(`/entrypoints/${createdEntrypoint.id}`);
  await page.getByRole("heading", { name: entrypointName }).waitFor();
  await page.getByRole("button", { name: "Delete Entrypoint" }).click();
  await page.getByRole("button", { name: "Confirm" }).click();

  await expect(
    page.getByRole("alert").filter({
      hasText: `Successfully deleted '${entrypointName}'`,
    }),
  ).toBeVisible();
  await expect(page).toHaveURL(/\/entrypoints$/);
});
