<script setup lang="ts">
import { Badge, Button, Skeleton } from 'frappe-ui'
import { computed, ref } from 'vue'
import { useRouter } from 'vue-router'
import EmptyState from '@/components/common/EmptyState.vue'
import AccountAliases from '@/components/services/mail/AccountAliases.vue'
import AccountCredentials from '@/components/services/mail/AccountCredentials.vue'
import AccountSettings from '@/components/services/mail/AccountSettings.vue'
import CredentialSecretDialog from '@/components/services/mail/CredentialSecretDialog.vue'
import MailDetailHeader from '@/components/services/mail/MailDetailHeader.vue'
import { useBreadcrumbs } from '@/composables/useBreadcrumbs'
import { mailRegionLabel } from '@/composables/useMail'
import { useMailAccount } from '@/composables/useMailAccounts'
import { isActiveDomain, useMailDomains } from '@/composables/useMailDomains'
import { useMailTenant } from '@/composables/useMailTenant'
import { formatBytes } from '@/lib/bytes'
import { getErrorMessage } from '@/lib/feedback'
import { __ } from '@/lib/translate'
import type { MailTenant, MintedMailCredential } from '@/types/mail'

interface Props {
	tenant: MailTenant
	/** The account's address. The parent keys this component by it. */
	email: string
	canManage: boolean
}

const props = defineProps<Props>()

const router = useRouter()
const mailRoute = {
	path: '/mail',
	query: { region: props.tenant.mail_region, tab: 'accounts' },
}
useBreadcrumbs().setBreadcrumbs([
	{ label: __('Mail'), route: mailRoute },
	{ label: props.email },
])

const {
	account,
	loading,
	error,
	reload,
	credentials,
	credentialsLoading,
	credentialsError,
	reloadCredentials,
	updateAccount,
	deleteAccount,
	addAlias,
	removeAlias,
	createCredential,
	revokeCredential,
} = useMailAccount(props.tenant.name, props.email)
const { profile } = useMailTenant(props.tenant.name)
const { domains } = useMailDomains(props.tenant.name)

// An alias goes on a domain that takes mail. The account's own domain comes first.
const aliasDomains = computed(() => {
	const own = account.value?.domain
	const active = domains.value.filter(isActiveDomain).map((item) => item.domain)

	return [...new Set(own ? [own, ...active] : active)]
})

const facts = computed(() => {
	const current = account.value
	if (!current) return []

	const used = formatBytes(current.used_disk_bytes ?? 0)
	const sent = (current.send_usage?.day ?? 0).toLocaleString()

	return [
		...(current.display_name
			? [{ icon: 'lucide-user', label: current.display_name }]
			: []),
		{
			icon: 'lucide-map-pin',
			label: mailRegionLabel(props.tenant.mail_region),
		},
		{
			icon: 'lucide-hard-drive',
			label: current.disk_quota_gb
				? __('{0} of {1} GB', [used, current.disk_quota_gb])
				: used,
		},
		{
			icon: 'lucide-send',
			label: current.daily_send_limit
				? __('{0} of {1} sent today', [
						sent,
						current.daily_send_limit.toLocaleString(),
					])
				: __('{0} sent today', [sent]),
		},
		...(current.disable_receiving
			? [{ icon: 'lucide-mail-x', label: __('Send only') }]
			: []),
	]
})

// A new credential's secret, shown once.
const minted = ref<MintedMailCredential | null>(null)
</script>

<template>
	<div v-if="loading" class="space-y-3" aria-busy="true">
		<Skeleton class="h-20 rounded-6" />
		<Skeleton class="h-64 rounded-6" />
	</div>

	<EmptyState
		v-else-if="!account"
		icon="lucide-user"
		:title="__('Account couldn\'t load')"
		:description="getErrorMessage(error, __('It may have been deleted, or it belongs to another team.'))"
	>
		<template #action>
			<div class="flex gap-2">
				<Button :label="__('Back to Mail')" :route="mailRoute" />
				<Button :label="__('Retry')" @click="reload" />
			</div>
		</template>
	</EmptyState>

	<template v-else>
		<MailDetailHeader icon="lucide-user" :title="account.email" :facts="facts">
			<Badge
				size="lg"
				:theme="account.enabled ? 'green' : 'gray'"
				:label="account.enabled ? __('Active') : __('Disabled')"
			/>
		</MailDetailHeader>

		<div class="divide-y divide-outline-gray-1">
			<AccountCredentials
				:credentials="credentials"
				:loading="credentialsLoading"
				:error="credentialsError"
				:can-manage="canManage"
				:create="createCredential"
				:revoke="revokeCredential"
				@retry="reloadCredentials"
				@minted="minted = $event"
			/>

			<AccountAliases
				:account="account"
				:domains="aliasDomains"
				:can-manage="canManage"
				:add="addAlias"
				:remove="removeAlias"
			/>

			<AccountSettings
				:account="account"
				:profile="profile"
				:can-manage="canManage"
				:update="updateAccount"
				:remove="deleteAccount"
				@deleted="router.push(mailRoute)"
			/>
		</div>

		<CredentialSecretDialog
			v-model="minted"
			:hostname="tenant.mail_hostname"
			:jmap-url="tenant.jmap_url"
		/>
	</template>
</template>
