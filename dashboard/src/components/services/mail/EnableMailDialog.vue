<script setup lang="ts">
import { Alert, Button, Dialog, Select } from 'frappe-ui'
import { computed, ref, watch } from 'vue'
import { useLatestFailure } from '@/composables/useLatestFailure'
import { useMail } from '@/composables/useMail'
import { __ } from '@/lib/translate'
import type { MailRegion } from '@/types/mail'

const open = defineModel<boolean>({ required: true })
const emit = defineEmits<{ enabled: [region: string] }>()

const { openRegions, enableMail } = useMail()

// Kept from when the dialog opened: a setup that fails leaves a pending tenant in its
// region, which takes the region out of `openRegions` while the person can still retry.
const choices = ref<MailRegion[]>([])
const pickedRegion = ref('')
const enabling = ref(false)
const { message: error, run } = useLatestFailure(
	__("Mail couldn't be turned on."),
	[open, pickedRegion],
)

watch(open, (isOpen) => {
	if (!isOpen) return
	choices.value = openRegions.value
	pickedRegion.value = ''
})

const region = computed({
	get: () => pickedRegion.value || choices.value[0]?.code || '',
	set: (value: string) => (pickedRegion.value = value),
})

const regionOptions = computed(() =>
	choices.value.map((choice) => ({ label: choice.title, value: choice.code })),
)

const enable = async (): Promise<void> => {
	if (enabling.value || !region.value) return

	const chosen = region.value
	enabling.value = true
	const enabled = await run(() => enableMail(chosen))
	enabling.value = false
	if (!enabled) return

	emit('enabled', chosen)
	open.value = false
}

const errorTitle = __("Couldn't turn on mail")
const regionDescription = __(
	"Domains, accounts and their mail stay in this mail region. They can't move later. A mail region is separate from the regions of your servers.",
)
</script>

<template>
	<Dialog
		v-model="open"
		:title="__('Turn on mail')"
		:dismissible="!enabling"
		:show-close-button="!enabling"
	>
		<form class="space-y-5" @submit.prevent="enable">
			<Alert
				v-if="error"
				theme="red"
				:title="errorTitle"
				:description="error"
			/>

			<Select
				v-model="region"
				:label="__('Mail region')"
				:options="regionOptions"
				:description="regionDescription"
				side="bottom"
				:disabled="enabling"
			/>

			<p class="text-p-sm text-ink-gray-6">
				{{ __('You can turn mail on in more than one mail region. Each one has its own domains and accounts.') }}
			</p>

			<div class="flex justify-end gap-2">
				<Button
					:label="__('Cancel')"
					:disabled="enabling"
					@click="open = false"
				/>
				<Button
					type="submit"
					variant="solid"
					:label="__('Turn on mail')"
					:loading="enabling"
				/>
			</div>
		</form>
	</Dialog>
</template>
