<template>
  <div
    class="column"
    style="min-height: calc(100vh - 100px)"
  >
    <div class="row items-center justify-between">
      <PageTitle
        :title="`Job ${$route.params.id} Dashboard`"
        :deleted="job?.deleted"
        resourceType="job"
      />
      <q-btn
        v-if="job && !job.deleted"
        color="negative"
        icon="sym_o_delete"
        label="Delete Job"
        @click="showDeleteDialog = true"
      />
    </div>
    <q-banner
      v-if="job?.deleted"
      dense
      class="text-white bg-red q-mt-md"
    >
      <template #avatar>
        <q-icon
          name="warning"
          color="white"
        />
      </template>
      This Job has been deleted and cannot be modified.
    </q-banner>
    <div class="q-my-lg">
      <q-tabs
        v-model="tab"
        indicator-color="primary"
        dense
        no-caps
        align="left"
      >
        <q-tab
          name="overview"
          label="Overview"
        />
        <q-tab
          name="logs"
          :label="`Logs ${logTotalNumber ? `(${logTotalNumber})` : ''}`"
        />
        <q-tab
          name="metrics"
          :label="`Metrics ${metrics.length ? `(${metrics.length})` : ''}`"
        />
        <q-tab
          name="artifacts"
          :label="`Output Artifacts ${job?.artifacts.length ? `(${job?.artifacts.length})` : ''}`"
        />
      </q-tabs>
      <q-separator />
    </div>
    <div
      v-if="tab === 'overview'"
      class="row q-gutter-lg"
    >
      <div
        class="col"
        :class="`${isMedium ? 'col-12' : 'col'}`"
      >
        <h2>Details</h2>
        <KeyValueTable :rows="overviewRows">
          <template #tags="{ tags = [] }">
            <div style="margin-top: -5px; margin-bottom: -5px">
              <q-chip
                v-for="(tag, i) in tags"
                :key="i"
                color="primary"
                text-color="white"
                class="q-my-none"
              >
                {{ tag.name.length <= 18 ? tag.name : tag.name.replace(/(.{17})..+/, "$1…") }}
                <q-tooltip
                  v-if="tag.name.length > 18"
                  max-width="30vw"
                  style="overflow-wrap: break-word"
                >
                  {{ tag.name }}
                </q-tooltip>
              </q-chip>
              <q-btn
                v-if="job && !job.deleted"
                round
                size="xs"
                icon="add"
                color="grey-5"
                text-color="black"
                class="q-ml-xs"
                @click="showTagsDialog = true"
              />
            </div>
          </template>
          <template #experiment="{ experiment }">
            <ResourceBadge
              :resource="experiment"
              resourceType="experiment"
            />
          </template>
          <template #entrypoint="{ entrypoint }">
            <ResourceBadge
              :resource="entrypoint"
              resourceType="entrypoint"
            />
            <q-btn
              color="primary"
              label="View Graph"
              size="sm"
              class="q-ml-sm"
              :loading="isTaskGraphLoading"
              @click="viewGraph"
            />
          </template>
          <template #queue="{ queue }">
            <ResourceBadge
              :resource="queue"
              resourceType="queue"
            />
          </template>
          <template #status="{ status = '' }">
            <JobStatus :status="status" />
          </template>
        </KeyValueTable>
        <q-btn
          color="light-blue"
          icon="update"
          label="Re-Run Job"
          class="q-mt-lg"
          @click="reRunJob()"
        />
      </div>
      <div class="col">
        <h2>Entrypoint Parameters</h2>
        <TableComponent
          v-model:selected="selectedParam"
          :columns="parametersColumns"
          :rows="paramRows"
          rowKey="name"
          :hideCreateBtn="true"
          :hideDeleteBtn="true"
          style="margin-top: 0px"
          :disableSelect="true"
          class="q-mb-lg"
          @request="getJob"
        />
        <h2>Swaps</h2>
        <TableComponent
          :columns="swapsColumns"
          :rows="job?.swaps ?? []"
          rowKey="swapName"
          :hideCreateBtn="true"
          :hideDeleteBtn="true"
          :disableSelect="true"
          style="margin-top: 0px"
        />
      </div>
      <div class="col">
        <h2>Artifact Parameters</h2>
        <TableComponent
          v-model:selected="selectedUsedArtifact"
          :columns="artifactsUsedColumns"
          :rows="artifactsUsed"
          :hideCreateBtn="true"
          :hideDeleteBtn="true"
          style="margin-top: 0px"
          @edit="
            router.push(`/artifacts/${selectedUsedArtifact[0].id}?snapshotId=${selectedUsedArtifact[0].snapshotId}`)
          "
        />
      </div>
    </div>
    <div v-if="tab === 'logs'">
      <TableComponent
        ref="tableRef"
        title="Job Logs"
        :columns="logColumns"
        :rows="jobLogs"
        :hideDeleteBtn="true"
        :disableSelect="true"
        :hideCreateBtn="true"
        style="margin-top: 0"
        class="q-mb-lg"
        :loading="isLoading"
        :defaultSort="{ sortBy: 'created_on', descending: false }"
        @request="getLogs"
      >
        <template #body-cell-message="cellProps">
          <CodeEditor
            v-model="cellProps.row.message"
            :readOnly="true"
            language="text"
            maxHeight="215px"
            class="code-cell"
          />
        </template>
        <template #jobLogSlot>
          <q-select
            v-if="job.status !== 'finished' && job.status !== 'failed'"
            v-model="selectedFrequency"
            label="Refresh Frequency"
            :options="refreshOptions"
            option-value="value"
            option-label="label"
            emit-value
            map-options
            dense
            outlined
            style="width: 175px"
            class="q-mr-lg"
          />
          <q-select
            v-model="selectedSeverity"
            label="Filter Severity"
            :options="['DEBUG', 'INFO', 'WARNING', 'ERROR', 'CRITICAL']"
            multiple
            outlined
            dense
            use-chips
            class="q-mr-lg"
            style="width: 485px"
          >
            <template #option="{ itemProps, opt }">
              <q-item v-bind="itemProps">
                <q-item-section>
                  <q-item-label>
                    {{ opt }}
                  </q-item-label>
                </q-item-section>
                <q-item-section side>
                  <q-checkbox
                    v-model="selectedSeverity"
                    :val="opt"
                  />
                </q-item-section>
              </q-item>
            </template>
          </q-select>
        </template>
      </TableComponent>
    </div>
    <div
      v-if="tab === 'metrics'"
      class="row q-col-gutter-x-lg q-col-gutter-y-lg"
    >
      <div class="col-12">
        <!-- @request="getJobMetrics" is not needed because getJobMetrics is run by loadAllMetricHistories -->
        <TableComponent
          v-model:selected="selectedMetric"
          v-model:filter="filter"
          title="Job Metrics Latest Values"
          :columns="metricColumns"
          :rows="metrics"
          rowKey="name"
          :hideCreateBtn="true"
          :hideDeleteBtn="true"
          style="margin-top: 0px"
          class="q-mb-lg"
        />
        <div class="row items-center">
          <q-input
            v-model="filter"
            debounce="300"
            dense
            placeholder="Search metric charts"
            outlined
            class="col-grow"
            clearable
          >
            <template #prepend>
              <q-icon name="search" />
            </template>
          </q-input>
          <q-btn
            label="Refresh"
            color="primary"
            icon="refresh"
            class="q-ml-lg"
            @click="loadAllMetricHistories"
          />
        </div>
      </div>
      <div
        v-for="metric in filteredMetrics"
        :key="metric.name"
        :class="graphClass"
      >
        <PlotlyGraph
          :data="metric.data"
          :title="metric.name"
          :graphClass="graphClass"
        />
      </div>
      <div
        v-if="filteredMetrics.length === 0"
        class="row items-center q-mt-lg"
      >
        <q-icon
          name="sym_o_info"
          size="2.5em"
          color="grey-7"
          class="q-mr-sm"
        />
        <div style="opacity: 0.7">No metrics found</div>
      </div>
    </div>
    <div v-if="tab === 'artifacts'">
      <JobArtifactsTable
        :artifactIds="job.artifacts.map((artifact) => artifact.id)"
        style="margin-top: 0px"
      />
    </div>

    <q-space />
    <div class="row justify-end">
      <q-btn
        outline
        label="Return to Jobs"
        class="cancel-btn q-mt-lg"
        color="primary"
        @click="store.initialPage ? router.push('/jobs') : router.back()"
      />
    </div>
  </div>

  <AssignTagsDialog
    v-model="showTagsDialog"
    :editObj="job"
    type="jobs"
    @refreshTable="getJob"
  />
  <DeleteDialog
    v-model="showDeleteDialog"
    type="Job"
    :name="job?.description || `Job ID ${job?.id}`"
    @submit="deleteJob"
  />
  <InfoPopupDialog
    v-model="showTaskGraphDialog"
    @show="refreshTaskGraphEditor"
  >
    <template #title>
      <label id="modalTitle"> Task Graph YAML </label>
    </template>
    <CodeEditor
      ref="taskGraphEditor"
      v-model="taskGraphYaml"
      language="yaml"
      :readOnly="true"
      style="height: 50vh"
    />
  </InfoPopupDialog>
