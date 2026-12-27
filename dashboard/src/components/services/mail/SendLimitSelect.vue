<script setup lang="ts">
import { Select } from 'frappe-ui'
import { computed } from 'vue'
import { __ } from '@/lib/translate'

interface Props {
	/** The daily send limits the team can select, in recipients. */
	limits: number[]
	label?: string
	description?: string
	disabled?: boolean
}

const props = defineProps<Props>()
const limit = defineModel<number | null>({ required: true })

// An operator can set a limit above the ones the team can select. It stays visible until it is changed.
const values = computed(() =>
	limit.value === null || props.limits.includes(limit.value)
		? props.limits
		: [...props.limits, limit.value].sort((a, b) => a - b),
)

const options = computed(() =>
	values.value.map((value) => ({
		label: __('{0} a day', [value.toLocaleString()]),
		value: String(value),
	})),
)

// Select holds a string.
const picked = computed({
	get: () => (limit.value === null ? '' : String(limit.value)),
	set: (value: string) => (limit.value = Number(value)),
})
</script>

<template>
	<Select
		v-model="picked"
		:options="options"
		:label="label"
		:description="description"
		side="bottom"
		:disabled="disabled"
	/>
</template>
