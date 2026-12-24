<template>
  <div class="row items-center justify-between">
    <div class="row items-center">
      <PageTitle
        :title="getTitle('entrypoints', copyAtEditStart?.name)"
        resourceType="entrypoint"
        :deleted="entryPoint.deleted"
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
        v-if="route.params.id !== 'new' && !entryPoint.deleted"
        :color="history ? 'red-3' : 'negative'"
        icon="sym_o_delete"
        label="Delete Entrypoint"
        :disable="history || entryPoint.deleted || isConverting"
        @click="
          showDeleteDialogEntrypoint = true;
          objectForDeletion = entryPoint;
        "
      />
    </div>
  </div>
  <q-banner
    v-if="entryPoint.deleted"
    dense
    class="text-white bg-red q-mt-md"
  >
    <template #avatar>
      <q-icon name="error" />
    </template>
    <span class="text-bold">This Entrypoint has been deleted. Info is read only.</span>
  </q-banner>
  <fieldset
    class="q-px-lg q-mt-lg"
    :class="history || entryPoint.deleted ? `disabled` : ``"
  >
    <legend>Basic Info</legend>
    <q-form
      ref="basicInfoForm"
      greedy
      :style="{ 'pointer-events': history || entryPoint.deleted ? 'none' : '' }"
    >
      <div class="row">
        <div :class="`${isMobile ? 'col-12' : 'col-6'} q-mr-xl`">
          <q-input
            v-model.trim="entryPoint.name"
            outlined
            dense
            :rules="[requiredRule]"
            class="q-mb-sm q-mt-md"
            aria-required="true"
            :disable="history || entryPoint.deleted"
          >
            <template #before>
              <label :class="`field-label`">Name:</label>
            </template>
          </q-input>
          <q-select
            v-model="entryPoint.group"
            outlined
            :options="store.groups"
            option-label="name"
            option-value="id"
            emit-value
            map-options
            dense
            :rules="[requiredRule]"
            aria-required="true"
            :disable="history || entryPoint.deleted"
            class="q-mb-sm"
          >
            <template #before>
              <div class="field-label">Group:</div>
            </template>
          </q-select>
          <ResourcePicker
            v-if="!history"
            v-model="entryPoint.queues"
            :options="queues"
            resourceType="queue"
            label="Queues:"
            class="q-mb-md"
            :disable="history || entryPoint.deleted"
            @filter="getQueues"
          />
          <div
            v-else
            class="row items-center q-mb-md"
          >
            <label class="field-label">Queues:</label>
            <div
              class="col"
              style="border: 1px solid lightgray; border-radius: 4px; padding: 5px 8px; margin-left: 6px"
            >
              <q-icon
                name="sym_o_info"
                size="2em"
                color="grey"
                class="q-mr-sm"
              />
              Queues are not yet available in Entrypoint snapshots
            </div>
          </div>
        </div>
        <div class="col">
          <q-input
            v-model.trim="entryPoint.description"
            outlined
            dense
            type="textarea"
            :disable="history || entryPoint.deleted"
            class="q-mt-md"
            input-style="height: 173px"
          >
            <template #before>
              <label :class="`field-label`">Description:</label>
            </template>
          </q-input>
        </div>
      </div>
    </q-form>
  </fieldset>

  <fieldset
    class="q-px-lg q-mt-lg q-py-lg"
    :class="history || entryPoint.deleted ? `disabled` : ``"
  >
    <legend>Parameters</legend>
    <div
      class="row"
      :style="{ 'pointer-events': history || entryPoint.deleted ? 'none' : '' }"
    >
      <div :class="`${isMobile ? 'col-12' : 'col-6'} q-mr-xl column`">
        <TableComponent
          title="Entrypoint Parameters"
          :rows="entryPoint.parameters"
          :columns="columns"
          :hideToggleDraft="true"
          :hideSearch="true"
          :disableSelect="true"
          :hideOpenBtn="true"
          :hideDeleteBtn="true"
          :hideBottom="true"
          :showAll="true"
          style="margin-top: 0"
          @create="
            selectedParam = null;
            showEntrypointParamDialog = true;
          "
        >
          <template #body-cell-defaultValue="cellProps">
            <q-chip
              v-if="cellProps.row.defaultValue === null"
              label="No Default"
              color="negative"
              text-color="white"
            />
            <div v-else>
              {{ cellProps.row.defaultValue }}
            </div>
          </template>
          <template #body-cell-actions="cellProps">
            <q-btn
              icon="edit"
              round
              size="sm"
              color="primary"
              flat
              @click="
                selectedParam = cellProps.row;
                selectedParamIndex = cellProps.rowIndex;
                showEntrypointParamDialog = true;
                selectedParamType = 'parameters';
              "
            />
            <q-btn
              icon="sym_o_delete"
              round
              size="sm"
              color="negative"
              flat
              @click="
                selectedParam = cellProps.row;
                showDeleteDialogParam = true;
                selectedParamType = 'parameters';
              "
            />
          </template>
        </TableComponent>
      </div>
      <div class="col">
        <TableComponent
          :rows="entryPoint.artifactParameters"
          :columns="artifactColumns"
          title="Artifact Parameters"
          :hideToggleDraft="true"
          :hideSearch="true"
          :disableSelect="true"
          :hideOpenBtn="true"
          :hideDeleteBtn="true"
          :hideBottom="true"
          :showAll="true"
          rightCaption="*Click parameter to edit, or X to delete"
          style="margin-top: 0"
          @create="showArtifactParamDialog = true"
        >
          <template #body-cell-name="cellProps">
            <div style="font-size: 18px">
              {{ cellProps.row.name }}
              <q-btn
                icon="edit"
                round
                size="sm"
                color="primary"
                flat
              />
            </div>
            <q-popup-edit
              v-slot="scope"
              v-model="cellProps.row.name"
            >
              <q-input
                v-model="scope.value"
                dense
                autofocus
                counter
                @keyup.enter="scope.set"
              />
            </q-popup-edit>
          </template>
          <template #body-cell-outputParams="cellProps">
            <div
              v-for="(param, i) in cellProps.row.outputParams"
              :key="i"
            >
              <q-chip
                color="purple"
                text-color="white"
                dense
                clickable
                removable
                :label="`${param.name}: ${param.parameterType.name}`"
                @click="
                  handleSelectedParam('edit', cellProps, i, 'outputParams', 'artifacts');
                  showEditArtifactParamDialog = true;
                  console.log('param = ', param);
                "
                @remove="entryPoint.artifactParameters[cellProps.rowIndex].outputParams.splice(i, 1)"
              />
              <div
                v-if="!param.parameterType"
                class="text-white q-mr-sm q-my-xs bg-red q-pa-xs rounded-borders"
              >
                Resolve missing type above
              </div>
            </div>
            <q-btn
              round
              size="xs"
              icon="add"
              color="grey-5"
              text-color="black"
              class="q-mr-xs q-my-xs"
              @click="
                handleSelectedParam('create', cellProps, i, 'outputParams', 'artifacts');
                showEditArtifactParamDialog = true;
              "
            />
          </template>
          <template #body-cell-delete="cellProps">
            <q-btn
              icon="sym_o_delete"
              round
              size="md"
              color="negative"
              flat
              @click="
                selectedArtifactParamProps = cellProps;
                showDeleteDialogArtifactParam = true;
              "
            />
          </template>
        </TableComponent>
      </div>
    </div>
  </fieldset>

  <fieldset
    class="q-px-lg q-mt-lg q-pt-lg"
    :class="history || entryPoint.deleted ? `disabled` : ``"
  >
    <legend>Task Graph Info</legend>
    <div
      class="row"
      :style="{ 'pointer-events': history || entryPoint.deleted ? 'none' : '' }"
    >
      <div :class="`${isMobile ? 'col-12 q-mb-xl' : 'col-6'} q-mr-xl`">
        <h2>Task Graph</h2>
        <p class="text-caption q-mb-none text-grey-8 q-pl-xs">
          Use "Add to Task Graph" button in Plugin Tasks table to insert YAML, and CTRL + Space or $ to trigger
          autocompletion.
        </p>
        <CodeEditor
          v-model="entryPoint.taskGraph"
          language="yaml"
          placeholder="# task graph yaml file"
          :showError="taskGraphError"
          :autocompletions="autocompletions"
          :readOnly="history || entryPoint.deleted"
          style="min-height: 200px"
        />
      </div>

      <div class="col">
        <h2>Task Plugins</h2>
        <div class="row items-start no-wrap q-mt-lg">
          <AssignPluginsDropdown
            v-model:selectedPlugins="entryPoint.plugins"
            class="col"
            :disable="entryPoint.deleted"
          />
        </div>
        <TableComponent
          :rows="tasks"
          :columns="taskColumns"
          title="Function Tasks"
          :hideToggleDraft="true"
          :hideSearch="true"
          :disableSelect="true"
          :hideOpenBtn="true"
          :hideDeleteBtn="true"
          :hideCreateBtn="true"
          @syncResource="({ resource }) => syncPlugin(resource)"
        >
          <template #body-cell-inputParams="cellProps">
            <div
              v-for="(param, i) in cellProps.row.inputParams"
              :key="i"
            >
              <q-chip
                color="indigo"
                text-color="white"
                dense
                clickable
                class="q-mr-none"
              >
                {{ `${param.name}` }}
                <span
                  v-if="param.required"
                  class="text-red"
                  >*</span
                >
                : {{ param.parameterType.name }}
              </q-chip>
            </div>
          </template>
          <template #body-cell-outputParams="cellProps">
            <div
              v-for="(param, i) in cellProps.row.outputParams"
              :key="i"
            >
              <q-chip
                color="purple"
                text-color="white"
                dense
                clickable
                class="q-mr-none"
              >
                {{ `${param.name}` }}
                <span
                  v-if="param.required"
                  class="text-red"
                  >*</span
                >
                : {{ param.parameterType.name }}
              </q-chip>
            </div>
          </template>
          <template #body-cell-add="cellProps">
            <div
              class="row items-center justify-center no-wrap"
              style="gap: 4px"
            >
              <div class="row items-center justify-center action-button-slot">
                <q-btn
                  icon="add"
                  round
                  size="xs"
                  color="grey-5"
                  text-color="black"
                  aria-label="Add Task"
                  @click="addToTaskGraph(cellProps.row)"
                >
                  <q-tooltip>Add Task</q-tooltip>
                </q-btn>
              </div>

              <div class="row items-center justify-center action-button-slot">
                <q-btn
                  v-if="swappableTasksByTask.get(cellProps.row)?.length"
                  icon="sym_o_sync_alt"
                  round
                  size="xs"
                  color="primary"
                  aria-label="Add Swappable Task"
                  @click="openAddSwappableTaskDialog(cellProps.row)"
                >
                  <q-tooltip>
                    <div class="q-mb-sm">Add Swappable Task</div>
                    <div>Swappable with:</div>
                    <ul class="q-my-none q-pl-md">
                      <li
                        v-for="task in swappableTasksByTask.get(cellProps.row)"
                        :key="`${task.plugin.id}-${task.id || task.name}`"
                      >
                        {{ task.name }}
                      </li>
                    </ul>
                  </q-tooltip>
                </q-btn>
              </div>
            </div>
          </template>
        </TableComponent>
      </div>
    </div>
  </fieldset>

  <fieldset
    class="q-px-lg q-mt-lg q-pt-lg"
    :class="history || entryPoint.deleted ? `disabled` : ``"
  >
    <legend>Artifact Info</legend>
    <div
      class="row"
      :style="{ 'pointer-events': history || entryPoint.deleted ? 'none' : '' }"
    >
      <div :class="`${isMobile ? 'col-12 q-mb-xl' : 'col-6'} q-mr-xl`">
        <h2>Artifact Output Graph</h2>
        <p class="text-caption q-mb-none text-grey-8 q-pl-xs">
          Use "Add to Artifact Output Graph" button in Artifact Tasks table to insert YAML, and CTRL + Space or $ to
          trigger autocompletion.
        </p>
        <CodeEditor
          v-model="entryPoint.artifactGraph"
          :additionalCode="entryPoint.taskGraph"
          language="yaml"
          :autocompletions="autocompletions"
          placeholder="# task graph yaml file"
          :readOnly="history || entryPoint.deleted"
          style="min-height: 200px"
        />
      </div>

      <div class="col">
        <h2>Artifact Task Plugins</h2>
        <div class="row items-start no-wrap q-mt-lg">
          <AssignPluginsDropdown
            v-model:selectedPlugins="entryPoint.artifactPlugins"
            class="col"
            :disable="entryPoint.deleted"
          />
        </div>
        <TableComponent
          :rows="artifactTasks"
          :columns="artifactTaskColumns"
          title="Artifact Tasks"
          :hideToggleDraft="true"
          :hideSearch="true"
          :disableSelect="true"
          :hideOpenBtn="true"
          :hideDeleteBtn="true"
          :hideCreateBtn="true"
          @syncResource="({ resource }) => syncPlugin(resource, 'artifactPlugins')"
        >
          <template #body-cell-outputParams="cellProps">
            <div
              v-for="(param, i) in cellProps.row.outputParams"
              :key="i"
            >
              <q-chip
                color="purple"
                text-color="white"
                dense
                clickable
                class="q-mr-none"
              >
                {{ `${param.name}` }}
                <span
                  v-if="param.required"
                  class="text-red"
                  >*</span
                >
                : {{ param.parameterType.name }}
              </q-chip>
            </div>
          </template>
          <template #body-cell-add="cellProps">
            <q-btn
              icon="add"
              round
              size="xs"
              color="grey-5"
              text-color="black"
              @click="addToArtifactGraph(cellProps.row)"
            />
          </template>
        </TableComponent>
      </div>
    </div>
  </fieldset>

  <div
    class="row items-center q-my-lg"
    style="row-gap: 8px"
  >
    <q-btn
      v-if="mode === 'createResource'"
      label="Save As Draft"
      color="secondary"
      class="q-mr-lg"
      :disable="history || !enableSubmit"
      :loading="isSavingDraft"
      @click="submitDraft()"
    />
    <q-btn
      v-if="mode === 'editDraft' || mode === 'editRevisionDraft'"
      label="Convert to Resource"
      color="secondary"
      class="q-mr-lg"
      :disable="!entryPoint.id || history || entryPoint.deleted"
      :loading="isConverting"
      @click="convertDraft()"
    />
    <div class="q-ml-auto text-right">
      <q-btn
        outline
        color="primary"
        label="Cancel"
        class="q-mr-lg cancel-btn"
        :disable="isSavingDraft || isConverting"
        @click="
          confirmLeave = true;
          store.initialPage ? router.push('/entrypoints') : router.back();
        "
      />

      <span class="q-mr-lg">
        <q-btn
          label="Validate"
          color="primary"
          :disable="history || entryPoint.deleted"
          @click="validateEntrypoint()"
        />
      </span>

      <q-btn
        :color="history ? 'blue-2' : 'primary'"
        label="Submit EntryPoint"
        :disable="history || entryPoint.deleted || !enableSubmit || isSavingDraft || isConverting"
        @click="submit()"
      >
        <q-tooltip v-if="!enableSubmit"> No changes detected — nothing to save </q-tooltip>
      </q-btn>
    </div>
  </div>

  <DeleteDialog
    v-model="showDeleteDialogEntrypoint"
    type="Entrypoint"
    :name="entryPoint.name"
    @submit="deleteItem('entrypoints', copyAtEditStart?.name)"
  />
  <DeleteDialog
    v-model="showDeleteDialogParam"
    type="Parameter"
    :name="selectedParam?.name"
    @submit="deleteParam()"
  />
  <DeleteDialog
    v-model="showDeleteDialogArtifactParam"
    type="Artifact Parameter"
    :name="selectedArtifactParamProps?.row?.name"
    @submit="
      entryPoint.artifactParameters.splice(selectedArtifactParamProps.rowIndex, 1);
      showDeleteDialogArtifactParam = false;
    "
  />
  <EntrypointParamDialog
    v-model="showEntrypointParamDialog"
    :editParam="selectedParam"
    @updateParam="updateParam"
    @createParam="createParam"
  />
  <ArtifactParamDialog
    v-model="showArtifactParamDialog"
    @submit="addArtifactParam"
  />
  <AddSwappableTaskDialog
    v-model="showAddSwappableTaskDialog"
    v-model:selectedSwapStep="selectedSwapStep"
    v-model:selectedSwappableTasks="selectedSwappableTasks"
    :selectedSwapTask="selectedSwapTask"
    :swapStepOptions="swapStepOptions"
    :selectableSwappableTasks="selectableSwappableTasks"
    :canSubmit="canSubmitSwappableTasks"
    @stepChanged="resetSelectedSwappableTasks"
    @submit="addSelectedSwappableTasks"
  />
  <LeaveFormDialog
    v-model="showLeaveDialog"
    type="entrypoint"
    @leaveForm="leaveForm"
  />
  <ReturnToFormDialog
    v-model="showReturnDialog"
    @cancel="clearForm"
  />
  <InfoPopupDialog v-model="displayErrorDialog">
    <template #title>
      <label id="modalTitle"> Entrypoint Validation Errors </label>
    </template>
    Errors found: {{ validationIssues.length }}
    <ul>
      <li
        v-for="(issue, i) in validationIssues"
        :key="i"
        class="q-mb-md"
        style="white-space: pre-wrap"
      >
        {{ issue }}
      </li>
    </ul>
  </InfoPopupDialog>

  <EditPluginTaskParamDialog
    v-model="showEditArtifactParamDialog"
    :editParam="selectedParam"
    :pluginParameterTypes="pluginParameterTypes"
    :inputOrOutputParams="selectedTaskProps?.inputOrOutputParams"
    @updateParam="updateArtifactOutputParam"
    @addParam="addArtifactOutputParam"
  />
