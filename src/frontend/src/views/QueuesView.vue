<template>
  <PageTitle
    title="Queues"
    resourceType="queue"
    subtitle="Manage Job execution for specific worker environments"
  />
  <TableComponent
    ref="tableRef"
    v-model:selected="selected"
    v-model:showDrafts="showDrafts"
    v-model:showDeleted="showDeleted"
    :rows="rows"
    :columns="showDrafts ? draftColumns : columns"
    title="Queues"
    :showToggleDraft="true"
    :loading="isLoading"
    :showDeletedToggle="!showDrafts"
    @delete="showDeleteDialog = true"
    @open="openFormPage($event, 'queues')"
    @request="getData"
    @editTags="
      (row) => {
        editObjTags = row;
        showTagsDialog = true;
      }
    "
    @create="router.push('/queues/new')"
  >
    <template #body-cell-hasDraft="{ row }">
      <q-btn
        v-show="!row.deleted"
        round
        size="sm"
        :icon="row.hasDraft ? 'edit' : 'add'"
        :color="row.hasDraft ? 'primary' : 'grey-5'"
        :aria-label="row.hasDraft ? 'Edit Revision Draft' : 'Create Revision Draft'"
        @click.stop="openRevisionDraft(row)"
        @contextmenu.stop
      >
        <q-menu context-menu>
          <q-list dense>
            <q-item
              v-close-popup
              clickable
              @click="openRevisionDraft(row)"
            >
              <q-item-section>
                {{ row.hasDraft ? "Open Revision Draft" : "Create Revision Draft" }}
              </q-item-section>
            </q-item>
            <q-item
              v-close-popup
              clickable
              @click="openRevisionDraft(row, true)"
            >
              <q-item-section>Open in New Tab</q-item-section>
            </q-item>
          </q-list>
        </q-menu>
      </q-btn>
    </template>
  </TableComponent>

  <DeleteDialog
    v-model="showDeleteDialog"
    type="Queue"
    :name="selected.length ? selected[0].name : ''"
    @submit="deleteRow(!Object.hasOwn(selected[0], 'hasDraft'))"
  />
  <AssignTagsDialog
    v-model="showTagsDialog"
    :editObj="editObjTags"
    type="queues"
    @refreshTable="tableRef.refreshTable()"
  />
</template>

<script setup>
import { ref } from "vue";
import TableComponent from "@/components/TableComponent.vue";
import DeleteDialog from "@/dialogs/DeleteDialog.vue";
import AssignTagsDialog from "@/dialogs/AssignTagsDialog.vue";
import PageTitle from "@/components/PageTitle.vue";
import { useRoute, useRouter } from "vue-router";
import { useFormUtils } from "@/services/formUtils";
import { useTableUtils } from "@/services/useTableUtils";

const route = useRoute();
const router = useRouter();

const showTagsDialog = ref(false);

const columns = [
  { name: "id", label: "ID", align: "left", field: "id", sortable: false },
  { name: "name", label: "Name", align: "left", field: "name", sortable: true },
  { name: "description", label: "Description", align: "left", field: "description", sortable: true },
  { name: "hasDraft", label: "hasDraft", align: "left", field: "hasDraft", sortable: false },
  { name: "createdOn", label: "Created On", align: "left", field: "createdOn", sortable: true },
  { name: "lastModifiedOn", label: "Last Modified", align: "left", field: "lastModifiedOn", sortable: true },
  { name: "tags", label: "Tags", align: "left", field: "tags", sortable: false },
];

const draftColumns = [
  { name: "id", label: "ID", align: "left", field: "id", sortable: false },
  { name: "name", label: "Name", align: "left", field: "name", sortable: true },
  { name: "description", label: "Description", align: "left", field: "description", sortable: true },
  { name: "createdOn", label: "Created On", align: "left", field: "createdOn", sortable: true },
  { name: "lastModifiedOn", label: "Last Modified", align: "left", field: "lastModifiedOn", sortable: true },
];

const showDrafts = ref(route.query.tab === "drafts");

const { rows, isLoading, showDeleted, tableRef, selected, showDeleteDialog, getData, deleteRow } =
  useTableUtils("queues");
const { openFormPage } = useFormUtils(selected);

const editObjTags = ref({});

function openRevisionDraft(row, openTab = false) {
  const path = `/queues/${row.id}/revisionDraft${row.hasDraft ? "" : "/new"}`;

  if (openTab) {
    window.open(router.resolve(path).href, "_blank", "noopener,noreferrer");
  } else {
    router.push(path);
  }
}
</script>
