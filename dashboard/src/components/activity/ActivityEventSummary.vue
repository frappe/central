<script setup lang="ts">
import { computed } from 'vue'
import {
	formatDetailValue,
	getEventServerLabel,
	getSummaryDetails,
} from '@/lib/activity'
import { __ } from '@/lib/translate'
import type { ActivityEvent } from '@/types/activity'

interface Props {
	event: ActivityEvent
	withServer?: boolean
}

const props = withDefaults(defineProps<Props>(), { withServer: false })

const change = computed(() => {
	const [first, ...rest] = getSummaryDetails(props.event).filter(
		(detail) => props.withServer || detail.to !== props.event.server?.label,
	)

	return { first, more: rest.length }
})
const serverLabel = computed(() =>
	props.withServer ? getEventServerLabel(props.event) : '',
)

const formatValue = (label: string, value: string | null) =>
	value ? formatDetailValue(label, value) : ''
</script>

<template>
	<span
		v-if="event.error"
		class="truncate text-sm text-ink-red-6"
		:title="event.error"
	>
		{{ event.error }}
	</span>

	<span
		v-else-if="change.first"
		class="flex min-w-0 items-center gap-1.5 text-sm tabular-nums"
	>
		<span class="shrink-0 text-ink-gray-6">{{ change.first.label }}</span>
		<template v-if="change.first.from && change.first.to">
			<span class="min-w-0 truncate text-ink-gray-6">
				{{ formatValue(change.first.label, change.first.from) }}
			</span>
			<span
				class="lucide-arrow-right size-3.5 shrink-0 text-ink-gray-4"
				role="img"
				:aria-label="__('changed to')"
			/>
		</template>
		<span
			v-if="change.first.to || change.first.from"
			class="min-w-0 truncate text-ink-gray-8"
		>
			{{ formatValue(change.first.label, change.first.to ?? change.first.from) }}
		</span>
		<span v-else class="shrink-0 text-ink-gray-6">{{ __('changed') }}</span>
		<span v-if="change.more" class="shrink-0 text-ink-gray-6">
			+{{ change.more }}
		</span>
	</span>

	<span v-else-if="serverLabel" class="flex min-w-0 gap-1.5 text-sm">
		<span class="shrink-0 text-ink-gray-6">{{ __('Server') }}</span>
		<span class="min-w-0 truncate text-ink-gray-8">{{ serverLabel }}</span>
	</span>
</template>
