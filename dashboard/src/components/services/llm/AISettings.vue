<script setup lang="ts">
import { Button, SettingsRow, Switch } from 'frappe-ui'
import { computed, ref } from 'vue'
import AllowedIpsDialog from '@/components/services/llm/AllowedIpsDialog.vue'
import KeyCapAlertDialog from '@/components/services/llm/KeyCapAlertDialog.vue'
import { useAI } from '@/composables/useAI'
import { useAllowedIps } from '@/composables/useAllowedIps'
import { useKeyCapAlert } from '@/composables/useKeyCapAlert'
import { reportError, successToast } from '@/lib/feedback'
import { __ } from '@/lib/translate'
import type { AIAllowedIp } from '@/types/ai'

interface AISettingsProps {
	canManage: boolean
}

const props = defineProps<AISettingsProps>()

const { ai, setPromptLogging, setSecretRedaction } = useAI()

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

const redactionRequested = ref<boolean | null>(null)
const redaction = computed(
	() => redactionRequested.value ?? ai.value?.spend?.secrets === 'Redact',
)

const redactionDescription = computed(
	() =>
		__(
			'Replace API keys, tokens and private keys in a prompt with a placeholder before it reaches a model. The model sees the placeholder, not the key.',
		) + (props.canManage ? '' : ` ${__('Ask a team admin to change this.')}`),
)

const setRedaction = async (enabled: boolean): Promise<void> => {
	redactionRequested.value = enabled
	try {
		await setSecretRedaction(enabled)
		successToast(
			enabled
				? __(
						'Secret redaction turned on. The change can take a few minutes to apply.',
					)
				: __(
						'Secret redaction turned off. The change can take a few minutes to apply.',
					),
		)
	} catch (e) {
		reportError(e, { title: __('Could not change secret redaction') })
	} finally {
		redactionRequested.value = null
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

const allowedIpsOpen = ref(false)
const allowedIps = useAllowedIps()

const allowedIpsDescription = computed(() => {
	const count = allowedIps.allowedIps.value.length
	const scope =
		count === 0
			? __('Your keys work from any address.')
			: count === 1
				? __('Your keys work from 1 address or range only.')
				: __('Your keys work from {0} addresses or ranges only.', [count])
	return (
		scope +
		(props.canManage ? '' : ` ${__('Ask a team admin to change this.')}`)
	)
})

const openAlert = (): void => {
	keyCapAlert.clearError()
	alertOpen.value = true
}

const openAllowedIps = (): void => {
	allowedIps.clearError()
	allowedIpsOpen.value = true
}

const saveAllowedIps = async (entries: AIAllowedIp[]): Promise<void> => {
	if (!(await allowedIps.save(entries))) return
	allowedIpsOpen.value = false
	successToast(
		__('Allowed IPs saved. The change can take a few minutes to apply.'),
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
		<SettingsRow
			:title="__('Redact secrets in prompts')"
			:description="redactionDescription"
		>
			<Switch
				:model-value="redaction"
				:disabled="
					!canManage ||
					!!ai?.spend?.suspended ||
					redactionRequested !== null
				"
				@update:model-value="setRedaction"
			/>
		</SettingsRow>
		<SettingsRow :title="__('Usage alert')" :description="alertDescription">
			<Button
				:label="__('Edit')"
				:disabled="!canManage || !!ai?.spend?.suspended"
				@click="openAlert"
			/>
		</SettingsRow>
		<KeyCapAlertDialog
			v-model:open="alertOpen"
			:percent="keyCapAlert.percent.value"
			:saving="keyCapAlert.saving.value"
			:error="keyCapAlert.error.value"
			@edit="keyCapAlert.clearError"
			@save="saveAlert"
		/>
		<SettingsRow
			:title="__('Allowed IPs')"
			:description="allowedIpsDescription"
		>
			<Button
				:label="__('Edit')"
				:disabled="!canManage || !!ai?.spend?.suspended"
				@click="openAllowedIps"
			/>
		</SettingsRow>
		<AllowedIpsDialog
			v-model:open="allowedIpsOpen"
			:allowed-ips="allowedIps.allowedIps.value"
			:saving="allowedIps.saving.value"
			:error="allowedIps.error.value"
			@edit="allowedIps.clearError"
			@save="saveAllowedIps"
		/>
	</section>
</template>
