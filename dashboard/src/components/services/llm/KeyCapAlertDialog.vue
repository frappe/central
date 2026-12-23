<script setup lang="ts">
import { Alert, Dialog, TextInput } from 'frappe-ui'
import { computed, ref, watch } from 'vue'
import {
	KEY_CAP_ALERT_MAXIMUM,
	parseKeyCapAlert,
} from '@/composables/useKeyCapAlert'
import { __ } from '@/lib/translate'

interface Props {
	percent: number
	saving: boolean
	error: string
}

const props = defineProps<Props>()
const open = defineModel<boolean>('open', { default: false })
const emit = defineEmits<{ save: [percent: number]; edit: [] }>()

const value = ref('')

watch(open, (isOpen) => {
	if (isOpen) value.value = String(props.percent)
})
// The page holds the save error, so it clears it when the value changes.
watch(value, () => emit('edit'))

const invalidMessage = __(
	'Set a percentage from 1 to {0}, or 0 to turn it off.',
	[KEY_CAP_ALERT_MAXIMUM],
)

const next = computed(() => parseKeyCapAlert(value.value))

const canSave = computed(
	() => !props.saving && next.value !== null && next.value !== props.percent,
)

function save(): void {
	if (canSave.value && next.value !== null) emit('save', next.value)
}
</script>

<template>
	<Dialog
		v-model="open"
		:title="__('Usage alert')"
		:actions="[
			{
				label: __('Save'),
				variant: 'solid',
				disabled: !canSave,
				loading: saving,
				onClick: save,
			},
		]"
	>
		<template #default>
			<div class="space-y-4">
				<p class="text-p-sm text-ink-gray-6">
					{{ __('Get an email and a notification when a key spends this share of its monthly cap. Set 0 to turn the alert off.') }}
				</p>

				<Alert
					v-if="error"
					theme="red"
					:title="__('Couldn\'t save the usage alert')"
					:description="error"
				/>

				<div class="space-y-1.5">
					<TextInput
						v-model="value"
						type="number"
						:label="__('Alert at')"
						:min="0"
						:max="KEY_CAP_ALERT_MAXIMUM"
						@keyup.enter="save"
					>
						<template #suffix>
							<span class="text-sm text-ink-gray-5">%</span>
						</template>
					</TextInput>
					<p v-if="next === null" class="text-p-sm text-ink-red-5">
						{{ invalidMessage }}
					</p>
				</div>
			</div>
		</template>
	</Dialog>
</template>
