<template>
  <TableComponent
    v-model:selected="selected"
    :rows="snapshots"
    :columns="columns"
    title="Snapshots"
    :hideCreateBtn="true"
    :hideSearch="true"
    rowKey="snapshot"
    :showAll="true"
    :style="{
      marginTop: '0',
      height: 'calc(100vh - 50px)',
    }"
    :hideOpenBtn="true"
    :hideDeleteBtn="true"
    :highlightSelection="true"
    :defaultSort="{ sortBy: 'snapshotCreatedOn', descending: true }"
    :preserveSort="false"
  >
    <!-- Keep the draft with its base row when sorting, without making it selectable. -->
    <template #before-row="{ row }">
      <q-tr
        v-if="row.snapshot === outdatedDraftSnapshot"
        :key="`draft-${row.snapshot}`"
        no-hover
      >
        <q-td class="text-left">
          <q-icon
            name="warning"
            color="warning"
            size="18px"
            class="q-mr-xs"
          />
          <span class="text-weight-medium">Revision Draft</span>
          <div class="text-caption">(based on snapshot {{ row.snapshot }})</div>
        </q-td>
      </q-tr>
    </template>
    <template #body-cell-snapshotCreatedOn="cellProps">
      <div :data-snapshot-id="cellProps.row.snapshot">
        {{
          new Intl.DateTimeFormat("en-US", {
            year: "2-digit",
            month: "2-digit",
            day: "2-digit",
            hour: "numeric",
            minute: "numeric",
            hour12: true,
          }).format(new Date(cellProps.row.snapshotCreatedOn))
        }}
        <q-chip
          v-if="cellProps.row.latestSnapshot"
          label="latest"
          size="md"
          dense
          color="orange"
          text-color="white"
        />
      </div>
    </template>
  </TableComponent>
</template>

<script setup>
import { useLoginStore } from "@/stores/LoginStore";
import { useRoute } from "vue-router";
import TableComponent from "@/components/TableComponent.vue";
import { ref, watch, nextTick, onWatcherCleanup } from "vue";
import * as api from "@/services/dataApi";

const store = useLoginStore();
const route = useRoute();

const snapshots = ref([]);
const selected = ref([]);
const outdatedDraftSnapshot = ref(null);

async function getSnapshots() {
  const type = route.meta.type;
  const id = route.params.id;
  outdatedDraftSnapshot.value = null;

  // Ignore late responses if the drawer closes or reopens for another resource.
  let cancelled = false;
  onWatcherCleanup(() => {
    cancelled = true;
  });

  try {
    const res = await api.getSnapshots(type, id);
    if (cancelled) return;
    snapshots.value = res.data.data.reverse();
    console.log("snapshots = ", snapshots.value);
    if (res.data.data.length > 0) {
      if (route.query.snapshotId) {
        // if snapshotId is provided in url, auto select it
        const index = res.data.data.findIndex((obj) => obj.snapshot === Number(route.query.snapshotId));
        selected.value = [snapshots.value[index]];
      } else {
        // else auto select the latest snapshot
        selected.value = [snapshots.value[0]];
      }
      // scroll to selected snapshot if needed
      await nextTick();
      const el = document.querySelector(`[data-snapshot-id="${selected.value[0]?.snapshot}"]`);
      el?.scrollIntoView({ behavior: "smooth", block: "center" });
    }

    // Load history first so it stays usable even if the draft lookup fails.
    const latest = snapshots.value.find((row) => row.latestSnapshot);
    if (cancelled || !latest?.hasDraft) return;

    const { data } = await api.getRevisionDraft(type, id);
    if (!cancelled && data.resourceSnapshot !== latest.snapshot) {
      outdatedDraftSnapshot.value = data.resourceSnapshot;
    }
  } catch (err) {
    console.warn(err);
  }
}

watch(
  () => store.showRightDrawer,
  (drawerOpen) => {
    if (drawerOpen) {
      getSnapshots();
    } else {
      store.selectedSnapshot = null;
      history.replaceState({}, null, route.path);
    }
  },
);

watch(selected, (newVal) => {
  if (newVal.length > 0) {
    store.selectedSnapshot = newVal[0];
    history.replaceState({}, null, route.path + "?snapshotId=" + encodeURIComponent(selected.value[0].snapshot));
  }
});

const columns = [
  { name: "snapshotCreatedOn", label: "Created On", align: "left", field: "snapshotCreatedOn", sortable: true },
];
</script>
