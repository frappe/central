<script setup lang="ts">
import { Alert, Button, Dialog, TextInput, useCall } from 'frappe-ui'
import { ref, watch } from 'vue'
import { API, method } from '@/api/methods'
import { useBillingOverview } from '@/composables/useBillingOverview'
import { useSession } from '@/composables/useSession'
import { whenTeamReady } from '@/composables/useTeamScope'
import { getErrorMessage, successToast } from '@/lib/feedback'
import { currencySymbol } from '@/lib/format'
import { __ } from '@/lib/translate'
import type { BillingSettings } from '@/types/billing'

const open = defineModel<boolean>('open', { required: true })
const threshold = defineModel<number>('threshold', { required: true })

const { currency } = useBillingOverview()
const { activeTeam } = useSession()

const settings = useCall<BillingSettings, { team: string }>({
	url: method(API.billingSettings),
	params: () => ({ team: activeTeam.value! }),
	immediate: false,
	refetch: true,
})

const save = useCall<unknown, { team: string; spend_alert_threshold: number }>({
	url: method(API.saveBillingSettings),
	method: 'POST',
	immediate: false,
})

whenTeamReady(() => settings.reload())

const draft = ref(0)
const error = ref('')

watch(
	() => settings.data,
	(data) => {
		if (data) threshold.value = data.spend_alert_threshold ?? 0
	},
	{ immediate: true },
)

watch(open, () => {
	draft.value = threshold.value
	error.value = ''
})

watch(draft, () => (error.value = ''))

const submit = async () => {
	const amount = Number(draft.value) || 0

	try {
		await save.submit({
			team: activeTeam.value!,
			spend_alert_threshold: amount,
		})

		if (save.error) throw save.error

		threshold.value = amount
		successToast(__('Billing alert saved'))
		open.value = false
		settings.reload()
	} catch (e) {
		error.value = getErrorMessage(e, __("The budget alert couldn't be saved."))
	}
}
</script>

<template>
	<Dialog v-model:open="open" :title="__('Set a budget alert')">
		<template #default>
			<Alert
				v-if="error"
				class="mb-4"
				theme="red"
				:title="__('Couldn\'t save the budget alert')"
				:description="error"
			/>

			<TextInput
				v-model="draft"
				autofocus
				type="number"
				:label="__('Alert me above, excluding tax ({0})', [currencySymbol(currency)])"
				min="0"
				placeholder="20000"
			/>

			<p class="mt-2 text-p-sm text-ink-gray-5">
				{{ __("We'll notify the team once projected spend before tax crosses this. Set 0 to turn it off.") }}
			</p>
		</template>

		<template #actions>
			<div class="flex justify-end gap-2">
				<Button :label="__('Cancel')" @click="open = false" />

				<Button
					variant="solid"
					:label="__('Set alert')"
					:loading="save.loading"
					@click="submit"
				/>
			</div>
		</template>
	</Dialog>
</template>
