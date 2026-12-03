<script setup lang="ts">
import { Alert, Button, Dialog, TextInput } from 'frappe-ui'
import { computed, ref } from 'vue'
import MailAddressField from '@/components/services/mail/MailAddressField.vue'
import type { NewMailAccount } from '@/composables/useMailAccounts'
import { freeDiskGb } from '@/composables/useMailTenant'
import { getErrorMessage } from '@/lib/feedback'
import { __ } from '@/lib/translate'
import type { MailAccount, MailTenantProfile } from '@/types/mail'

interface Props {
	/** The active domains an account can be created on. */
	domains: string[]
	/** The tenant as Mailroom holds it, once it has loaded. */
	profile?: MailTenantProfile | null
	create: (account: NewMailAccount) => Promise<MailAccount>
}

const props = defineProps<Props>()
const open = defineModel<boolean>({ required: true })
const emit = defineEmits<{ created: [email: string] }>()

const address = ref('')
const displayName = ref('')
const creating = ref(false)
const error = ref('')

// Accounts that share their storage each need a limit, and a new account takes the default.
const needsDefaultQuota = computed(
	() =>
		freeDiskGb(props.profile) !== null &&
		!props.profile?.limits.default_disk_quota_gb,
)

const reset = (): void => {
	address.value = ''
	displayName.value = ''
	error.value = ''
}

const create = async (): Promise<void> => {
	if (creating.value || needsDefaultQuota.value) return

	creating.value = true
	error.value = ''
	try {
		const account = await props.create({
			email: address.value.toLowerCase(),
			display_name: displayName.value.trim() || undefined,
		})
		emit('created', account.email)
		open.value = false
	} catch (e) {
		error.value = getErrorMessage(e, __("The account couldn't be created."))
	} finally {
		creating.value = false
	}
}

const errorTitle = __("Couldn't create the account")
</script>

<template>
	<Dialog
		v-model="open"
		:title="__('Create account')"
		size="lg"
		:dismissible="!creating"
		:show-close-button="!creating"
		@after-leave="reset"
	>
		<form class="space-y-5" @submit.prevent="create">
			<Alert
				v-if="error"
				theme="red"
				:title="errorTitle"
				:description="error"
			/>

			<Alert
				v-else-if="needsDefaultQuota"
				theme="amber"
				:title="__('Set a default storage limit first')"
				:description="__('The accounts of this region share their storage, so each account needs a storage limit. Set the limit that new accounts start with on the Settings tab.')"
			/>

			<MailAddressField
				v-model="address"
				:domains="domains"
				:label="__('Address')"
				:placeholder="__('jane')"
				:disabled="creating"
			/>

			<TextInput
				v-model="displayName"
				:label="__('Name')"
				:placeholder="__('Jane Doe')"
				autocomplete="off"
				:disabled="creating"
			/>

			<div class="flex justify-end gap-2">
				<Button
					:label="__('Cancel')"
					:disabled="creating"
					@click="open = false"
				/>
				<Button
					type="submit"
					variant="solid"
					:label="__('Create account')"
					:loading="creating"
					:disabled="needsDefaultQuota"
				/>
			</div>
		</form>
	</Dialog>
</template>
