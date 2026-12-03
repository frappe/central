<script setup lang="ts">
import { Alert, Button, Dialog, dayjs, Select, TextInput } from 'frappe-ui'
import { computed, ref } from 'vue'
import { getErrorMessage } from '@/lib/feedback'
import { __ } from '@/lib/translate'
import type { MailCredentialKind, MintedMailCredential } from '@/types/mail'

interface Props {
	create: (
		kind: MailCredentialKind,
		description: string,
		expiresAt?: string,
	) => Promise<MintedMailCredential>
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
const creating = ref(false)
const error = ref('')

const isAppPassword = computed(() => kind.value === 'app_password')

const reset = (): void => {
	name.value = ''
	expiryDays.value = ''
	error.value = ''
}

const create = async (): Promise<void> => {
	if (creating.value || !kind.value) return

	creating.value = true
	error.value = ''
	try {
		const expiresAt = expiryDays.value
			? dayjs().add(Number(expiryDays.value), 'day').toISOString()
			: undefined
		emit('minted', await props.create(kind.value, name.value, expiresAt))
		kind.value = null
	} catch (e) {
		error.value = getErrorMessage(e, __('Try again in a moment.'))
	} finally {
		creating.value = false
	}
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