</template>

<script setup>
import { ref, computed, inject, watch, nextTick, onMounted, onBeforeUnmount } from "vue";
import PageTitle from "@/components/PageTitle.vue";
import * as api from "@/services/dataApi";
import { useRoute, useRouter } from "vue-router";
import KeyValueTable from "@/components/KeyValueTable.vue";
import AssignTagsDialog from "@/dialogs/AssignTagsDialog.vue";
import JobStatus from "@/components/JobStatus.vue";
import TableComponent from "@/components/TableComponent.vue";
import DeleteDialog from "@/dialogs/DeleteDialog.vue";
import * as notify from "../notify";
import PlotlyGraph from "@/components/PlotlyGraph.vue";
import CodeEditor from "@/components/CodeEditor.vue";
import JobArtifactsTable from "@/components/JobArtifactsTable.vue";
import { useLoginStore } from "@/stores/LoginStore.ts";
import ResourceBadge from "@/components/ResourceBadge.vue";
import InfoPopupDialog from "@/dialogs/InfoPopupDialog.vue";
import YAML from "yaml";

const store = useLoginStore();

const route = useRoute();
const router = useRouter();

const tab = ref("overview");
const isMedium = inject("isMedium");
const isMobile = inject("isMobile");

const job = ref();
const submitter = ref();
const showTagsDialog = ref(false);
const showDeleteDialog = ref(false);
const selectedParam = ref([]);
const selectedUsedArtifact = ref([]);
const selectedMetric = ref([]);
const metrics = ref([]);
const showTaskGraphDialog = ref(false);
const isTaskGraphLoading = ref(false);
const taskGraphYaml = ref("");
const taskGraphEditor = ref();

