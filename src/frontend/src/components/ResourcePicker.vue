<template>
  <q-select
    :options="options"
    :model-value="modelValue"
    outlined
    dense
    use-input
    :multiple="multiple"
    map-options
    option-label="name"
    option-value="id"
    input-debounce="300"
    :placeholder="insideLabel && !hasSelection ? insideLabel : undefined"
    :aria-label="insideLabel || undefined"
    v-bind="$attrs"
    @update:model-value="(val) => $emit('update:model-value', val)"
  >
    <template
      v-if="label && !insideLabel"
      #before
    >
      <div class="field-label">{{ label }}</div>
    </template>
    <template
      v-if="multiple"
      #selected-item="scope"
    >
      <ResourceBadge
        :resource="scope.opt"
        :resourceType="resourceType"
        :removable="!$attrs.disable"
        :clickable="false"
        :stacked="stackedBadges"
        @remove="scope.removeAtIndex(scope.index)"
        @sync="$emit('sync', scope.opt, scope.index)"
      />
    </template>
    <template
      v-else
      #selected
    >
      <ResourceBadge
        v-if="modelValue && typeof modelValue === 'object'"
        :resource="modelValue"
        :resourceType="resourceType"
        :removable="false"
        :clickable="false"
        @sync="$emit('sync', modelValue)"
      />
    </template>
    <template #option="scope">
      <q-item
        v-bind="scope.itemProps"
        :active="scope.selected"
        :active-class="darkMode ? 'bg-blue-grey-9 text-white' : 'bg-blue-grey-1'"
      >
        <q-item-section avatar>
          <q-icon
            :name="styles.icon"
            :color="styles.color"
          />
        </q-item-section>
        <q-item-section>
          <q-item-label>{{ scope.opt.name }}</q-item-label>
          <q-item-label
            v-if="scope.opt.description && scope.opt.description !== scope.opt.name"
            caption
          >
            {{ scope.opt.description }}
          </q-item-label>
          <slot
            name="option-extra"
            :opt="scope.opt"
          />
        </q-item-section>
      </q-item>
    </template>
    <template #hint>
      <slot name="hint" />
    </template>
  </q-select>
</template>

<script setup>
import ResourceBadge from "@/components/ResourceBadge.vue";
import { computed, inject } from "vue";
import { getResourceStyle } from "@/services/resourceStyles";

const darkMode = inject("darkMode");

const styles = computed(() => {
  return getResourceStyle(props.resourceType, darkMode.value);
});

const props = defineProps({
  modelValue: {
    // Accept array for multi-select and object/null for single-select
    default: () => [],
  },
  options: {
    type: Array,
    default: () => [],
  },
  resourceType: {
    type: String,
  },
  label: {
    type: String,
  },
  multiple: {
    type: Boolean,
    default: true,
  },
  stackedBadges: {
    type: Boolean,
    default: false,
  },
  insideLabel: {
    type: String,
    default: "",
  },
});

const hasSelection = computed(() => {
  const { modelValue } = props;
  return Array.isArray(modelValue) ? modelValue.length > 0 : modelValue != null && modelValue !== "";
});

defineEmits(["update:model-value", "sync"]);
</script>

<style scoped>
:deep(.q-field__append) {
  margin-top: 3px;
}
</style>
