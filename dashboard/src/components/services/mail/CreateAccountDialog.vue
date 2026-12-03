<script setup lang="ts">
import { Alert, Button, Checkbox, Dialog, Select, TextInput } from 'frappe-ui'
import { computed, ref } from 'vue'
import SendLimitSelect from '@/components/services/mail/SendLimitSelect.vue'
import type { NewMailAccount } from '@/composables/useMailAccounts'
import { canSetSendLimits, freeDiskGb } from '@/composables/useMailTenant'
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
const pickedQuota = ref<string | null>(null)
const pickedSendLimit = ref<number | null>(null)
const sendOnly = ref(false)
const creating = ref(false)
const error = ref('')

const domain = computed({
	get: () => pickedDomain.value || props.domains[0] || '',
	set: (value: string) => (pickedDomain.value = value),
})
const domainOptions = computed(() =>
	props.domains.map((name) => ({ label: `@${name}`, value: name })),
)

const limits = computed(() => props.profile?.limits)

// The form starts at the defaults of the tenant. An emptied storage limit asks for none.
const quota = computed({
	get: () =>
		pickedQuota.value ?? String(limits.value?.default_disk_quota_gb || ''),
	set: (value: string) => (pickedQuota.value = value),
})
const freeDisk = computed(() => freeDiskGb(props.profile))

const canSetSendLimit = computed(() => canSetSendLimits(limits.value))
const sendLimit = computed({
	get: () =>
		pickedSendLimit.value ?? limits.value?.default_daily_send_limit ?? null,
	set: (value: number | null) => (pickedSendLimit.value = value),
})

const reset = (): void => {
	localPart.value = ''
	pickedDomain.value = ''
	displayName.value = ''
	pickedQuota.value = null
	pickedSendLimit.value = null
	sendOnly.value = false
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
			disk_quota_gb: Number(quota.value) || 0,
			daily_send_limit: pickedSendLimit.value ?? undefined,
			disable_receiving: sendOnly.value || undefined,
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
				:required="freeDisk !== null"
				:description="freeDisk === null ? __('Leave empty for no limit.') : __('The account can have up to {0} GB.', [freeDisk.toLocaleString()])"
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

			<div class="space-y-1.5">
				<Checkbox
					v-model="sendOnly"
					:label="__('Send only')"
					:disabled="creating"
				/>
				<p class="text-p-sm text-ink-gray-6">
					{{ __('The account sends mail but does not receive it. Mail that is sent to it bounces.') }}
				</p>
			</div>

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
