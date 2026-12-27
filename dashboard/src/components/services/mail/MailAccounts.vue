<script setup lang="ts">
import { Badge, Button, Tooltip } from 'frappe-ui'
import { computed, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import {
	ListView,
	type ListViewColumn,
	type ListViewFilter,
} from '@/components/common/list-view'
import CreateAccountDialog from '@/components/services/mail/CreateAccountDialog.vue'
import { useMailAccounts } from '@/composables/useMailAccounts'
import { isActiveDomain } from '@/composables/useMailDomains'
import { formatBytes } from '@/lib/bytes'
import { getErrorMessage } from '@/lib/feedback'
import { __ } from '@/lib/translate'
import type {
	MailAccount,
	MailDomain,
	MailTenant,
	MailTenantProfile,
} from '@/types/mail'

interface Props {
	tenant: MailTenant
	domains: MailDomain[]
	/** The tenant as Mailroom holds it, once it has loaded. */
	profile?: MailTenantProfile | null
	canManage: boolean
	/** False while another tab is shown. The accounts load when it first turns true. */
	active: boolean
}

const props = defineProps<Props>()

const router = useRouter()
const { query, accounts, total, loading, error, reload, createAccount } =
	useMailAccounts(props.tenant.name)

watch(
	() => props.active,
	(isActive) => {
		if (isActive) reload()
	},
	{ immediate: true },
)

// An account can be created only on a domain that takes mail.
const activeDomains = computed(() =>
	props.domains.filter(isActiveDomain).map((domain) => domain.domain),
)

const columns = computed<ListViewColumn<MailAccount>[]>(() => [
	{ key: 'email', label: __('Address'), width: 'minmax(0,2fr)' },
	{ key: 'status', label: __('Status'), width: '7rem' },
	{
		key: 'storage',
		label: __('Storage'),
		width: '10rem',
		class: 'max-md:hidden',
	},
	{
		key: 'sent',
		label: __('Sent today'),
		width: '10rem',
		align: 'end',
		class: 'max-md:hidden',
	},
])

const filters = computed<ListViewFilter[]>(() =>
	props.domains.length > 1
		? [
				{
					key: 'domain',
					label: __('Domains'),
					allLabel: __('All domains'),
					options: props.domains.map(({ domain }) => ({
						label: domain,
						value: domain,
					})),
				},
			]
		: [],
)

const storage = (account: MailAccount): string => {
	const used = formatBytes(account.used_disk_bytes ?? 0)
	return account.disk_quota_gb
		? __('{0} of {1} GB', [used, account.disk_quota_gb])
		: used
}

const sent = (account: MailAccount): string => {
	const count = (account.send_usage?.day ?? 0).toLocaleString()
	return account.daily_send_limit
		? __('{0} of {1}', [count, account.daily_send_limit.toLocaleString()])
		: count
}

const emptyState = computed(() => ({
	title: __('No accounts yet'),
	description: activeDomains.value.length
		? __(
				'Create an account, then give it an app password for a mail client or an API key for an app.',
			)
		: __(
				'An account needs an active domain. Add a domain and publish its DNS records first.',
			),
}))

const createOpen = ref(false)
const canCreate = computed(
	() => props.canManage && activeDomains.value.length > 0,
)

const openAccount = (email: string): void => {
	router.push({
		name: 'MailAccount',
		params: { region: props.tenant.mail_region, email },
	})
}

defineExpose({
	openCreate: () => {
		createOpen.value = true
	},
})
</script>

<template>
	<ListView
		v-model:query="query"
		:rows="accounts"
		:columns="columns"
		:row-key="(account) => account.email"
		:loading="loading"
		:error="error ? getErrorMessage(error, __('Try again in a moment.')) : null"
		server-side
		:total-rows="total"
		:show-page-size="false"
		searchable
		:search-placeholder="__('Search accounts')"
		:filters="filters"
		:item-label="__('account')"
		:empty-state="emptyState"
		min-width="480px"
		@retry="reload"
		@row-click="openAccount($event.email)"
	>
		<template v-if="canManage" #toolbar>
			<Tooltip
				:text="
					canCreate ? '' : __('Add a domain and publish its DNS records first.')
				"
			>
				<Button
					variant="solid"
					icon-left="lucide-plus"
					:label="__('Create account')"
					:disabled="!canCreate"
					@click="createOpen = true"
				/>
			</Tooltip>
		</template>

		<template #email="{ row }">
			<span class="flex min-w-0 flex-col py-1.5">
				<span class="truncate text-base-medium text-ink-gray-9">
					{{ row.email }}
				</span>
				<span
					v-if="row.display_name || row.disable_receiving"
					class="truncate text-xs text-ink-gray-5"
				>
					{{ [row.display_name, row.disable_receiving ? __('Send only') : ''].filter(Boolean).join(' · ') }}
				</span>
			</span>
		</template>

		<template #status="{ row }">
			<Badge
				:theme="row.enabled ? 'green' : 'gray'"
				:label="row.enabled ? __('Active') : __('Disabled')"
			/>
		</template>

		<template #storage="{ row }">
			<span class="truncate tabular-nums">{{ storage(row) }}</span>
		</template>

		<template #sent="{ row }">
			<span class="tabular-nums">{{ sent(row) }}</span>
		</template>
	</ListView>

	<CreateAccountDialog
		v-model="createOpen"
		:domains="activeDomains"
		:profile="profile"
		:create="createAccount"
		@created="openAccount"
	/>
</template>