async function getJob() {
  try {
    const res = await api.getItem("jobs", route.params.id);
    job.value = res.data;
    await getUsedParams();
  } catch (err) {
    console.log(err);
  }
}

async function getSubmitter() {
  try {
    const res = await api.getSnapshots("jobs", route.params.id);
    // Snapshots are ordered oldest first; later updates belong to their callers.
    submitter.value = res.data.data[0]?.user;
  } catch (err) {
    console.warn(err);
  }
}

async function getGraph() {
  const selectedSwaps = Object.fromEntries(
    (job.value.swaps ?? []).map(({ swapName, taskAlias }) => [swapName, taskAlias]),
  );

  const res = await api.getGraph(job.value.entrypoint.id, job.value.entrypoint.snapshotId, selectedSwaps);
  return res.data?.graph ?? {};
}

async function getUsedParams() {
  try {
    const selectedSwaps = Object.fromEntries(
      (job.value.swaps ?? []).map(({ swapName, taskAlias }) => [swapName, taskAlias]),
    );
    const res = await api.getUsedParams(job.value.entrypoint.id, job.value.entrypoint.snapshotId, selectedSwaps);
    console.log("getUsedParams = ", res.data);
    const paramsWithoutValues = res.data.entrypointParams;
    // dynamicGlobalParameters endpoint doesnt have value, need to add
    paramsWithoutValues.forEach((param) => {
      param.value = job.value.values?.[param.name];
    });
    paramRows.value = paramsWithoutValues;
  } catch (err) {
    console.warn(err);
  }
}