</template>

<script setup>
import { ref, inject, watch, computed, onMounted } from "vue";
import { useLoginStore } from "@/stores/LoginStore.ts";
import { useRouter, onBeforeRouteLeave } from "vue-router";
import DeleteDialog from "@/dialogs/DeleteDialog.vue";
import CodeEditor from "@/components/CodeEditor.vue";
import EntrypointParamDialog from "@/dialogs/EntrypointParamDialog.vue";
import { useRoute } from "vue-router";
import { useFormUtils } from "@/services/formUtils";
import * as api from "@/services/dataApi";
import * as notify from "../notify";
import PageTitle from "@/components/PageTitle.vue";
import RevisionDraftStatus from "@/components/RevisionDraftStatus.vue";
import TableComponent from "@/components/TableComponent.vue";
import LeaveFormDialog from "@/dialogs/LeaveFormDialog.vue";
import ReturnToFormDialog from "@/dialogs/ReturnToFormDialog.vue";
import InfoPopupDialog from "@/dialogs/InfoPopupDialog.vue";
import ArtifactParamDialog from "@/dialogs/ArtifactParamDialog.vue";
import AddSwappableTaskDialog from "@/dialogs/AddSwappableTaskDialog.vue";
import EditPluginTaskParamDialog from "@/dialogs/EditPluginTaskParamDialog.vue";
import AssignPluginsDropdown from "@/components/AssignPluginsDropdown.vue";
import ResourcePicker from "@/components/ResourcePicker.vue";
import YAML from "yaml";

