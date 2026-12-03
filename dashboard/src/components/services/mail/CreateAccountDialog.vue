<script setup lang="ts">
import { Alert, Button, Dialog, Select, TextInput } from 'frappe-ui'
import { computed, ref } from 'vue'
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

const localPart = ref('')
const pickedDomain = ref('')
const displayName = ref('')
const creating = ref(false)
const error = ref('')

const domain = computed({
	get: () => pickedDomain.value || props.domains[0] || '',
	set: (value: string) => (pickedDomain.value = value),
})
const domainOptions = computed(() =>
	props.domains.map((name) => ({ label: `@${name}`, value: name })),
)

// Accounts that share their storage each need a limit, and a new account takes the default.
const needsDefaultQuota = computed(
	() =>
		freeDiskGb(props.profile) !== null &&
		!props.profile?.limits.default_disk_quota_gb,
)

const reset = (): void => {
	localPart.value = ''
	pickedDomain.value = ''
	displayName.value = ''
	error.value = ''
}

const create = async (): Promise<void> => {
	if (creating.value || needsDefaultQuota.value) return

	creating.value = true
	error.value = ''
	try {
		const account = await props.create({
			email: `${localPart.value.trim().toLowerCase()}@${domain.value}`,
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

			<div class="flex items-end gap-2">
				<TextInput
					v-model="localPart"
					class="min-w-0 flex-1"
					autofocus
					:label="__('Address')"
					:placeholder="__('jane')"
					required
					pattern="[A-Za-z0-9._\-]+"
					:title="__('Letters, digits, dots, hyphens and underscores.')"
					autocomplete="off"
					autocapitalize="off"
					spellcheck="false"
					:disabled="creating"
				/>
				<Select
					v-model="domain"
					class="w-fit max-w-[50%]"
					:options="domainOptions"
					:aria-label="__('Domain')"
					side="bottom"
					:disabled="creating"
				/>
			</div>

			<TextInput
				v-model="displayName"
				:label="__('Name')"
				:placeholder="__('Jane Doe')"
				:description="__('Shown as the sender of mail from this account.')"
				autocomplete="off"
				:disabled="creating"
			/>

			<p class="text-p-sm text-ink-gray-6">
				{{ __('The account starts with the default limits, and has no password. On its page, you can change the limits, and add an app password for a mail client or an API key for an app.') }}
			</p>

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
