<script setup lang="ts">
import { Badge, Button } from 'frappe-ui'
import { computed } from 'vue'
import { ListView, type ListViewColumn } from '@/components/common/list-view'
import { isActiveDomain } from '@/composables/useMailDomains'
import { timeAgo } from '@/lib/datetime'
import { getErrorMessage } from '@/lib/feedback'
import { __ } from '@/lib/translate'
import type { MailDomain } from '@/types/mail'

interface Props {
	domains: MailDomain[]
	loading: boolean
	error?: unknown
	canManage: boolean
}

const props = defineProps<Props>()

const emit = defineEmits<{
	retry: []
	add: []
	open: [domain: string]
}>()

const columns = computed<ListViewColumn<MailDomain>[]>(() => [
	{
		key: 'domain',
		label: __('Domain'),
		width: 'minmax(0,2fr)',
		sortable: true,
	},
	{ key: 'status', label: __('Status'), value: statusLabel, width: '10rem' },
	{
		key: 'created_at',
		label: __('Added'),
		width: '10rem',
		sortable: true,
		class: 'max-md:hidden',
	},
])

function statusLabel(domain: MailDomain): string {
	if (!domain.enabled) return __('Disabled')
	return domain.is_verified ? __('Active') : __('Waiting for DNS')
}

function statusTheme(domain: MailDomain): 'green' | 'amber' | 'gray' {
	if (!domain.enabled) return 'gray'
	return isActiveDomain(domain) ? 'green' : 'amber'
}

const emptyState = computed(() => ({
	title: __('No domains yet'),
	description: props.canManage
		? __(
				'Add a domain you own. You prove that you own it, then publish its DNS records.',
			)
		: __(
				'Ask a team admin to add a domain or grant you permission to manage mail.',
			),
}))
</script>

<template>
	<ListView
		:rows="domains"
		:columns="columns"
		:row-key="(domain) => domain.domain"
		:loading="loading"
		:error="error ? getErrorMessage(error, __('Try again in a moment.')) : null"
		:searchable="domains.length > 5"
		:search-placeholder="__('Search domains')"
		:item-label="__('domain')"
		:empty-state="emptyState"
		min-width="480px"
		@retry="emit('retry')"
		@row-click="emit('open', $event.domain)"
	>
		<template v-if="canManage && domains.length" #toolbar>
			<Button
				variant="solid"
				icon-left="lucide-plus"
				:label="__('Add domain')"
				@click="emit('add')"
			/>
		</template>

		<template #status="{ row }">
			<Badge :theme="statusTheme(row)" :label="statusLabel(row)" />
		</template>

		<template #created_at="{ row }">
			<span class="truncate">{{ timeAgo(row.created_at) }}</span>
		</template>

		<template v-if="canManage" #empty-action>
			<Button
				variant="solid"
				icon-left="lucide-plus"
				:label="__('Add domain')"
				@click="emit('add')"
			/>
		</template>
	</ListView>
</template>