const { mode, getData, autosaveRevisionDraft, submitForm, createDraft, convertToResource, deleteItem, getTitle } =
  useFormUtils();

const route = useRoute();

const router = useRouter();

const store = useLoginStore();

const isMobile = inject("isMobile");
const darkMode = inject("darkMode");

const history = computed(() => {
  return store.showRightDrawer;
});

function requiredRule(val) {
  return !!val || "This field is required";
}

const entryPoint = ref({
  name: "",
  group: store.loggedInGroup.id,
  description: "",
  parameters: [],
  artifactParameters: [],
  taskGraph: "",
  artifactGraph: "",
  queues: [],
  plugins: [],
  artifactPlugins: [],
});

const autosaveStatus = autosaveRevisionDraft("entrypoints", entryPoint, prepareEntrypointContent);

const ORIGINAL_COPY = {
  name: "",
  group: store.loggedInGroup.id,
  description: "",
  parameters: [],
  artifactParameters: [],
  taskGraph: "",
  artifactGraph: "",
  queues: [],
  plugins: [],
  artifactPlugins: [],
};

const valuesChangedFromOriginal = computed(() => {
  return hasEntrypointChanges(ORIGINAL_COPY);
});

const enableSubmit = computed(() => {
  if (route.params.id === "new" && valuesChangedFromOriginal.value) {
    return true;
  } else if (route.params.id !== "new" && valuesChangedFromEditStart.value) {
    return true;
  } else {
    return false;
  }
});

