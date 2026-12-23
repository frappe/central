<script setup lang="ts">
import { Alert, Button, Dialog } from 'frappe-ui'
import { ref } from 'vue'
import MailAddressField from '@/components/services/mail/MailAddressField.vue'
import { useLatestFailure } from '@/composables/useLatestFailure'
import { __ } from '@/lib/translate'

interface Props {
	/** The domains an alias can be on. */
	domains: string[]
	add: (alias: string) => Promise<void>
}

const props = defineProps<Props>()
const open = defineModel<boolean>({ required: true })

const alias = ref('')
const adding = ref(false)
const { message: error, run } = useLatestFailure(
	__("The alias couldn't be added."),
	[open, alias],
)

const reset = (): void => {
	alias.value = ''
}

const add = async (): Promise<void> => {
	if (adding.value) return

	adding.value = true
	const added = await run(() => props.add(alias.value.toLowerCase()))
	adding.value = false
	if (added) open.value = false
}

const errorTitle = __("Couldn't add the alias")
</script>

<template>
	<Dialog
		v-model="open"
		:title="__('Add alias')"
		:dismissible="!adding"
		:show-close-button="!adding"
		@after-leave="reset"
	>
		<form class="space-y-5" @submit.prevent="add">
			<Alert
				v-if="error"
				theme="red"
				:title="errorTitle"
				:description="error"
			/>

			<MailAddressField
				v-model="alias"
				:domains="domains"
				:label="__('Alias')"
				:placeholder="__('sales')"
				:disabled="adding"
			/>

			<div class="flex justify-end gap-2">
				<Button
					:label="__('Cancel')"
					:disabled="adding"
					@click="open = false"
				/>
				<Button
					type="submit"
					variant="solid"
					:label="__('Add alias')"
					:loading="adding"
				/>
			</div>
		</form>
	</Dialog>
</template>
