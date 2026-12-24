<template>
  <div role="status">
    <!-- While waiting for autosave, only show a warning if the draft is outdated. -->
    <Transition
      v-if="status !== 'waiting'"
      name="autosave"
    >
      <div
        v-if="status !== 'idle'"
        class="row items-center no-wrap q-ml-md text-caption"
      >
        <q-spinner
          v-if="status === 'saving'"
          class="q-mr-sm"
          color="primary"
          size="20px"
          aria-hidden="true"
        />
        <q-icon
          v-else
          class="q-mr-sm"
          :name="status === 'saved' ? 'check_circle' : 'warning'"
          :color="iconColors[status]"
          size="20px"
          aria-hidden="true"
        />
        {{ captions[status] }}
      </div>
    </Transition>
  </div>
</template>

<script setup lang="ts">
import type { AutosaveStatus } from "@/services/formUtils";

defineProps<{ status: AutosaveStatus }>();

const captions = {
  saving: "Autosaving to Revision Draft",
  saved: "Saved to Revision Draft",
  failed: "Autosave failed",
  outdated: "Revision Draft not saved off latest snapshot",
};

const iconColors = {
  saved: "positive",
  failed: "negative",
  outdated: "warning",
};
</script>

<style scoped>
@media (prefers-reduced-motion: no-preference) {
  .autosave-leave-active {
    transition: opacity 200ms ease-out;
  }

  .autosave-leave-to {
    opacity: 0;
  }
}
</style>