async function viewGraph() {
  if (!job.value?.entrypoint) return;

  isTaskGraphLoading.value = true;

  try {
    const graphObject = await getGraph();
    taskGraphYaml.value = Object.keys(graphObject).length > 0 ? YAML.stringify(graphObject).trimEnd() : "";
    showTaskGraphDialog.value = true;
  } catch (err) {
    console.warn(err);
    notify.error(err.response?.data?.message ?? "Unable to load the task graph");
  } finally {
    isTaskGraphLoading.value = false;
  }
}

function refreshTaskGraphEditor() {
  taskGraphEditor.value?.refreshLayout();
}

onMounted(() => {
  getSubmitter();
  // to get tab counts
  getLogNumber();
  getJobMetrics();
});

const metricNames = computed(() => {
  return metrics.value.map((metric) => metric.name);
});

watch(tab, async (newVal) => {
  if (newVal === "metrics") {
    await loadAllMetricHistories();
  }
});

async function loadAllMetricHistories() {
  metricsData.value = [];
  await getJobMetrics();
  const promises = metricNames.value.map((name) => getJobMetricHistory(route.params.id, name));
  const results = await Promise.all(promises);
  metricsData.value = results;
}

const jobLogs = ref([]);
const selectedSeverity = ref(["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]);
watch(selectedSeverity, () => {
  if (selectedSeverity.value.length === 0) {
    selectedSeverity.value = ["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"];
  }
  tableRef.value.refreshTable();
});

const tableRef = ref(null);
const isLoading = ref(false);

async function getLogs(pagination) {
  isLoading.value = true;
  try {
    const res = await api.getJobLogs(job.value.id, pagination, selectedSeverity.value);
    jobLogs.value = res.data.data;
    logTotalNumber.value = res.data.totalNumResults;
    tableRef.value.updateTotalRows(res.data.totalNumResults);
  } catch (err) {
    console.log("err = ", err);
    notify.error(err.response.data.message);
  } finally {
    isLoading.value = false;
  }
}

const logTotalNumber = ref();

async function getLogNumber() {
  try {
    const res = await api.getJobLogs(route.params.id, {
      index: 0,
      pageLength: 1,
      search: "",
    });
    logTotalNumber.value = res.data.totalNumResults;
  } catch (err) {
    console.warn(err);
  }
}

const selectedFrequency = ref(5);
const refreshOptions = [
  { label: "5 Seconds", value: 5 },
  { label: "10 Seconds", value: 10 },
  { label: "15 Seconds", value: 15 },
  { label: "30 Seconds", value: 30 },
];

let logsIntervalId = null;

function clearLogsInterval() {
  if (logsIntervalId) {
    clearInterval(logsIntervalId);
    logsIntervalId = null;
  }
}

// clear polling when leaving page
onBeforeUnmount(() => {
  clearLogsInterval();
});

async function setupLogsPolling() {
  clearLogsInterval();

  if (tab.value !== "logs") return;

  await getJob(); // get job status
  if (job.value.status === "finished" || job.value.status === "failed") return;

  // Ensure the table is rendered so tableRef is non-null
  await nextTick();

  // Guard if the ref/method isn't ready yet
  if (!tableRef.value?.refreshTable) return;

  // Then start interval
  logsIntervalId = setInterval(async () => {
    await getJob(); // get job status
    if (job.value.status === "finished" || job.value.status === "failed") {
      clearLogsInterval();
      return;
    }
    tableRef.value?.refreshTable();
  }, selectedFrequency.value * 1000);
}

// React to BOTH tab changes and frequency changes
watch([tab, selectedFrequency], setupLogsPolling, { immediate: true });

async function getJobMetrics() {
  try {
    const res = await api.getJobMetrics(route.params.id);
    metrics.value = res.data;
  } catch (err) {
    console.log(err);
  }
}

const metricsData = ref([]);

async function getJobMetricHistory(id, name) {
  const res = await api.getJobMetricHistory(id, name);

  return {
    name,
    type: "scatter",
    data: [
      {
        x: res.data.data.map((obj) => obj.step),
        y: res.data.data.map((obj) => obj.value),
      },
    ],
  };
}

const filter = ref("");

const filteredMetrics = computed(() => {
  if (!filter.value) return metricsData.value;
  return metricsData.value.filter((metric) => metric.name.toLowerCase().includes(filter.value.toLowerCase()));
});

const graphClass = computed(() => {
  if (filteredMetrics.value.length <= 1 || isMobile.value) return "col-12";
  else if (filteredMetrics.value.length === 2 || isMedium.value) return "col-6";
  return "col-4";
});

function formatDate(dateString) {
  const options = {
    year: "2-digit",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hour12: true,
  };
  return new Date(dateString).toLocaleString("en-US", options);
}

const overviewRows = computed(() => [
  { label: "ID", value: job.value?.id },
  { label: "Description", value: job.value?.description },
  { label: "Status", slot: "status", props: { status: job.value?.status } },
  { label: "Created On", value: formatDate(job.value?.createdOn) },
  { label: "Created by", value: submitter.value?.username },
  { label: "Experiment", slot: "experiment", props: { experiment: job.value?.experiment } },
  { label: "Entrypoint", slot: "entrypoint", props: { entrypoint: job.value?.entrypoint } },
  {
    label: "Queue",
    slot: "queue",
    props: { queue: job.value?.queue },
  },
  { label: "Timeout", value: job.value?.timeout },
  { label: "Tags", slot: "tags", props: { tags: job.value?.tags } },
]);

const parametersColumns = [
  { name: "parameter", label: "Parameter", align: "left", field: "name", sortable: true },
  { name: "parameterType", label: "Type", align: "left", field: "parameterType", sortable: true },
  { name: "value", label: "Value", align: "left", field: "value", sortable: false },
];

const swapsColumns = [
  { name: "swapName", label: "Swap Name", align: "left", field: "swapName", sortable: true },
  { name: "taskAlias", label: "Task Alias", align: "left", field: "taskAlias", sortable: true },
  { name: "taskName", label: "Task Name", align: "left", field: "taskName", sortable: true },
];

const artifactsUsedColumns = [
  { name: "id", label: "ID", align: "left", field: "id", sortable: true },
  { name: "snapshotId", label: "Snapshot Id", align: "left", field: "snapshotId", sortable: false },
  { name: "artifactParamName", label: "Parameter Name", align: "left", field: "artifactParamName", sortable: true },
];

const metricColumns = [
  { name: "metric", label: "Metric", align: "left", field: "name", sortable: true },
  { name: "value", label: "Value", align: "left", field: "value", sortable: false },
];

const logColumns = [
  { name: "severity", label: "Severity", align: "left", field: "severity", sortable: true, classes: "vertical-top" },
  {
    name: "logger_name",
    label: "Logger Name",
    align: "left",
    field: "loggerName",
    sortable: true,
    classes: "vertical-top",
  },
  {
    name: "created_on",
    label: "Received On",
    align: "left",
    field: "createdOn",
    sortable: true,
    classes: "vertical-top",
  },
  { name: "message", label: "Message", align: "left", field: "message", sortable: false },
];

const paramRows = ref([]);

async function deleteJob() {
  try {
    await api.deleteItem("jobs", route.params.id);
    notify.success(`Successfully deleted job ID: ${route.params.id}`);
    showDeleteDialog.value = false;
    router.back();
  } catch (err) {
    notify.error(err.response.data.message);
  }
}

function reRunJob() {
  router.push({
    path: "/jobs/new",
    state: { oldJobId: route.params.id, jobSnapshotId: job.value.snapshot },
  });
}

const artifactsUsed = computed(() => {
  return Object.entries(job.value?.artifactValues ?? {}).map(([key, value]) => ({
    artifactParamName: key,
    id: value.id,
    snapshotId: value.snapshotId,
  }));
});
</script>

<style scoped>
:deep(.q-table .code-cell .cm-editor),
:deep(.q-table .code-cell .cm-content),
:deep(.q-table .code-cell .cm-scroller),
:deep(.q-table .code-cell .cm-line) {
  cursor: text !important;
}

:deep(.q-table .code-cell .cm-gutters) {
  cursor: default !important;
}
</style>
