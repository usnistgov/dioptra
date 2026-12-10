import { expect, test } from "@playwright/test";
import { createPinia } from "pinia";
import { createApp } from "vue";
import { createMemoryHistory, createRouter } from "vue-router";
import { useFormUtils } from "../src/services/formUtils";

test("form mode follows the current route without table selection", async () => {
  const view = { render: () => null };
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: "/queues", component: view },
      { path: "/queues/:id", component: view },
      { path: "/queues/:id/:draftType/:newRevisionDraft?", component: view },
      { path: "/plugins/new", component: view },
    ],
  });
  const app = createApp(view).use(createPinia()).use(router);
  const { mode, openFormPage } = app.runWithContext(() => useFormUtils());

  const routes = [
    ["/queues/new", "createResource"],
    ["/queues/19", "editResource"],
    ["/queues/2/draft", "editDraft"],
    ["/queues/19/revisionDraft/new", "createRevisionDraft"],
    ["/queues/19/revisionDraft", "editRevisionDraft"],
    ["/plugins/new", null],
    ["/queues", null],
  ] as const;

  for (const [path, expectedMode] of routes) {
    await router.push(path);
    expect(mode.value, path).toBe(expectedMode);
  }

  openFormPage(false, "queues");
  expect(router.currentRoute.value.path).toBe("/queues");
});
