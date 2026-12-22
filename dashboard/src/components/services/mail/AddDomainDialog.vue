<script setup lang="ts">
import { Alert, Button, Dialog, TextInput } from 'frappe-ui'
import { ref } from 'vue'
import DnsRecordsTable from '@/components/common/DnsRecordsTable.vue'
import { getErrorMessage } from '@/lib/feedback'
import { __ } from '@/lib/translate'
import type { MailDomain, MailOwnershipCheck } from '@/types/mail'

interface Props {
	/** Answers the record that proves the team owns the domain. */
	check: (domain: string) => Promise<MailOwnershipCheck>
	/** Adds the domain once that record resolves. */
	create: (domain: string) => Promise<MailDomain>
}

const props = defineProps<Props>()
const open = defineModel<boolean>({ required: true })
const emit = defineEmits<{ created: [domain: string] }>()

const name = ref('')
const ownership = ref<MailOwnershipCheck | null>(null)
const busy = ref(false)
const error = ref('')

const reset = (): void => {
	name.value = ''
	ownership.value = null
	error.value = ''
}

// One submit for both steps: first the record to publish, then the domain itself.
const submit = async (): Promise<void> => {
	if (busy.value) return

	busy.value = true
	error.value = ''
	try {
		if (!ownership.value) {
			ownership.value = await props.check(name.value.trim().toLowerCase())
			return
		}

		const domain = await props.create(ownership.value.domain)
		emit('created', domain.domain)
		open.value = false
	} catch (e) {
		error.value = getErrorMessage(e, __('Try again in a moment.'))
	} finally {
		busy.value = false
	}
}

const back = (): void => {
	ownership.value = null
	error.value = ''
}

const errorTitle = __("Couldn't add the domain")
</script>

<template>
	<Dialog
		v-model="open"
		:title="__('Add domain')"
		size="2xl"
		:dismissible="!busy"
		:show-close-button="!busy"
		@after-leave="reset"
	>
		<form class="space-y-5" @submit.prevent="submit">
			<Alert
				v-if="error"
				theme="red"
				:title="errorTitle"
				:description="error"
			/>

			<TextInput
				v-if="!ownership"
				v-model="name"
				autofocus
				:label="__('Domain')"
				:placeholder="__('example.com')"
				:description="__('A domain you own and can change the DNS records of.')"
				required
				autocomplete="off"
				autocapitalize="off"
				spellcheck="false"
				:disabled="busy"
			/>

			<template v-else>
				<p class="text-p-base text-ink-gray-7">
					{{ __('Add this record at the DNS provider of {0}. It proves that you own the domain.', [ownership.domain]) }}
				</p>

				<DnsRecordsTable
					:records="[ownership.ownership_record]"
					:caption="__('Ownership record for {0}', [ownership.domain])"
				/>

				<p class="text-p-sm text-ink-gray-6">
					{{ __('A new record can take a few minutes to appear.') }}
				</p>
			</template>

			<div class="flex justify-end gap-2">
				<Button
					v-if="ownership"
					:label="__('Back')"
					:disabled="busy"
					@click="back"
				/>
				<Button
					v-else
					:label="__('Cancel')"
					:disabled="busy"
					@click="open = false"
				/>
				<Button
					type="submit"
					variant="solid"
					:label="ownership ? __('I added the record') : __('Continue')"
					:loading="busy"
				/>
			</div>
		</form>
	</Dialog>
</template>
