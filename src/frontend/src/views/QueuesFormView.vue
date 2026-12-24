<template>
  <div class="row items-center justify-between">
    <div class="row items-center">
      <PageTitle
        :title="getTitle('queues', copyAtEditStart?.name)"
        resourceType="queue"
        :deleted="queue.deleted"
      />
      <q-chip
        v-if="mode === 'editResource'"
        class="q-ml-md"
        :color="`${darkMode ? 'grey-9' : ''}`"
        label="View History"
        icon="history"
        clickable
        @click="store.showRightDrawer = !store.showRightDrawer"
      >
        <q-toggle
          v-model="store.showRightDrawer"
          left-label
          color="orange"
        />
      </q-chip>
      <RevisionDraftStatus
        v-if="mode === 'editResource'"
        :status="autosaveStatus"
      />
    </div>
    <div>
      <q-btn
        v-if="mode === 'editResource' || mode === 'editDraft' || mode === 'editRevisionDraft'"
        :color="history ? 'red-3' : 'negative'"
        icon="sym_o_delete"
        label="Delete Queue"
        :disable="history || isConverting"
        @click="showDeleteDialog = true"
      />
    </div>
  </div>
  <q-banner
    v-if="queue.deleted"
    dense
    class="text-white bg-red q-mt-md"
  >
    <template #avatar>
      <q-icon name="error" />
    </template>
    <span class="text-bold">This Queue has been deleted. Info is read only.</span>
  </q-banner>
  <div :style="{ width: isMobile ? '100%' : isMedium ? '60%' : '50%' }">
    <fieldset class="q-mt-lg">
      <legend>Basic Info</legend>
      <q-form
        ref="form"
        class="q-ma-lg"
      >
        <q-input
          v-model.trim="queue.name"
          outlined
          dense
          :rules="[requiredRule]"
          aria-required="true"
          class="q-mb-sm"
          :disable="queue.deleted || history"
        >
          <template #before>
            <label :class="`field-label`">Name:</label>
          </template>
        </q-input>
        <q-select
          id="queueGroup"
          v-model="queue.group"
          outlined
          :options="store.groups"
          option-label="name"
          option-value="id"
          emit-value
          map-options
          dense
          :rules="[requiredRule]"
          class="q-mb-sm"
          :disable="queue.deleted || history"
        >
          <template #before>
            <label
              for="queueGroup"
              class="field-label"
              >Group:</label
            >
          </template>
        </q-select>
        <q-input
          id="queueDescription"
          v-model="queue.description"
          outlined
          type="textarea"
          dense
          :disable="queue.deleted || history"
        >
          <template #before>
            <label
              for="queueDescription"
              class="field-label"
              >Description:</label
            >
          </template>
        </q-input>
      </q-form>
    </fieldset>

    <div class="q-mt-lg">
      <q-btn
        v-if="route.params.id === 'new'"
        label="Save As Draft"
        color="secondary"
        :disable="!valuesChangedFromEditStart || history"
        @click="submitDraft()"
      />
      <q-btn
        v-if="mode === 'editDraft' || mode === 'editRevisionDraft'"
        label="Convert to Resource"
        color="secondary"
        :disable="!queue.id || history"
        :loading="isConverting"
        @click="convertDraft()"
      />
      <div class="float-right">
        <q-btn
          outline
          color="primary"
          label="Cancel"
          class="q-mr-lg cancel-btn"
          :disable="history || isConverting"
          @click="
            confirmLeave = true;
            store.initialPage ? router.push('/queues') : router.back();
          "
        />
        <q-btn
          color="primary"
          label="Submit"
          :disable="!valuesChangedFromEditStart || history || isConverting"
          @click="submit()"
        >
          <q-tooltip v-if="!valuesChangedFromEditStart"> No changes detected — nothing to save </q-tooltip>
        </q-btn>
      </div>
    </div>
  </div>

  <ReturnToFormDialog
    v-model="showReturnDialog"
    @cancel="clearForm"
  />
  <DeleteDialog
    v-model="showDeleteDialog"
    type="Queue"
    :name="copyAtEditStart?.name"
    @submit="deleteItem('queues', copyAtEditStart?.name)"
  />
