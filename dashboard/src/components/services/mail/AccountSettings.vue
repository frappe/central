<script setup lang="ts">
import { Button, ErrorMessage, TextInput } from 'frappe-ui'
import { computed, ref, watch } from 'vue'
import ConfirmDialog from '@/components/common/ConfirmDialog.vue'
import SettingsSection from '@/components/common/SettingsSection.vue'
import SendLimitSelect from '@/components/services/mail/SendLimitSelect.vue'
import type { MailAccountChanges } from '@/composables/useMailAccounts'
import { canSetSendLimits, freeDiskGb } from '@/composables/useMailTenant'
import { getErrorMessage, reportError, successToast } from '@/lib/feedback'
import { __ } from '@/lib/translate'
import type { MailAccount, MailTenantProfile } from '@/types/mail'

interface Props {
	account: MailAccount
	/** The tenant as Mailroom holds it, once it has loaded. */
	profile?: MailTenantProfile | null
	canManage: boolean
	update: (changes: MailAccountChanges) => Promise<void>
	remove: () => Promise<void>
}

const props = defineProps<Props>()
const emit = defineEmits<{ deleted: [] }>()

const displayName = ref('')
const quota = ref('')
const sendLimit = ref<number | null>(null)
watch(
	() => props.account,
	(account) => {
		displayName.value = account.display_name ?? ''
		quota.value = account.disk_quota_gb ? String(account.disk_quota_gb) : ''
		sendLimit.value = account.daily_send_limit
	},
	{ immediate: true },
)

const limits = computed(() => props.profile?.limits)
const canSetSendLimit = computed(() => canSetSendLimits(limits.value))

// The storage this account can have: what is free, and what it has now.
const maxQuota = computed(() => {
	const free = freeDiskGb(props.profile)
	return free === null ? null : free + (props.account.disk_quota_gb ?? 0)
})
const isSendLimitChanged = computed(
	() =>
		sendLimit.value !== null &&
		sendLimit.value !== props.account.daily_send_limit,
)

const isChanged = computed(
	() =>
		displayName.value.trim() !== (props.account.display_name ?? '') ||
		(Number(quota.value) || 0) !== (props.account.disk_quota_gb ?? 0) ||
		isSendLimitChanged.value,
)

const saving = ref(false)
const saveError = ref('')

const save = async (): Promise<void> => {
	saving.value = true
	saveError.value = ''
	try {
		// A limit of 0 lifts it.
		await props.update({
			display_name: displayName.value.trim(),
			disk_quota_gb: Number(quota.value) || 0,
			daily_send_limit: isSendLimitChanged.value ? sendLimit.value! : undefined,
		})
		successToast(__('Account saved'))
	} catch (e) {
		saveError.value = getErrorMessage(e, __('Try again in a moment.'))
	} finally {
		saving.value = false
	}
}

const enabling = ref(false)
const enable = async (): Promise<void> => {
	enabling.value = true
	try {
		await props.update({ enabled: true })
	} catch (e) {
		reportError(e, { title: __("Couldn't enable the account") })
	} finally {
		enabling.value = false
	}
}

const startingReceiving = ref(false)
const startReceiving = async (): Promise<void> => {
	startingReceiving.value = true
	try {
		await props.update({ disable_receiving: false })
	} catch (e) {
		reportError(e, { title: __("Couldn't turn on receiving") })
	} finally {
		startingReceiving.value = false
	}
}

const stopReceivingTarget = ref<MailAccount | null>(null)
const disableTarget = ref<MailAccount | null>(null)
const deleteTarget = ref<MailAccount | null>(null)
const busy = ref(false)
const actionError = ref('')

const disable = async (): Promise<void> => {
	busy.value = true
	actionError.value = ''
	try {
		await props.update({ enabled: false })
		disableTarget.value = null
	} catch (e) {
		actionError.value = getErrorMessage(
			e,
			__("The account couldn't be disabled."),
		)
	} finally {
		busy.value = false
	}
}

const stopReceiving = async (): Promise<void> => {
	busy.value = true
	actionError.value = ''
	try {
		await props.update({ disable_receiving: true })
		stopReceivingTarget.value = null
	} catch (e) {
		actionError.value = getErrorMessage(
			e,
			__("Receiving couldn't be turned off."),
		)
	} finally {
		busy.value = false
	}
}

const remove = async (): Promise<void> => {
	busy.value = true
	actionError.value = ''
	try {
		await props.remove()
		deleteTarget.value = null
		emit('deleted')
	} catch (e) {
		actionError.value = getErrorMessage(
			e,
			__("The account couldn't be deleted."),
		)
	} finally {
		busy.value = false
	}
}
</script>