const copyAtEditStart = ref({});

onMounted(async () => {
  if (mode.value === "editResource" && route.query.snapshotId && !store.showRightDrawer) {
    store.showRightDrawer = true;
  } else if (store.savedForms?.entrypoints && route.params.id === "new") {
    copyAtEditStart.value = JSON.parse(JSON.stringify(entryPoint.value));
    showReturnDialog.value = true;
    entryPoint.value = store.savedForms.entrypoints;
    await checkIfStillValid("queues");
    await checkIfStillValid("plugins");
  } else {
    await getEntrypoint();
    copyAtEditStart.value = JSON.parse(JSON.stringify(entryPoint.value));
    getPluginParameterTypes();
  }
});

const pluginParameterTypes = ref([]);

async function getPluginParameterTypes() {
  try {
    const res = await api.getData("pluginParameterTypes", { rowsPerPage: 0 });
    pluginParameterTypes.value = res.data.data;
  } catch (err) {
    notify.error(err.response.data.message);
  }
}

watch(
  () => store.selectedSnapshot,
  async (ep) => {
    if (ep) {
      entryPoint.value = ep;
      copyAtEditStart.value = JSON.parse(JSON.stringify(entryPoint.value));
    } else {
      await getEntrypoint();
      copyAtEditStart.value = JSON.parse(JSON.stringify(entryPoint.value));
    }
  },
);

const valuesChangedFromEditStart = computed(() => {
  return Object.keys(copyAtEditStart.value).length > 0 && hasEntrypointChanges(copyAtEditStart.value);
});

const tasks = ref([]);
const artifactTasks = ref([]);

watch(
  () => entryPoint.value.plugins,
  () => {
    tasks.value = [];
    entryPoint.value.plugins.forEach((plugin) => {
      if (typeof plugin === "number") return;
      plugin.files.forEach((file) => {
        file.tasks.functions.forEach((fTask) => {
          tasks.value.push({ ...fTask, plugin });
        });
      });
    });
  },
  { deep: true },
);

watch(
  () => entryPoint.value.artifactPlugins,
  () => {
    artifactTasks.value = [];
    entryPoint.value.artifactPlugins.forEach((plugin) => {
      if (typeof plugin === "number") return;
      plugin.files.forEach((file) => {
        file.tasks.artifacts.forEach((fTask) => {
          artifactTasks.value.push({ ...fTask, plugin });
        });
      });
    });
  },
  { deep: true },
);

const autocompletions = computed(() => {
  return [...entryPoint.value.parameters, ...entryPoint.value.artifactParameters].map((param) => {
    return {
      label: `$${param.name}`,
      type: "variable",
    };
  });
});

// const autocompletionsArtifacts = computed(() => {
//   if (entryPoint.value.artifactParameters.length === 0) return [];
//   return entryPoint.value.artifactParameters.map((param) => {
//     return {
//       label: `$${param.name}`,
//       type: "variable",
//     };
//   });
// });