</template>

<script setup>
import PageTitle from "@/components/PageTitle.vue";
import RevisionDraftStatus from "@/components/RevisionDraftStatus.vue";
import { ref, computed, onMounted, inject, watch } from "vue";
import { useLoginStore } from "@/stores/LoginStore.ts";
import { useRoute, useRouter, onBeforeRouteLeave } from "vue-router";
import { useFormUtils } from "@/services/formUtils";
import ReturnToFormDialog from "@/dialogs/ReturnToFormDialog.vue";
import DeleteDialog from "@/dialogs/DeleteDialog.vue";

const store = useLoginStore();
const route = useRoute();
const router = useRouter();
const { mode, getData, autosaveRevisionDraft, submitForm, createDraft, convertToResource, deleteItem, getTitle } =
  useFormUtils();
const isMobile = inject("isMobile");
const isMedium = inject("isMedium");
const darkMode = inject("darkMode");

const queue = ref({
  name: "",
  group: store.loggedInGroup.id,
  description: "",
});

// Save edits to the revision draft in the background. Submit still updates the queue itself.
const autosaveStatus = autosaveRevisionDraft("queues", queue);

const copyAtEditStart = ref();

const valuesChangedFromEditStart = computed(() => {
  for (const key in copyAtEditStart.value) {
    if (JSON.stringify(copyAtEditStart.value[key]) !== JSON.stringify(queue.value[key])) {
      return true;
    }
  }
  return false;
});

onMounted(async () => {
  if (mode.value === "editResource" && route.query.snapshotId && !store.showRightDrawer) {
    store.showRightDrawer = true;
  } else if (store.savedForms?.queues && route.params.id === "new") {
    copyAtEditStart.value = JSON.parse(JSON.stringify(queue.value));
    showReturnDialog.value = true;
    queue.value = store.savedForms.queues;
  } else {
    await getQueue();
    copyAtEditStart.value = JSON.parse(JSON.stringify(queue.value));
  }
});

async function getQueue() {
  const data = await getData("queues");
  if (data) queue.value = data;
}

function requiredRule(val) {
  return !!val || "This field is required";
}

const form = ref(null);
const isConverting = ref(false);

function submit() {
  form.value.validate().then((success) => {
    if (!success) return;
    confirmLeave.value = true;
    submitForm("queues", queue.value);
  });
}

function submitDraft() {
  form.value.validate().then((success) => {
    if (!success) return;
    confirmLeave.value = true;
    createDraft("queues", queue.value);
  });
}

async function convertDraft() {
  if (isConverting.value) return;
  isConverting.value = true;

  try {
    const hasChanges = valuesChangedFromEditStart.value;
    if (hasChanges && !(await form.value.validate())) return;
    await convertToResource("queues", queue.value, hasChanges);
  } finally {
    isConverting.value = false;
  }
}

const showReturnDialog = ref(false);
const confirmLeave = ref(false);
const toPath = ref();

onBeforeRouteLeave((to) => {
  toPath.value = to.path;
  if (confirmLeave.value) {
    return true;
  } else if (valuesChangedFromEditStart.value && route.params.id === "new") {
    store.savedForms.queues = queue.value;
    return true;
  } else {
    store.savedForms.queues = null;
    return true;
  }
});

function clearForm() {
  queue.value = {
    name: "",
    group: store.loggedInGroup.id,
    description: "",
  };
  form.value.reset();
  store.savedForms.queues = null;
}

const history = computed(() => {
  return store.showRightDrawer;
});

watch(
  () => store.selectedSnapshot,
  (q) => {
    if (q) {
      queue.value = q;
      copyAtEditStart.value = queue.value;
    } else {
      getQueue();
    }
  },
);

const showDeleteDialog = ref(false);
</script>
