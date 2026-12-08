<script setup lang="ts">
import { Combobox } from 'frappe-ui'
import { __ } from '@/lib/translate'
import type { ListViewFilter } from './types'

interface ListViewFiltersProps {
	filters: ListViewFilter[]
	values: Record<string, string>
	/** Stacks the filters at full width, for the filters popover. */
	stacked?: boolean
}

defineProps<ListViewFiltersProps>()

defineEmits<{ change: [key: string, value: unknown] }>()
</script>

<template>
	<Combobox
		v-for="filter in filters"
		:key="filter.key"
		trigger="button"
		side="bottom"
		align="start"
		:model-value="values[filter.key] || ''"
		:class="stacked ? 'w-full' : 'min-w-28 max-w-60'"
		:placeholder="__('Search…')"
		:options="[
			{ label: filter.allLabel || __('All {0}', [filter.label.toLowerCase()]), value: '' },
			...filter.options,
		]"
		@update:model-value="$emit('change', filter.key, $event)"
	/>

	<slot />
</template>
