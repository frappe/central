<script setup lang="ts">
import { Button, ErrorMessage } from 'frappe-ui'
import { computed, ref, watch } from 'vue'
import ConfirmDialog from '@/components/common/ConfirmDialog.vue'
import SettingsSection from '@/components/common/SettingsSection.vue'
import UsageCard from '@/components/common/UsageCard.vue'
import MailClientSettings from '@/components/services/mail/MailClientSettings.vue'
import SendLimitSelect from '@/components/services/mail/SendLimitSelect.vue'
import { mailRegionLabel, useMail } from '@/composables/useMail'
import { canSetSendLimits } from '@/composables/useMailTenant'
import { formatBytes } from '@/lib/bytes'
import { getErrorMessage, successToast } from '@/lib/feedback'
import { __ } from '@/lib/translate'
import type { MailTenant, MailTenantProfile } from '@/types/mail'

interface Props {
	tenant: MailTenant
	profile?: MailTenantProfile | null
	canManage: boolean
	setDefaultSendLimit: (limit: number) => Promise<void>
}

const props = defineProps<Props>()

const { disableMail } = useMail()

const BYTES_IN_GB = 1024 ** 3

const percentOf = (used: number, limit: number | null): number | null =>
	limit ? Math.min(Math.round((used / limit) * 100), 100) : null

const meters = computed(() => {
	const usage = props.profile?.usage
	const limits = props.profile?.limits
	if (!usage || !limits) return []

	const usedBytes = usage.used_disk_bytes ?? 0
	const diskBytes = limits.max_disk_gb ? limits.max_disk_gb * BYTES_IN_GB : null

	return [
		{
			label: __('Domains'),
			icon: 'lucide-globe',
			used: usage.domains.toLocaleString(),
			limit: (limits.max_domains || null)?.toLocaleString(),
			percent: percentOf(usage.domains, limits.max_domains),
		},
		{
			label: __('Accounts'),
			icon: 'lucide-users',
			used: usage.accounts.toLocaleString(),
			limit: (limits.max_accounts || null)?.toLocaleString(),
			percent: percentOf(usage.accounts, limits.max_accounts),
		},
		{
			label: __('Storage'),
			icon: 'lucide-hard-drive',
			used: formatBytes(usedBytes),
			limit: diskBytes ? formatBytes(diskBytes) : null,
			percent: percentOf(usedBytes, diskBytes),
		},
	]
})

const limits = computed(() => props.profile?.limits)
const canSetSendLimit = computed(() => canSetSendLimits(limits.value))

const defaultSendLimit = ref<number | null>(null)
watch(
	() => limits.value?.default_daily_send_limit,
	(limit) => (defaultSendLimit.value = limit ?? null),
	{ immediate: true },
)

const savingSendLimit = ref(false)
const sendLimitError = ref('')

const saveDefaultSendLimit = async (): Promise<void> => {
	if (defaultSendLimit.value === null) return

	savingSendLimit.value = true
	sendLimitError.value = ''
	try {
		await props.setDefaultSendLimit(defaultSendLimit.value)
		successToast(__('Default send limit saved'))
	} catch (e) {
		sendLimitError.value = getErrorMessage(e, __('Try again in a moment.'))
	} finally {
		savingSendLimit.value = false
	}
}

const regionName = computed(() => mailRegionLabel(props.tenant.mail_region))

const turnOffTarget = ref<MailTenant | null>(null)
const busy = ref(false)
const actionError = ref('')

const turnOff = async (target: MailTenant): Promise<void> => {
	busy.value = true
	actionError.value = ''
	try {
		await disableMail(target)
		turnOffTarget.value = null
	} catch (e) {
		actionError.value = getErrorMessage(e, __("Mail couldn't be turned off."))
	} finally {
		busy.value = false
	}
}
</script>

<template>
	<div class="divide-y divide-outline-gray-1">
		<SettingsSection
			v-if="tenant.mail_hostname"
			:title="__('Mail client settings')"
			:help="__('IMAP, SMTP and JMAP servers')"
			:description="__('Every account in this region uses these servers. Sign in with the address of the account and one of its app passwords.')"
		>
			<MailClientSettings
				:hostname="tenant.mail_hostname"
				:jmap-url="tenant.jmap_url"
			/>
		</SettingsSection>

		<SettingsSection
			v-if="meters.length"
			:title="__('Usage')"
			:help="__('Usage and limits in this region')"
			:description="__('What this region holds now, and the most it can hold.')"
		>
			<div class="grid gap-3 md:grid-cols-3 md:gap-4">
				<UsageCard v-for="meter in meters" :key="meter.label" v-bind="meter" />
			</div>
		</SettingsSection>

		<SettingsSection
			v-if="canSetSendLimit"
			:title="__('Default send limit')"
			:help="__('Recipients in one day, for a new account')"
			:description="__('The most recipients a new account can send to in one day. The accounts you have keep their limit. Change the limit of one account in its settings.')"
		>
			<form
				class="flex items-start gap-2"
				@submit.prevent="saveDefaultSendLimit"
			>
				<div class="min-w-0">
					<SendLimitSelect
						v-model="defaultSendLimit"
						:limits="limits!.send_limits"
						:aria-label="__('Default send limit')"
						:disabled="!canManage || savingSendLimit"
					/>
					<ErrorMessage
						v-if="sendLimitError"
						class="mt-2"
						:message="sendLimitError"
					/>
				</div>
				<Button
					v-if="canManage"
					type="submit"
					:label="__('Save')"
					:loading="savingSendLimit"
					:disabled="defaultSendLimit === limits!.default_daily_send_limit"
				/>
			</form>
		</SettingsSection>

		<SettingsSection
			v-if="canManage"
			:title="__('Turn off mail')"
			:description="__('Closes mail in {0} for good. Delete the domains in this region first.', [regionName])"
		>
			<template #actions>
				<Button
					theme="red"
					:label="__('Turn off mail')"
					@click="turnOffTarget = tenant"
				/>
			</template>
		</SettingsSection>

		<ConfirmDialog
			v-model:target="turnOffTarget"
			:title="__('Turn off mail')"
			:confirm-label="__('Turn off mail')"
			theme="red"
			size="md"
			:confirm-text="regionName"
			:loading="busy"
			:error="actionError"
			@confirm="turnOff"
			@after-leave="actionError = ''"
		>
			<p class="text-p-base text-ink-gray-7">
				{{ __('Turn off mail in {0}? This cannot be undone. Mail turned on again in this region starts empty.', [regionName]) }}
			</p>
		</ConfirmDialog>
	</div>
</template>
