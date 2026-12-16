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
			{
				label: filter.allLabel || __('All {0}', [filter.label.toLowerCase()]),
				value: '',
				count: filter.allCount,
			},
			...filter.options,
		]"
		@update:model-value="$emit('change', filter.key, $event)"
	>
		<template #item-suffix="{ item }">
			<span v-if="item.count !== undefined" class="text-sm text-ink-gray-5">
				{{ item.count }}
			</span>
		</template>
		<template
			v-if="filter.allCount !== undefined"
			#suffix="{ selectedOption, open }"
		>
			<span class="text-sm text-ink-gray-5">{{ selectedOption?.count }}</span>
			<span
				:class="[
					'lucide-chevron-down size-4 shrink-0 text-ink-gray-4 transition-transform',
					open && 'rotate-180',
				]"
				aria-hidden="true"
			/>
		</template>
	</Combobox>

	<slot />
</template>