<template>
	<SettingsSection
		:title="__('Details')"
		:description="__('The name of the account, the most mail it can store, and the most it can send in one day.')"
	>
		<form class="space-y-4" @submit.prevent="save">
			<div class="grid gap-4 md:grid-cols-2">
				<TextInput
					v-model="displayName"
					:label="__('Name')"
					autocomplete="off"
					:disabled="!canManage || saving"
				/>
				<TextInput
					v-model="quota"
					type="number"
					:min="0"
					step="1"
					:label="__('Storage limit (GB)')"
					:required="maxQuota !== null"
					:description="maxQuota === null ? __('Leave empty for no limit.') : __('The account can have up to {0} GB.', [maxQuota.toLocaleString()])"
					:disabled="!canManage || saving"
				/>
				<SendLimitSelect
					v-if="canSetSendLimit"
					v-model="sendLimit"
					:limits="limits!.send_limits"
					:label="__('Daily send limit')"
					:description="__('The most recipients the account can send to in one day. A change applies at once. Mail sent earlier today does not count toward the new limit.')"
					:disabled="!canManage || saving"
				/>
			</div>
			<ErrorMessage v-if="saveError" :message="saveError" />
			<Button
				v-if="canManage"
				type="submit"
				:label="__('Save')"
				:loading="saving"
				:disabled="!isChanged"
			/>
		</form>
	</SettingsSection>

	<template v-if="canManage">
		<SettingsSection
			v-if="account.disable_receiving"
			:title="__('Receive mail')"
			:description="__('This account is send only. Mail that is sent to it bounces. Turn on receiving to deliver that mail to the account.')"
		>
			<template #actions>
				<Button
					:label="__('Turn on receiving')"
					:loading="startingReceiving"
					@click="startReceiving"
				/>
			</template>
		</SettingsSection>

		<SettingsSection
			v-else
			:title="__('Make send only')"
			:description="__('A send-only account sends mail but does not receive it. Mail that is sent to it bounces.')"
		>
			<template #actions>
				<Button
					:label="__('Make send only')"
					@click="stopReceivingTarget = account"
				/>
			</template>
		</SettingsSection>

		<SettingsSection
			v-if="account.enabled"
			:title="__('Disable account')"
			:description="
				account.disable_receiving
					? __('A disabled account cannot sign in. Its mail is kept.')
					: __('A disabled account cannot sign in. Mail sent to it is still delivered, and its mail is kept.')
			"
		>
			<template #actions>
				<Button
					:label="__('Disable account')"
					@click="disableTarget = account"
				/>
			</template>
		</SettingsSection>

		<SettingsSection
			v-else
			:title="__('Enable account')"
			:description="__('Lets the account sign in again with its app passwords and API keys.')"
		>
			<template #actions>
				<Button
					:label="__('Enable account')"
					:loading="enabling"
					@click="enable"
				/>
			</template>
		</SettingsSection>

		<SettingsSection
			:title="__('Delete account')"
			:description="__('Permanently deletes the account, its mail and its credentials.')"
		>
			<template #actions>
				<Button
					theme="red"
					:label="__('Delete account')"
					@click="deleteTarget = account"
				/>
			</template>
		</SettingsSection>
	</template>

	<ConfirmDialog
		v-model:target="stopReceivingTarget"
		:title="__('Make send only')"
		:confirm-label="__('Make send only')"
		size="md"
		:loading="busy"
		:error="actionError"
		@confirm="stopReceiving"
		@after-leave="actionError = ''"
	>
		<p class="text-p-base text-ink-gray-7">
			{{ __('Make {0} send only? Mail that is sent to it bounces until you turn on receiving again. The mail that it has is kept.', [account.email]) }}
		</p>
	</ConfirmDialog>

	<ConfirmDialog
		v-model:target="disableTarget"
		:title="__('Disable account')"
		:confirm-label="__('Disable account')"
		size="md"
		:loading="busy"
		:error="actionError"
		@confirm="disable"
		@after-leave="actionError = ''"
	>
		<p class="text-p-base text-ink-gray-7">
			{{ __('Disable {0}? Its mail clients and apps are signed out until you enable it again.', [account.email]) }}
		</p>
	</ConfirmDialog>

	<ConfirmDialog
		v-model:target="deleteTarget"
		:title="__('Delete account')"
		:confirm-label="__('Delete account')"
		theme="red"
		size="md"
		:confirm-text="account.email"
		:loading="busy"
		:error="actionError"
		@confirm="remove"
		@after-leave="actionError = ''"
	>
		<p class="text-p-base text-ink-gray-7">
			{{ __('Delete {0}? All its mail is deleted. This cannot be undone.', [account.email]) }}
		</p>
	</ConfirmDialog>
</template>
