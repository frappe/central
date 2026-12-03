<script setup lang="ts">
import { Alert, Button, Dialog, Select, TextInput } from 'frappe-ui'
import { computed, ref } from 'vue'
import SendLimitSelect from '@/components/services/mail/SendLimitSelect.vue'
import type { NewMailAccount } from '@/composables/useMailAccounts'
import { canSetSendLimits } from '@/composables/useMailTenant'
import { getErrorMessage } from '@/lib/feedback'
import { __ } from '@/lib/translate'
import type { MailAccount, MailLimits } from '@/types/mail'

interface Props {
	/** The active domains an account can be created on. */
	domains: string[]
	/** The limits of the tenant, once its profile has loaded. */
	limits?: MailLimits | null
	create: (account: NewMailAccount) => Promise<MailAccount>
}

const props = defineProps<Props>()
const open = defineModel<boolean>({ required: true })
const emit = defineEmits<{ created: [email: string] }>()

const localPart = ref('')
const pickedDomain = ref('')
const displayName = ref('')
const quota = ref('')
const pickedSendLimit = ref<number | null>(null)
const creating = ref(false)
const error = ref('')

const domain = computed({
	get: () => pickedDomain.value || props.domains[0] || '',
	set: (value: string) => (pickedDomain.value = value),
})
const domainOptions = computed(() =>
	props.domains.map((name) => ({ label: `@${name}`, value: name })),
)

// Without a picked limit, Mailroom gives the account the default of the tenant.
const canSetSendLimit = computed(() => canSetSendLimits(props.limits))
const sendLimit = computed({
	get: () =>
		pickedSendLimit.value ?? props.limits?.default_daily_send_limit ?? null,
	set: (value: number | null) => (pickedSendLimit.value = value),
})

const reset = (): void => {
	localPart.value = ''
	pickedDomain.value = ''
	displayName.value = ''
	quota.value = ''
	pickedSendLimit.value = null
	error.value = ''
}

const create = async (): Promise<void> => {
	if (creating.value) return

	creating.value = true
	error.value = ''
	try {
		const account = await props.create({
			email: `${localPart.value.trim().toLowerCase()}@${domain.value}`,
			display_name: displayName.value.trim() || undefined,
			disk_quota_gb: Number(quota.value) || undefined,
			daily_send_limit: pickedSendLimit.value ?? undefined,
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

			<TextInput
				v-model="quota"
				type="number"
				:min="0"
				step="1"
				:label="__('Storage limit (GB)')"
				:description="__('Leave empty for no limit.')"
				:disabled="creating"
			/>

			<SendLimitSelect
				v-if="canSetSendLimit"
				v-model="sendLimit"
				:limits="limits!.send_limits"
				:label="__('Daily send limit')"
				:description="__('The most recipients the account can send to in one day.')"
				:disabled="creating"
			/>

			<p class="text-p-sm text-ink-gray-6">
				{{ __('The account has no password. After you create it, add an app password for a mail client or an API key for an app.') }}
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
				/>
			</div>
		</form>
	</Dialog>
</template>
