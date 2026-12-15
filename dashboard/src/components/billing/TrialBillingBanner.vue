<script setup lang="ts">
import { Alert } from 'frappe-ui'
import { computed, ref } from 'vue'
import TrialBackupDialog from '@/components/servers/TrialBackupDialog.vue'
import { useBillingSetup } from '@/composables/useBillingSetup'
import { useCapabilities } from '@/composables/useCapabilities'
import { formatDate, money } from '@/lib/format'
import { __ } from '@/lib/translate'

interface Props {
	/** Off inside a dialog, which cannot open the Upgrade dialog over itself. */
	linkToUpgrade?: boolean
	/** Show only an ended trial, for a page whose work is not billing. */
	endedOnly?: boolean
	/** Show only an active trial, for a page where adding a payment method converts it. */
	activeOnly?: boolean
}

const props = withDefaults(defineProps<Props>(), {
	linkToUpgrade: true,
	endedOnly: false,
	activeOnly: false,
})
const emit = defineEmits<{ upgrade: [server: string] }>()

const { profile } = useBillingSetup()
const { canSnapshotServer } = useCapabilities()
const backupSite = ref<string | null>(null)

// A payment method converts an Active trial at once. An Ended one converts once a plan
// is chosen for it in its server's Upgrade dialog.
const trial = computed(() => profile.value?.open_trial ?? null)
const isEnded = computed(() => trial.value?.state === 'Ended')
const isShown = computed(
	() => !!trial.value && (isEnded.value ? !props.activeOnly : !props.endedOnly),
)

const siteName = computed(() =>
	trial.value?.product ? `Your ${trial.value.product_title} site` : 'Your site',
)

const planText = computed(() => {
	const plan = trial.value?.plan
	if (!plan) return 'its paid plan'
	const price =
		plan.currency && plan.monthly_rate
			? ` at ${money(plan.monthly_rate, plan.currency, { trimTrailingZeros: true })} a month`
			: ''
	return `the ${plan.title} plan${price}`
})

const title = computed(() =>
	isEnded.value
		? 'Your free trial has ended'
		: 'Your account is on a free trial',
)

const endedText = computed(() =>
	trial.value?.deletes_on
		? __(
				'{0} is closed and is deleted on {1}. To keep it, choose a plan and add a payment method, and it opens again. You can also download its data.',
				[siteName.value, formatDate(trial.value.deletes_on)],
			)
		: __(
				'{0} is closed and will be deleted. To keep it, choose a plan and add a payment method, and it opens again. You can also download its data.',
				[siteName.value],
			),
)

const description = computed(() =>
	isEnded.value
		? endedText.value
		: `Adding a payment method ends the free trial today. ${siteName.value} moves to ${planText.value}, and billing starts.`,
)

// Frappe UI shows a second action only next to a first one.
const downloadAction = computed(() => {
	const site = trial.value?.site
	if (!action.value || !isEnded.value || !site || !canSnapshotServer.value)
		return undefined

	return {
		label: __('Download my data'),
		onClick: () => (backupSite.value = site),
	}
})

const action = computed(() => {
	const server = trial.value?.server
	if (!props.linkToUpgrade || !server) return undefined

	return {
		label: isEnded.value ? 'Keep this site' : 'Upgrade site',
		onClick: () => emit('upgrade', server),
	}
})
</script>

<template>
	<Alert
		v-if="isShown"
		:theme="isEnded ? 'red' : 'blue'"
		:title="title"
		:description="description"
		:primary-action="action"
		:secondary-action="downloadAction"
	/>
	<TrialBackupDialog v-model:site="backupSite" />
</template>
