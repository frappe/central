<script setup lang="ts">
import { computed } from 'vue'
import CopyableValue from '@/components/common/CopyableValue.vue'
import { __ } from '@/lib/translate'

interface Props {
	/** The host of the region's mail server. */
	hostname: string
	jmapUrl?: string | null
	/** The address a mail client signs in as. Leave out to show the servers alone. */
	username?: string
}

const props = defineProps<Props>()

const rows = computed(() => [
	...(props.username
		? [
				{
					label: __('Username'),
					value: props.username,
					note: '',
				},
			]
		: []),
	{
		label: __('Incoming mail (IMAP)'),
		value: props.hostname,
		note: __('Port 993, SSL/TLS'),
	},
	{
		label: __('Outgoing mail (SMTP)'),
		value: props.hostname,
		note: __('Port 465, SSL/TLS. Or port 587, STARTTLS'),
	},
	...(props.jmapUrl
		? [{ label: __('JMAP'), value: props.jmapUrl, note: '' }]
		: []),
])
</script>

<template>
	<dl class="space-y-2">
		<div
			v-for="row in rows"
			:key="row.label"
			class="flex flex-col gap-x-3 sm:flex-row sm:items-baseline"
		>
			<dt class="w-44 shrink-0 text-sm text-ink-gray-5">{{ row.label }}</dt>
			<dd class="flex min-w-0 flex-wrap items-baseline gap-x-3">
				<CopyableValue :value="row.value" :label="row.label" />
				<span v-if="row.note" class="text-sm text-ink-gray-5">
					{{ row.note }}
				</span>
			</dd>
		</div>
	</dl>
</template>
