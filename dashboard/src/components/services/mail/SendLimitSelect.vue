<script setup lang="ts">
import { Select } from 'frappe-ui'
import { computed } from 'vue'
import { __ } from '@/lib/translate'

interface Props {
	/** The daily send limits an account of the tenant can take, in recipients. */
	limits: number[]
	label?: string
	description?: string
	disabled?: boolean
}

const props = defineProps<Props>()
const limit = defineModel<number | null>({ required: true })

const options = computed(() =>
	props.limits.map((value) => ({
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
