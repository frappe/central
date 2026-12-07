<script setup lang="ts">
import { Button, SettingsRow, Switch } from 'frappe-ui'
import { computed, ref } from 'vue'
import KeyCapAlertDialog from '@/components/services/llm/KeyCapAlertDialog.vue'
import { useAI } from '@/composables/useAI'
import { useKeyCapAlert } from '@/composables/useKeyCapAlert'
import { reportError, successToast } from '@/lib/feedback'
import { __ } from '@/lib/translate'

interface AISettingsProps {
	canManage: boolean
}

const props = defineProps<AISettingsProps>()

const { ai, setPromptLogging } = useAI()

// The switch shows the value asked for while Grove saves it, then what Grove read back.
const requested = ref<boolean | null>(null)
const logging = computed(
	() => requested.value ?? !!ai.value?.spend?.log_payloads,
)

const description = computed(
	() =>
		'Keep prompts and model replies, so support can look into a failed request.' +
		(props.canManage ? '' : ' Ask a team admin to change this.'),
)

const setLogging = async (enabled: boolean): Promise<void> => {
	requested.value = enabled
	try {
		await setPromptLogging(enabled)
		successToast(
			enabled ? 'Prompt logging turned on.' : 'Prompt logging turned off.',
		)
	} catch (e) {
		reportError(e, { title: 'Could not change prompt logging' })
	} finally {
		requested.value = null
	}
}

const alertOpen = ref(false)
const keyCapAlert = useKeyCapAlert()

const alertDescription = computed(() => {
	const share = keyCapAlert.percent.value
		? __("At {0}% of a key's monthly cap.", [keyCapAlert.percent.value])
		: __('Off.')
	return (
		share +
		(props.canManage ? '' : ` ${__('Ask a team admin to change this.')}`)
	)
})

const saveAlert = async (percent: number): Promise<void> => {
	if (!(await keyCapAlert.save(percent))) return
	alertOpen.value = false
	successToast(
		percent
			? __('Usage alert set to {0}%.', [percent])
			: __('Usage alert turned off.'),
	)
}
</script>

<template>
	<section>
		<SettingsRow title="Log prompts and outputs" :description="description">
			<Switch
				:model-value="logging"
				:disabled="
					!canManage || !!ai?.spend?.suspended || requested !== null
				"
				@update:model-value="setLogging"
			/>
		</SettingsRow>
		<SettingsRow :title="__('Usage alert')" :description="alertDescription">
			<Button
				:label="__('Edit')"
				:disabled="!canManage || !!ai?.spend?.suspended"
				@click="alertOpen = true"
			/>
		</SettingsRow>
		<KeyCapAlertDialog
			v-model:open="alertOpen"
			:percent="keyCapAlert.percent.value"
			:saving="keyCapAlert.saving.value"
			:error="keyCapAlert.error.value"
			@save="saveAlert"
		/>
	</section>
</template>
