<script setup lang="ts">
import {
	Alert,
	Button,
	Dialog,
	dayjs,
	Select,
	Textarea,
	TextInput,
} from 'frappe-ui'
import { computed, ref } from 'vue'
import { useLatestFailure } from '@/composables/useLatestFailure'
import type { NewMailCredential } from '@/composables/useMailAccounts'
import { __ } from '@/lib/translate'
import type { MailCredentialKind, MintedMailCredential } from '@/types/mail'

interface Props {
	create: (credential: NewMailCredential) => Promise<MintedMailCredential>
}

const props = defineProps<Props>()
/** The kind to create. Null closes the dialog. */
const kind = defineModel<MailCredentialKind | null>({ required: true })
const emit = defineEmits<{ minted: [credential: MintedMailCredential] }>()

const EXPIRY_OPTIONS = [
	{ label: __('Never'), value: '' },
	{ label: __('In 30 days'), value: '30' },
	{ label: __('In 90 days'), value: '90' },
	{ label: __('In 1 year'), value: '365' },
]

const name = ref('')
const expiryDays = ref('')
const allowedIps = ref('')
const creating = ref(false)
const { message: error, run } = useLatestFailure(__('Try again in a moment.'), [
	kind,
	name,
	expiryDays,
	allowedIps,
])

const isAppPassword = computed(() => kind.value === 'app_password')

const reset = (): void => {
	name.value = ''
	expiryDays.value = ''
	allowedIps.value = ''
}

const create = async (): Promise<void> => {
	if (creating.value || !kind.value) return

	const chosenKind = kind.value
	creating.value = true
	await run(async () => {
		const credential = await props.create({
			kind: chosenKind,
			description: name.value,
			expires_at: expiryDays.value
				? dayjs().add(Number(expiryDays.value), 'day').toISOString()
				: undefined,
			allowed_ips: allowedIps.value
				.split(/[\n,]/)
				.map((ip) => ip.trim())
				.filter(Boolean),
		})
		emit('minted', credential)
		kind.value = null
	})
	creating.value = false
}

const errorTitle = __("Couldn't create it")
</script>

<template>
	<Dialog
		:model-value="!!kind"
		:title="isAppPassword ? __('Create app password') : __('Create API key')"
		:dismissible="!creating"
		:show-close-button="!creating"
		@update:model-value="(open: boolean) => !open && (kind = null)"
		@after-leave="reset"
	>
		<form class="space-y-5" @submit.prevent="create">
			<Alert
				v-if="error"
				theme="red"
				:title="errorTitle"
				:description="error"
			/>

			<TextInput
				v-model="name"
				autofocus
				:label="__('Name')"
				:placeholder="isAppPassword ? __('e.g. Phone') : __('e.g. Billing app')"
				:description="__('A name to recognise it by, such as the device or app that uses it.')"
				required
				autocomplete="off"
				:disabled="creating"
			/>

			<Select
				v-model="expiryDays"
				:label="__('Expires')"
				:options="EXPIRY_OPTIONS"
				side="bottom"
				:disabled="creating"
			/>

			<Textarea
				v-model="allowedIps"
				:rows="3"
				:label="__('Allowed IP addresses')"
				:placeholder="'203.0.113.7\n198.51.100.0/24'"
				:description="
					isAppPassword
						? __('One address or network per line. Only these can sign in with the app password. Leave it empty to allow any address.')
						: __('One address or network per line. Only these can use the API key. Leave it empty to allow any address.')
				"
				autocomplete="off"
				:disabled="creating"
			/>

			<div class="flex justify-end gap-2">
				<Button
					:label="__('Cancel')"
					:disabled="creating"
					@click="kind = null"
				/>
				<Button
					type="submit"
					variant="solid"
					:label="__('Create')"
					:loading="creating"
				/>
			</div>
		</form>
	</Dialog>
</template>