const basicInfoForm = ref(null);

const columns = [
  { name: "name", label: "Name", align: "left", field: "name", sortable: true },
  { name: "type", label: "Type", align: "left", field: "parameterType", sortable: true },
  { name: "defaultValue", label: "Default Value (optional)", align: "left", field: "defaultValue", sortable: true },
  { name: "actions", label: "Actions", align: "center" },
];

const artifactColumns = [
  { name: "name", label: "Name", align: "left", field: "name", sortable: true },
  {
    name: "outputParams",
    label: "Output Parameters",
    align: "right",
    field: "outputParams",
    sortable: false,
    classes: "vertical-top",
  },
  { name: "delete", label: "Delete", align: "center" },
];

const taskColumns = [
  {
    name: "plugin",
    label: "Plugin",
    align: "left",
    field: "plugin",
    sortable: true,
    resourceType: "plugin",
    sort: (a, b) => a.name.localeCompare(b.name),
  },
  { name: "taskName", label: "Task", align: "left", field: "name", sortable: true },
  {
    name: "inputParams",
    label: "Input Parameters",
    align: "right",
    field: "inputParams",
    sortable: false,
    classes: "vertical-top",
  },
  {
    name: "outputParams",
    label: "Output Parameters",
    align: "right",
    field: "outputParams",
    sortable: false,
    classes: "vertical-top",
  },
  { name: "add", label: "Add to Task Graph", align: "center", sortable: false },
];

const artifactTaskColumns = [
  {
    name: "plugin",
    label: "Plugin",
    align: "left",
    field: "plugin",
    sortable: true,
    resourceType: "plugin",
    sort: (a, b) => a.name.localeCompare(b.name),
  },
  {
    name: "taskName",
    label: "Task",
    align: "left",
    field: "name",
    sortable: true,
  },
  {
    name: "outputParams",
    label: "Output Parameters",
    align: "right",
    field: "outputParams",
    sortable: false,
    classes: "vertical-top",
  },
  { name: "add", label: "Add to Artifact Output Graph", align: "center", sortable: false },
];

const showReturnDialog = ref(false);

async function getEntrypoint() {
  const data = await getData("entrypoints");
  if (data) entryPoint.value = data;
}

async function checkIfStillValid(type) {
  for (let index = store.savedForms.entrypoints[type].length - 1; index >= 0; index--) {
    const id = store.savedForms.entrypoints[type][index].id;
    try {
      await api.getItem(type, id);
    } catch (err) {
      await store.savedForms.entrypoints[type].splice(index, 1);
      console.warn(err);
    }
  }
}

const taskGraphError = ref("");
const isSavingDraft = ref(false);
const isConverting = ref(false);

const taskGraphPlaceholderError = computed(() => {
  const placeholders = entryPoint.value.taskGraph.match(
    /<(?:step-name(?:-\d+)?|swap-name(?:-\d+)?|task-alias(?:-\d+)?|input-value)>/g,
  );
  if (!placeholders) return "";

  const normalizedPlaceholders = placeholders.map((placeholder) => {
    if (/^<step-name(?:-\d+)?>$/.test(placeholder)) return "<step-name>";
    if (/^<swap-name(?:-\d+)?>$/.test(placeholder)) return "<swap-name>";
    if (/^<task-alias(?:-\d+)?>$/.test(placeholder)) return "<task-alias>";
    return placeholder;
  });

  return `Replace ${[...new Set(normalizedPlaceholders)].join(", ")} placeholders`;
});

async function validateForSubmit() {
  if (entryPoint.value.taskGraph.length === 0) {
    taskGraphError.value = "This field is required";
  }
  return (await basicInfoForm.value.validate()) && taskGraphError.value === "";
}

async function submit() {
  if (!(await validateForSubmit())) return;
  await submitForm(
    "entrypoints",
    prepareEntrypointSubmitPayload(),
    () => {
      confirmLeave.value = true;
    },
    mode.value === "editResource" ? handleSubmitError : undefined,
  );
}

async function handleSubmitError(err) {
  showValidationError(err, "Failed to save Entrypoint");
  await refreshPluginLatestState();
}

async function submitDraft() {
  if (isSavingDraft.value) return;
  isSavingDraft.value = true;

  try {
    if (!(await basicInfoForm.value.validate())) return;
    confirmLeave.value = true;
    await createDraft("entrypoints", prepareEntrypointPayload());
  } finally {
    confirmLeave.value = false;
    isSavingDraft.value = false;
  }
}

async function convertDraft() {
  if (isConverting.value) return;
  isConverting.value = true;

  try {
    const hasChanges = valuesChangedFromEditStart.value;
    if (hasChanges && !(await validateForSubmit())) return;
    const payload = { ...prepareEntrypointSubmitPayload(), id: entryPoint.value.id };
    await convertToResource("entrypoints", payload, hasChanges, () => {
      confirmLeave.value = true;
    });
  } finally {
    confirmLeave.value = false;
    isConverting.value = false;
  }
}

function prepareEntrypointSubmitPayload() {
  if (mode.value === "createRevisionDraft" || mode.value === "editRevisionDraft") {
    return { ...prepareEntrypointContent(), resourceSnapshot: entryPoint.value.resourceSnapshot };
  }
  return prepareEntrypointPayload();
}

// Revision drafts save the form content and inherit plugin versions from the base snapshot.
function prepareEntrypointContent(candidate = entryPoint.value) {
  return {
    name: candidate.name,
    description: candidate.description,
    taskGraph: candidate.taskGraph,
    artifactGraph: candidate.artifactGraph,
    parameters: candidate.parameters.map((param) => ({
      name: param.name,
      parameterType: param.parameterType,
      defaultValue: param.defaultValue,
    })),
    artifactParameters: candidate.artifactParameters.map((param) => ({
      name: param.name,
      outputParams: param.outputParams.map((oParam) => ({
        name: oParam.name,
        parameterType: oParam.parameterType.id,
      })),
    })),
    queues: (candidate.queues ?? []).map((queue) => queue.id),
  };
}

