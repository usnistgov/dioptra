import { computed, ref, type Ref, watch } from "vue";
import { useRouter, useRoute } from "vue-router";
import * as api from "@/services/dataApi";
import * as notify from "../notify";
import { isAxiosError } from "axios";
import { useLoginStore } from "@/stores/LoginStore.ts";
import { createParams, singularResourceTypes, updateParams } from "./requiredFields.js";

type FormRow = {
  id: number;
  payload?: unknown;
};

type FormMode = "createResource" | "editResource" | "editDraft" | "createRevisionDraft" | "editRevisionDraft";

export type AutosaveStatus = "idle" | "waiting" | "saving" | "saved" | "failed" | "outdated";

const MIN_AUTOSAVE_SPINNER_MS = 1000;

type EditableResource = {
  id?: number;
  snapshot?: number;
  hasDraft?: boolean;
  deleted?: boolean;
};

export function useFormUtils(selected?: Ref<FormRow[]>) {
  const router = useRouter();
  const route = useRoute();
  const store = useLoginStore();

  const mode = computed<FormMode | null>(() => {
    const { id, draftType, newRevisionDraft } = route.params;

    // create resource OR create draft
    if (id === "new") return "createResource";

    // edit draft
    if (draftType === "draft") return "editDraft";

    // create revisionDraft
    if (draftType === "revisionDraft" && newRevisionDraft) return "createRevisionDraft";

    // edit revisionDraft
    if (draftType === "revisionDraft" && !newRevisionDraft) return "editRevisionDraft";

    // edit resource
    if (id && id !== "new") return "editResource";

    return null;
  });

  function openFormPage(openTab: boolean | undefined, type: string): void {
    const row = selected?.value[0];
    if (!row) return;

    const path = `/${type}/${row.id}${row.payload ? "/draft" : ""}`;
    if (openTab) {
      window.open(router.resolve(path).href, "_blank", "noopener,noreferrer");
    } else {
      void router.push(path);
    }
  }

  async function getData(type: api.ResourceType) {
    if (mode.value === "createResource" || mode.value === "createRevisionDraft") return;

    // get resource OR draft
    if (mode.value === "editResource" || mode.value === "editDraft") {
      try {
        const res = await api.getItem(type, Number(route.params.id), mode.value === "editDraft");
        console.log("getDraft = ", res.data);
        return res.data;
      } catch (err) {
        const message = isAxiosError<{ message?: string }>(err) ? err.response?.data?.message : undefined;
        notify.error(message ?? "Could not load the resource.");
      }
    }

    // get revisionDraft
    if (mode.value === "editRevisionDraft") {
      try {
        const res = await api.getRevisionDraft(type, Number(route.params.id));
        console.log("getRevision = ", res.data);
        return res.data;
      } catch (err) {
        const message = isAxiosError<{ message?: string }>(err) ? err.response?.data?.message : undefined;
        notify.error(message ?? "Could not load the resource.");
      }
    }
  }

  function filterPayload(type: keyof api.CreateParams, data: object): Record<string, unknown> {
    let fields = mode.value === "createResource" ? createParams[type] : updateParams[type];
    if (mode.value === "editDraft" && type === "entrypoints") {
      fields = createParams.entrypoints.filter((field) => field !== "group");
    }
    return Object.fromEntries(
      Object.entries(data).filter(
        ([key]) => fields.includes(key) || (mode.value === "editRevisionDraft" && key === "resourceSnapshot"),
      ),
    );
  }

  function autosaveRevisionDraft<T extends keyof api.UpdateParams>(
    type: T,
    resource: Ref<EditableResource>,
    preparePayload?: () => api.RevisionDraftParams<T>,
  ): Ref<AutosaveStatus> {
    const status = ref<AutosaveStatus>("idle");
    if (mode.value !== "editResource") return status;

    // Complex forms can map their selections to IDs. Only watch fields the draft can save.
    const draftFields = preparePayload ? computed(() => preparePayload()) : resource;
    let loadedResource: EditableResource | undefined;

    // Keep draft state separate so autosaving doesn't change the form or its Submit button.
    const draftSnapshot = ref<number>();
    let saving: Promise<AutosaveStatus> | undefined;

    async function checkDraftSnapshot(current: EditableResource): Promise<void> {
      draftSnapshot.value = undefined;
      if (!current.id || !current.hasDraft || store.showRightDrawer) return;

      try {
        // Read only the draft's base snapshot. Keep the published values in the form.
        const { data } = await api.getRevisionDraft(type, current.id);
        // A save or a different resource may have loaded while the lookup was running.
        if (resource.value === current && draftSnapshot.value === undefined) {
          draftSnapshot.value = data.resourceSnapshot;
        }
      } catch {
        if (resource.value === current && draftSnapshot.value === undefined) {
          notify.error("Could not check the revision draft's base snapshot.");
        }
      }
    }

    async function save(): Promise<AutosaveStatus> {
      const current = resource.value;
      const { id, snapshot, hasDraft, deleted } = current;
      if (!id || !snapshot || deleted || store.showRightDrawer) return "idle";

      const resourceData = filterPayload(type, draftFields.value) as api.RevisionDraftParams<T>;
      status.value = "saving";
      // Run the timer alongside the request so slow saves don't get an extra delay.
      const minimumDisplay = new Promise<void>((resolve) => setTimeout(resolve, MIN_AUTOSAVE_SPINNER_MS));
      try {
        const { data } =
          hasDraft || draftSnapshot.value !== undefined
            ? await api.updateRevisionDraft(type, id, { resourceSnapshot: snapshot, resourceData })
            : await api.createRevisionDraft(type, id, resourceData);
        if (resource.value === current) draftSnapshot.value = data.resourceSnapshot ?? snapshot;
        await minimumDisplay;
        return "saved";
      } catch (err) {
        await minimumDisplay;
        const message = isAxiosError<{ message?: string }>(err) ? err.response?.data?.message : undefined;
        if (status.value === "saving") notify.error(message ?? "Could not autosave the revision draft.");
        return "failed";
      }
    }

    watch(
      draftFields,
      (_fields, _previous, onCleanup) => {
        // Loading a resource or history snapshot replaces the object. Edits change its fields.
        const current = resource.value;
        if (current !== loadedResource) {
          loadedResource = current;
          status.value = "idle";
          void checkDraftSnapshot(current);
          return;
        }

        status.value = "waiting";
        let cancelled = false;
        let timer = setTimeout(async () => {
          // Wait for any earlier save so a slow create can't cause a second create.
          await saving;
          if (cancelled) return;
          saving = save();
          const result = await saving;

          // An older request can't confirm that a newer edit was saved.
          if (cancelled) return;
          status.value = result;
          if (result === "saved") {
            timer = setTimeout(() => {
              status.value = "idle";
            }, 2000);
          }
        }, 1000);

        // A new edit or leaving the form cancels the debounce or confirmation timer.
        onCleanup(() => {
          cancelled = true;
          clearTimeout(timer);
        });
      },
      { deep: true, immediate: true },
    );

    // The warning fills the space between save messages, including during the debounce.
    return computed(() => {
      if (status.value !== "idle" && status.value !== "waiting") return status.value;
      if (draftSnapshot.value != null && draftSnapshot.value !== resource.value.snapshot) return "outdated";
      return status.value;
    });
  }

  async function submitForm<T extends keyof api.CreateParams>(
    type: T,
    data: (api.CreateParams[T] | api.UpdateParams[T]) & { resourceSnapshot?: number | null },
    onSaved?: () => void,
    onError?: (error: unknown) => Promise<void>,
  ): Promise<void> {
    const payload = filterPayload(type, data);

    try {
      let res;

      switch (mode.value) {
        case "createResource":
          res = await api.addItem(type, payload as api.CreateParams[T]);
          break;
        case "editResource":
          res = await api.updateItem(type, Number(route.params.id), payload as api.UpdateParams[T]);
          break;
        case "editDraft":
          res = await api.updateDraft(type, Number(route.params.id), payload as api.UpdateParams[T]);
          break;
        case "createRevisionDraft":
          res = await api.createRevisionDraft(type, Number(route.params.id), payload as api.RevisionDraftParams<T>);
          break;
        case "editRevisionDraft": {
          const { resourceSnapshot, ...resourceData } = payload;
          if (typeof resourceSnapshot !== "number") {
            notify.error("Could not load the revision draft's base snapshot.");
            return;
          }
          res = await api.updateRevisionDraft(type, Number(route.params.id), {
            resourceSnapshot,
            resourceData: resourceData as api.RevisionDraftParams<T>,
          });
          break;
        }
        default:
          return;
      }

      const action = mode.value === "createResource" || mode.value === "createRevisionDraft" ? "created" : "updated";
      const name = res.data.payload?.name ?? res.data.name;

      notify.success(`Successfully ${action} '${name}'`);
      store.savedForms[type] = null;
      onSaved?.();
      router.push({
        path: `/${type}`,
        query: mode.value === "editDraft" ? { tab: "drafts" } : {},
      });
    } catch (err) {
      if (onError) return onError(err);
      const message = isAxiosError<{ message?: string }>(err) ? err.response?.data?.message : undefined;
      notify.error(message ?? "Could not submit form.");
    }
  }

  async function createDraft<T extends keyof api.CreateParams>(type: T, data: api.CreateParams[T]): Promise<void> {
    const payload = filterPayload(type, data);

    try {
      const res = await api.addDraft(type, payload as api.CreateParams[T], Number(route.params.id));
      notify.success(`Successfully created '${res.data.payload.name}'`);
      store.savedForms[type] = null;
      await router.push({ path: `/${type}`, query: { tab: "drafts" } });
    } catch (err) {
      const message = isAxiosError<{ message?: string }>(err) ? err.response?.data?.message : undefined;
      notify.error(message ?? "Could not submit form.");
    }
  }

  async function convertToResource<T extends keyof api.CreateParams>(
    type: T,
    data: api.UpdateParams[T] & {
      id: number;
      name?: string;
      resourceSnapshot?: number | null;
    },
    hasChanges: boolean,
    onConverted?: () => void,
  ): Promise<void> {
    const isRevisionDraft = mode.value === "editRevisionDraft";
    if (mode.value !== "editDraft" && !isRevisionDraft) return;

    const { id: draftId, name } = data;
    if (!Number.isSafeInteger(draftId) || draftId <= 0) {
      notify.error("Could not find the draft to convert.");
      return;
    }

    try {
      if (hasChanges) {
        const { resourceSnapshot, ...resourceData } = filterPayload(type, data);

        if (isRevisionDraft) {
          if (typeof resourceSnapshot !== "number") {
            notify.error("Could not load the revision draft's base snapshot.");
            return;
          }

          await api.updateRevisionDraft(type, Number(route.params.id), {
            resourceSnapshot,
            resourceData: resourceData as api.RevisionDraftParams<T>,
          });
        } else {
          await api.updateDraft(type, draftId, resourceData as api.UpdateParams[T]);
        }
      }

      await api.convertToResource(draftId);
      notify.success(name ? `Successfully converted '${name}'` : "Successfully converted draft.");
      store.savedForms[type] = null;
      onConverted?.();
      await router.push(`/${type}`);
    } catch (err) {
      const message = isAxiosError<{ message?: string }>(err) ? err.response?.data?.message : undefined;
      notify.error(message ?? "Could not convert draft.");
    }
  }

  async function deleteItem(type: api.ResourceType, name?: string): Promise<void> {
    const id = Number(route.params.id);

    try {
      switch (mode.value) {
        case "editResource":
          await api.deleteItem(type, id);
          break;
        case "editDraft":
          await api.deleteDraft(type, id);
          break;
        case "editRevisionDraft":
          await api.deleteRevisionDraft(type, id);
          break;
        default:
          return;
      }

      notify.success(name ? `Successfully deleted '${name}'` : "Successfully deleted item.");
      store.savedForms[type] = null;
      router.push({
        path: `/${type}`,
        query: mode.value === "editDraft" ? { tab: "drafts" } : {},
      });
    } catch (err) {
      const message = isAxiosError<{ message?: string }>(err) ? err.response?.data?.message : undefined;
      notify.error(message ?? "Could not delete item.");
    }
  }

  function getTitle(type: keyof typeof singularResourceTypes, name = ""): string {
    switch (mode.value) {
      case "createResource":
        return `Create ${singularResourceTypes[type]}`;
      case "createRevisionDraft":
        return "Create Revision Draft";
      case "editResource":
      case "editDraft":
      case "editRevisionDraft":
        return name;
      default:
        return "";
    }
  }

  return {
    mode,
    openFormPage,
    getData,
    autosaveRevisionDraft,
    submitForm,
    createDraft,
    convertToResource,
    deleteItem,
    getTitle,
  };
}
