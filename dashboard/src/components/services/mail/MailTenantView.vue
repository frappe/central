<script setup lang="ts">
import { TabButtons } from 'frappe-ui'
import { computed, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import AddDomainDialog from '@/components/services/mail/AddDomainDialog.vue'
import MailAccounts from '@/components/services/mail/MailAccounts.vue'
import MailActivity from '@/components/services/mail/MailActivity.vue'
import MailDomains from '@/components/services/mail/MailDomains.vue'
import MailSettings from '@/components/services/mail/MailSettings.vue'
import MailSummary from '@/components/services/mail/MailSummary.vue'
import { useMailDomains } from '@/composables/useMailDomains'
import { useMailActivity, useMailTenant } from '@/composables/useMailTenant'
import { __ } from '@/lib/translate'
import type { MailTenant } from '@/types/mail'

interface Props {
	/** An active tenant. The parent keys this component by its name. */
	tenant: MailTenant
	canManage: boolean
}

const props = defineProps<Props>()

const route = useRoute()
const router = useRouter()

const { profile, profileLoading, profileError, reloadProfile, updateTenant } =
	useMailTenant(props.tenant.name)
const {
	tracked,
	days,
	totals,
	activityLoading,
	activityError,
	reloadActivity,
} = useMailActivity(props.tenant.name)
const {
	domains,
	loading: domainsLoading,
	error: domainsError,
	reload: reloadDomains,
	checkDomain,
	createDomain,
} = useMailDomains(props.tenant.name)

const TABS = [
	{
		label: __('Activity'),
		value: 'activity',
		glyph: 'lucide-chart-no-axes-column',
	},
	{ label: __('Domains'), value: 'domains', glyph: 'lucide-globe' },
	{ label: __('Accounts'), value: 'accounts', glyph: 'lucide-users' },
	{ label: __('Settings'), value: 'settings', glyph: 'lucide-settings' },
]
const tab = computed({
	get: () =>
		TABS.find((item) => item.value === route.query.tab)?.value ?? 'activity',
	set: (value: string) => {
		router.replace({
			query: { ...route.query, tab: value === 'activity' ? undefined : value },
		})
	},
})

const accounts = ref<InstanceType<typeof MailAccounts>>()
const addDomainOpen = ref(false)

const createAccount = (): void => {
	tab.value = 'accounts'
	accounts.value?.openCreate()
}

const openDomain = (domain: string): void => {
	router.push({
		name: 'MailDomain',
		params: { region: props.tenant.mail_region, domain },
	})
}
</script>

<template>
	<MailSummary
		:profile="profile"
		:loading="profileLoading || domainsLoading || activityLoading"
		:error="profileError"
		:tracked="tracked"
		:days="days"
		:totals="totals"
		:domains="domains"
		:can-manage="canManage"
		@retry="reloadProfile"
		@add-domain="addDomainOpen = true"
		@open-domain="openDomain"
		@create-account="createAccount"
	/>

	<TabButtons v-model="tab" :options="TABS" class="self-start">
		<template #prefix="{ button }">
			<span class="size-4" :class="button.glyph" aria-hidden="true" />
		</template>
	</TabButtons>

	<div v-show="tab === 'activity'" class="contents">
		<MailActivity
			:tracked="tracked"
			:days="days"
			:totals="totals"
			:loading="activityLoading"
			:error="activityError"
			@retry="reloadActivity"
		/>
	</div>
	<MailDomains
		v-show="tab === 'domains'"
		:domains="domains"
		:loading="domainsLoading"
		:error="domainsError"
		:can-manage="canManage"
		@retry="reloadDomains"
		@add="addDomainOpen = true"
		@open="openDomain"
	/>
	<div v-show="tab === 'accounts'" class="contents">
		<MailAccounts
			ref="accounts"
			:tenant="tenant"
			:domains="domains"
			:profile="profile"
			:can-manage="canManage"
			:active="tab === 'accounts'"
		/>
	</div>
	<MailSettings
		v-show="tab === 'settings'"
		:tenant="tenant"
		:profile="profile"
		:can-manage="canManage"
		:update="updateTenant"
	/>

	<AddDomainDialog
		v-model="addDomainOpen"
		:check="checkDomain"
		:create="createDomain"
		@created="openDomain"
	/>
</template>