function prepareEntrypointPayload(candidate = entryPoint.value) {
  const payload = prepareEntrypointContent(candidate);
  if (route.params.id === "new") {
    payload.group = candidate.group;
  }
  if (mode.value === "createResource" || mode.value === "editDraft") {
    payload.plugins = candidate.plugins.map((plugin) => plugin.id);
    payload.artifactPlugins = candidate.artifactPlugins.map((plugin) => plugin.id);
  } else {
    payload.pluginSnapshotIds = candidate.plugins.map((plugin) => plugin.snapshotId ?? plugin.snapshot);
    payload.artifactPluginSnapshotIds = candidate.artifactPlugins.map((plugin) => plugin.snapshotId ?? plugin.snapshot);
    payload.resourceSnapshot = candidate.resourceSnapshot;
  }
  return payload;
}

function hasEntrypointChanges(original) {
  const before = prepareEntrypointPayload(original);
  const after = prepareEntrypointPayload();
  // Binding order has no effect; retain ordering in the submitted payload and other content.
  for (const key of ["plugins", "artifactPlugins", "pluginSnapshotIds", "artifactPluginSnapshotIds"]) {
    before[key]?.sort((a, b) => a - b);
    after[key]?.sort((a, b) => a - b);
  }
  return JSON.stringify(before) !== JSON.stringify(after);
}

async function refreshPluginLatestState() {
  const pluginIds = [...new Set([...entryPoint.value.plugins, ...entryPoint.value.artifactPlugins].map((p) => p.id))];
  await Promise.all(
    pluginIds.map(async (id) => {
      try {
        const res = await api.getItem("plugins", id);
        for (const type of ["plugins", "artifactPlugins"]) {
          entryPoint.value[type]
            .filter((plugin) => plugin.id === id)
            .forEach((plugin) => {
              plugin.latestSnapshot = (plugin.snapshotId ?? plugin.snapshot) === res.data.snapshot;
            });
        }
      } catch (err) {
        console.warn(err);
        notify.error(err?.response?.data?.message || "Failed to refresh plugin versions");
      }
    }),
  );
}

watch(
  () => entryPoint.value.taskGraph,
  (newVal) => {
    if (clearFormExecuted.value) {
      clearFormExecuted.value = false;
    } else {
      taskGraphError.value = newVal.length > 0 ? "" : "This field is required";
      if (taskGraphPlaceholderError.value) {
        taskGraphError.value = taskGraphPlaceholderError.value;
      }
    }
  },
);

const showDeleteDialogEntrypoint = ref(false);
const showDeleteDialogParam = ref(false);
const showDeleteDialogArtifactParam = ref(false);
const selectedParam = ref({});
const selectedParamIndex = ref("");
const selectedParamType = ref("");
const selectedArtifactParamProps = ref("");

function deleteParam() {
  console.log("selectedParamType.value = ", selectedParamType.value);
  entryPoint.value[selectedParamType.value] = entryPoint.value[selectedParamType.value].filter(
    (param) => param.name !== selectedParam.value.name,
  );
  showDeleteDialogParam.value = false;
}

const showEntrypointParamDialog = ref(false);
const showArtifactParamDialog = ref(false);

function updateParam(parameter) {
  entryPoint.value.parameters[selectedParamIndex.value] = { ...parameter };
  showEntrypointParamDialog.value = false;
}

function createParam(parameter) {
  entryPoint.value.parameters.push({ ...parameter });
  showEntrypointParamDialog.value = false;
}

const queues = ref([]);

async function getQueues(val = "", update) {
  update(async () => {
    try {
      const res = await api.getData("queues", {
        search: val,
        rowsPerPage: 0, // get all
        index: 0,
      });
      queues.value = res.data.data;
    } catch (err) {
      notify.error(err.response.data.message);
    }
  });
}

function getNextStepNamePlaceholder() {
  let highestStepNumber = 0;

  for (const match of entryPoint.value.taskGraph.matchAll(/^<step-name-(\d+)>:/gm)) {
    highestStepNumber = Math.max(highestStepNumber, Number(match[1]));
  }

  return `<step-name-${highestStepNumber + 1}>`;
}

function getNextSwapNamePlaceholder() {
  let highestSwapNumber = 0;

  for (const match of entryPoint.value.taskGraph.matchAll(/<swap-name-(\d+)>/g)) {
    highestSwapNumber = Math.max(highestSwapNumber, Number(match[1]));
  }

  return `<swap-name-${highestSwapNumber + 1}>`;
}

function addToTaskGraph(task) {
  console.log("task = ", task);
  // always use Mixed Style Invocation
  const stepNamePlaceholder = getNextStepNamePlaceholder();
  let string = `${stepNamePlaceholder}:\n  task: ${task.name}`;
  if (task.inputParams.length > 0) {
    string += `\n  kwargs:`;
    task.inputParams.forEach((param) => {
      string += `\n    ${param.name}: <input-value>`;
    });
  }
  if (entryPoint.value.taskGraph.trim().length === 0) {
    entryPoint.value.taskGraph = string;
  } else {
    entryPoint.value.taskGraph += `\n${string}`;
  }
}

const selectedSwapTask = ref(null);
const eligibleSwappableTasks = ref([]);
const selectedSwappableTasks = ref([]);
const eligibleSwapGroups = ref([]);
const swapStepOptions = ref([]);
const selectedSwapStep = ref(null);
const showAddSwappableTaskDialog = ref(false);

function getOutputParameterTypes(task) {
  return task.outputParams.map(
    (parameter) => parameter.parameterType?.id ?? parameter.parameterType?.name ?? parameter.parameterType,
  );
}

function findSwappableTasks(task) {
  const outputParameterTypes = getOutputParameterTypes(task);

  return tasks.value.filter((candidate) => {
    if (candidate === task) return false;

    const candidateOutputParameterTypes = getOutputParameterTypes(candidate);
    return (
      candidateOutputParameterTypes.length === outputParameterTypes.length &&
      candidateOutputParameterTypes.every((type, index) => type === outputParameterTypes[index])
    );
  });
}

