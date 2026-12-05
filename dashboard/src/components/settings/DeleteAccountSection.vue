<script setup lang="ts">
import { Alert, Button, SettingsRow } from 'frappe-ui'
import { computed, onMounted, ref, watch } from 'vue'
import DeleteAccountDialog from '@/components/settings/DeleteAccountDialog.vue'
import { useAccountDeletion } from '@/composables/useAccountDeletion'
import { useMyProfile } from '@/composables/useMyProfile'
import { getErrorMessage, successToast } from '@/lib/feedback'
import { formatDate } from '@/lib/format'
import { __ } from '@/lib/translate'

const { profile } = useMyProfile()
const email = computed(() => profile.value?.email ?? null)
const { request, saving, reload, deleteAccount, cancel } = useAccountDeletion()

const target = ref<string | null>(null)
const error = ref('')
watch(target, () => (error.value = ''))
onMounted(reload)

const description = computed(() => {
	if (!request.value) {
		return __(
			'Delete your account and your personal data. Teams you own are archived.',
		)
	}
	if (request.value.status === 'Pending Verification') {
		return __(
			'Confirm with the link we emailed you. Nothing is deleted until you do.',
		)
	}
	return __('Your account will be deleted on {0}.', [
		formatDate(request.value.delete_after),
	])
})

async function onDelete(): Promise<void> {
	try {
		await deleteAccount(email.value!)
		target.value = null
		successToast(__('Check your email to confirm'))
	} catch (e) {
		error.value = getErrorMessage(e, __("We couldn't start the deletion."))
	}
}

async function onCancel(): Promise<void> {
	error.value = ''
	try {
		await cancel()
		successToast(__('Account deletion cancelled'))
	} catch (e) {
		error.value = getErrorMessage(e, __("We couldn't cancel the deletion."))
	}
}
</script>

<template>
	<div class="border-t border-outline-gray-1">
		<Alert v-if="error && !target" class="mt-3" theme="red" :title="error" />
		<SettingsRow :title="__('Delete account')" :description="description">
			<Button
				v-if="request"
				:label="__('Cancel deletion')"
				:loading="saving"
				@click="onCancel"
			/>
			<Button
				v-else
				theme="red"
				:label="__('Delete')"
				:disabled="!email"
				@click="target = email"
			/>
		</SettingsRow>

		<DeleteAccountDialog
			v-model:target="target"
			:deleting="saving"
			:error="error"
			@delete="onDelete"
		/>
	</div>
</template>
