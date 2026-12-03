<script setup lang="ts">
import { Button, ErrorMessage, TextInput } from 'frappe-ui'
import { computed, ref, watch } from 'vue'
import ConfirmDialog from '@/components/common/ConfirmDialog.vue'
import SettingsSection from '@/components/common/SettingsSection.vue'
import type { MailAccountChanges } from '@/composables/useMailAccounts'
import { getErrorMessage, reportError, successToast } from '@/lib/feedback'
import { __ } from '@/lib/translate'
import type { MailAccount } from '@/types/mail'

interface Props {
	account: MailAccount
	canManage: boolean
	update: (changes: MailAccountChanges) => Promise<void>
	remove: () => Promise<void>
}

const props = defineProps<Props>()
const emit = defineEmits<{ deleted: [] }>()

const displayName = ref('')
const quota = ref('')
watch(
	() => props.account,
	(account) => {
		displayName.value = account.display_name ?? ''
		quota.value = account.disk_quota_gb ? String(account.disk_quota_gb) : ''
	},
	{ immediate: true },
)

const isChanged = computed(
	() =>
		displayName.value.trim() !== (props.account.display_name ?? '') ||
		(Number(quota.value) || 0) !== (props.account.disk_quota_gb ?? 0),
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
		:description="__('The name on mail from this account, and the most mail it can store.')"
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
					:description="__('Leave empty for no limit.')"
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
			v-if="account.enabled"
			:title="__('Disable account')"
			:description="__('A disabled account cannot sign in. Mail sent to it is still delivered, and its mail is kept.')"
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