const swappableTasksByTask = computed(() => new Map(tasks.value.map((task) => [task, findSwappableTasks(task)])));

const taskGraphObject = computed(() => {
  try {
    return YAML.parse(entryPoint.value.taskGraph);
  } catch {
    return null;
  }
});

function findEligibleSwapGroups() {
  if (
    !selectedSwapTask.value ||
    !taskGraphObject.value ||
    typeof taskGraphObject.value !== "object" ||
    Array.isArray(taskGraphObject.value)
  )
    return [];
  console.log("eligibleSwappableTasks = ", eligibleSwappableTasks.value);
  const eligibleTaskNames = new Set(eligibleSwappableTasks.value.map((task) => task.name));
  if (selectedSwapTask.value) {
    eligibleTaskNames.add(selectedSwapTask.value.name);
  }
  const swapGroups = [];

  Object.entries(taskGraphObject.value).forEach(([stepName, step]) => {
    if (!step || typeof step !== "object" || Array.isArray(step)) return;

    const swapEntries = Object.entries(step).filter(
      ([swapName, swapGroup]) =>
        swapName.startsWith("?") && swapGroup && typeof swapGroup === "object" && !Array.isArray(swapGroup),
    );
    if (swapEntries.length !== 1) return;

    const [swapName, swapGroup] = swapEntries[0];
    const outputs = swapGroup["?outputs"];
    if (!Array.isArray(outputs) || outputs.length !== selectedSwapTask.value.outputParams.length) return;

    const taskAliases = Object.entries(swapGroup).filter(([name]) => name !== "?outputs");
    const taskNames = taskAliases.map(([, taskDefinition]) => {
      if (!taskDefinition || typeof taskDefinition !== "object" || Array.isArray(taskDefinition)) return null;
      if ("task" in taskDefinition) return taskDefinition.task;
      const names = Object.keys(taskDefinition).filter((name) => name !== "dependencies");
      return names.length === 1 ? names[0] : null;
    });
    const allTasksAreSwappable =
      taskAliases.length > 0 && taskNames.every((taskName) => eligibleTaskNames.has(taskName));

    if (allTasksAreSwappable) {
      swapGroups.push({ stepName, swapName, taskNames, label: stepName, createNew: false });
    }
  });

  return swapGroups;
}

function resetSelectedSwappableTasks() {
  selectedSwappableTasks.value = [selectedSwapTask.value];
}

function prepareSwappableTaskSelection(task) {
  selectedSwapTask.value = task;
  eligibleSwappableTasks.value = findSwappableTasks(task);
  eligibleSwapGroups.value = findEligibleSwapGroups();
  const newStepName = getNextStepNamePlaceholder();
  swapStepOptions.value = [
    {
      stepName: newStepName,
      swapName: null,
      taskNames: [],
      label: newStepName,
      createNew: true,
    },
    ...eligibleSwapGroups.value,
  ];
  selectedSwapStep.value = swapStepOptions.value[0];
  resetSelectedSwappableTasks();
}

function openAddSwappableTaskDialog(task) {
  prepareSwappableTaskSelection(task);
  showAddSwappableTaskDialog.value = true;
}

watch(
  [tasks, taskGraphObject],
  () => {
    if (!showAddSwappableTaskDialog.value) return;
    const task = tasks.value.find((candidate) => candidate.name === selectedSwapTask.value?.name);
    if (task) {
      prepareSwappableTaskSelection(task);
    } else {
      showAddSwappableTaskDialog.value = false;
    }
  },
  { deep: true },
);

const selectableSwappableTasks = computed(() =>
  selectedSwapStep.value?.createNew
    ? eligibleSwappableTasks.value
    : [selectedSwapTask.value, ...eligibleSwappableTasks.value].filter(Boolean),
);

const canSubmitSwappableTasks = computed(() =>
  selectedSwapStep.value?.createNew
    ? selectedSwappableTasks.value.length >= 2
    : selectedSwappableTasks.value.length >= 1,
);

function addSwappableTaskToGraph() {
  const stepNamePlaceholder = getNextStepNamePlaceholder();
  const swapNamePlaceholder = getNextSwapNamePlaceholder();
  let string = `${stepNamePlaceholder}:\n  ?${swapNamePlaceholder}:`;
  const outputNames = selectedSwapTask.value.outputParams.map((parameter) => parameter.name);
  string += `\n    ?outputs: ${JSON.stringify(outputNames)}`;

  selectedSwappableTasks.value.forEach((task, index) => {
    string += `\n    <task-alias-${index + 1}>:\n      task: ${task.name}`;
    if (task.inputParams.length > 0) {
      string += `\n      kwargs:`;
      task.inputParams.forEach((parameter) => {
        string += `\n        ${parameter.name}: <input-value>`;
      });
    }
  });

  if (entryPoint.value.taskGraph.trim().length === 0) {
    entryPoint.value.taskGraph = string;
  } else {
    entryPoint.value.taskGraph += `\n${string}`;
  }
}

function getNextTaskAliasPlaceholder(swapGroup) {
  let highestAliasNumber = 0;

  Object.keys(swapGroup).forEach((alias) => {
    const match = alias.match(/^<task-alias-(\d+)>$/);
    if (match) {
      highestAliasNumber = Math.max(highestAliasNumber, Number(match[1]));
    }
  });

  return `<task-alias-${highestAliasNumber + 1}>`;
}

function addTasksToExistingSwapGroup() {
  if (!taskGraphObject.value || !selectedSwapStep.value) return;

  const { stepName, swapName } = selectedSwapStep.value;
  const swapGroup = taskGraphObject.value[stepName]?.[swapName];
  if (!swapGroup) return;

  selectedSwappableTasks.value.forEach((task) => {
    const taskDefinition = { task: task.name };
    if (task.inputParams.length > 0) {
      taskDefinition.kwargs = Object.fromEntries(
        task.inputParams.map((parameter) => [parameter.name, "<input-value>"]),
      );
    }

    swapGroup[getNextTaskAliasPlaceholder(swapGroup)] = taskDefinition;
  });

  entryPoint.value.taskGraph = YAML.stringify(taskGraphObject.value).trimEnd();
}

function addSelectedSwappableTasks() {
  if (selectedSwapStep.value?.createNew) {
    addSwappableTaskToGraph();
  } else {
    addTasksToExistingSwapGroup();
  }
}

function addToArtifactGraph(task) {
  const string = `<output-name>:\n  contents: <contents>\n  task:\n    name: ${task.name}`;
  if (entryPoint.value.artifactGraph.trim().length === 0) {
    entryPoint.value.artifactGraph = string;
  } else {
    entryPoint.value.artifactGraph += `\n${string}`;
  }
}

const showLeaveDialog = ref(false);
const confirmLeave = ref(false);
const toPath = ref();

onBeforeRouteLeave((to) => {
  toPath.value = to.path;
  if (confirmLeave.value || !valuesChangedFromEditStart.value || history.value) {
    return true;
  } else if (route.params.id === "new") {
    leaveForm();
  } else {
    showLeaveDialog.value = true;
    return false;
  }
});

const clearFormExecuted = ref(false);

function clearForm() {
  entryPoint.value = {
    name: "",
    group: store.loggedInGroup.id,
    description: "",
    parameters: [],
    artifactParameters: [],
    taskGraph: "",
    artifactGraph: "",
    queues: [],
    plugins: [],
    artifactPlugins: [],
  };
  basicInfoForm.value.reset();
  clearFormExecuted.value = true;
  taskGraphError.value = "";
  store.savedForms.entrypoints = null;
  copyAtEditStart.value = JSON.parse(JSON.stringify(entryPoint.value));
}

function leaveForm() {
  if (route.params.id === "new" && valuesChangedFromOriginal.value) {
    store.savedForms.entrypoints = entryPoint.value;
  } else {
    store.savedForms.entrypoints = null;
  }
  confirmLeave.value = true;
  router.push(toPath.value);
}

const objectForDeletion = ref();

const validationIssues = ref([]);
const displayErrorDialog = ref(false);

async function validateEntrypoint() {
  if (taskGraphError.value) {
    notify.error(taskGraphError.value);
    return;
  }
  if (!entryPoint.value.name) {
    notify.error("Please provide an Entrypoint name");
    return;
  }

  const submitObject = prepareEntrypointPayload();
  delete submitObject.resourceSnapshot;
  try {
    if (mode.value === "editDraft") {
      await api.addItem("entrypoints", { ...submitObject, group: entryPoint.value.group.id }, true);
    } else if (mode.value === "createResource") {
      await api.addItem("entrypoints", submitObject, true);
    } else {
      await api.updateItem("entrypoints", route.params.id, submitObject, true);
    }
    notify.success("Entrypoint is valid!");
  } catch (err) {
    showValidationError(err, "Failed to validate Entrypoint");
    await refreshPluginLatestState();
  }
}

function showValidationError(err, fallbackMessage) {
  const reason = err.response?.data?.detail?.reason;
  const responseValidationIssues = [
    ...(Array.isArray(reason?.schema_issues) ? reason.schema_issues : []),
    ...(Array.isArray(reason?.swap_issues) ? reason.swap_issues : []),
    ...(Array.isArray(reason?.rendered_validation_errors) ? reason.rendered_validation_errors : []),
    ...(Array.isArray(reason?.missing_global_params)
      ? reason.missing_global_params.map((name) => `Missing global parameter: ${name}`)
      : []),
  ];
  if (responseValidationIssues.length > 0) {
    validationIssues.value = responseValidationIssues;
    displayErrorDialog.value = true;
  } else {
    notify.error(err.response?.data?.message ?? fallbackMessage);
  }
}

function addArtifactParam(param) {
  entryPoint.value.artifactParameters.push(param);
  showArtifactParamDialog.value = false;
}

const showEditArtifactParamDialog = ref(false);
const selectedTaskProps = ref();

function handleSelectedParam(action, paramProps, paramIndex, inputOrOutputParams, functionsOrArtifacts) {
  selectedTaskProps.value = paramProps;
  selectedTaskProps.value.paramIndex = paramIndex;
  selectedTaskProps.value.inputOrOutputParams = inputOrOutputParams;
  selectedTaskProps.value.functionsOrArtifacts = functionsOrArtifacts;
  if (action === "create") {
    selectedParam.value = "";
    return;
  }
  selectedParam.value =
    selectedTaskProps.value.row[selectedTaskProps.value.inputOrOutputParams][selectedTaskProps.value.paramIndex];
}

function updateArtifactOutputParam(updatedParam) {
  entryPoint.value.artifactParameters[selectedTaskProps.value.rowIndex][selectedTaskProps.value.inputOrOutputParams][
    selectedTaskProps.value.paramIndex
  ] = updatedParam;
}

function addArtifactOutputParam(newParam) {
  entryPoint.value.artifactParameters[selectedTaskProps.value.rowIndex][
    selectedTaskProps.value.inputOrOutputParams
  ].push(newParam);
}

async function syncPlugin(plugin, type = "plugins") {
  try {
    const res = await api.getItem("plugins", plugin.id);

    const index = entryPoint.value[type].findIndex((p) => p.id === plugin.id);
    if (index === -1) return;
    const selectionChanged =
      (entryPoint.value[type][index].snapshotId ?? entryPoint.value[type][index].snapshot) !== res.data.snapshot;
    entryPoint.value[type].splice(index, 1, res.data);

    notify.success(
      selectionChanged
        ? `Selected latest version of '${res.data.name}'. Submit Entrypoint to save.`
        : `Already selected latest version of '${res.data.name}'.`,
    );
  } catch (err) {
    console.warn(err);
    notify.error(err?.response?.data?.message || "Failed to sync plugin");
  }
}
</script>

<style scoped>
.action-button-slot {
  width: 24px;
  height: 24px;
}
</style>
