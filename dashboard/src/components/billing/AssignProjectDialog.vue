<script setup lang="ts">
import { Alert, Dialog, Select, useCall } from 'frappe-ui'
import { computed, ref, watch } from 'vue'
import { API, method } from '@/api/methods'
import { useBillingOverview } from '@/composables/useBillingOverview'
import { useLatestFailure } from '@/composables/useLatestFailure'
import { __ } from '@/lib/translate'
import type { SubscriptionRow } from '@/types/billing'

// Tag a subscription into a Project, or clear it back to untagged. Controlled by
// the card: pass the pending subscription (or null) via v-model:subscription,
// like PauseBillingDialog. Only the team's currently-enabled projects are
// offered — a disabled one refuses new tags server-side too
// (Subscription.validate_project), which also rejects a tag that would push the
// project's committed run-rate over its spending_limit.
const UNTAGGED = ''

const props = defineProps<{ subscription: SubscriptionRow | null }>()
const emit = defineEmits<{
	'update:subscription': [sub: SubscriptionRow | null]
	assigned: []
}>()

const { projects } = useBillingOverview()

const open = computed({
	get: () => !!props.subscription,
	set: (v: boolean) => {
		if (!v) emit('update:subscription', null)
	},
})

const selected = ref(UNTAGGED)
const { message: formError, run } = useLatestFailure(
	"The project couldn't be changed.",
	[() => props.subscription, selected],
)
watch(
	() => props.subscription,
	(sub) => {
		if (sub) selected.value = sub.project || UNTAGGED
	},
)

const options = computed(() => [
	{ label: __('No project'), value: UNTAGGED },
	...(projects.data ?? [])
		.filter((p) => p.enabled)
		.map((p) => ({ label: p.title, value: p.name })),
])

const canSubmit = computed(
	() => selected.value !== (props.subscription?.project || UNTAGGED),
)

const assign = useCall<
	unknown,
	{ subscription: string; project: string | null }
>({
	url: method(API.setSubscriptionProject),
	method: 'POST',
	immediate: false,
})

async function submit(): Promise<void> {
	if (!props.subscription || !canSubmit.value) return
	const subscription = props.subscription.name
	await run(async () => {
		await assign.submit({
			subscription,
			project: selected.value || null,
		})
		if (assign.error) throw assign.error
		emit('update:subscription', null)
		emit('assigned')
	})
}

const dialogOptions = computed(() => ({
	title: __('Move to project'),
	actions: [
		{
			label: __('Save'),
			variant: 'solid' as const,
			loading: assign.loading,
			disabled: !canSubmit.value,
			onClick: submit,
		},
	],
}))

const changeProjectErrorTitle = __("Couldn't change the project")
</script>

<template>
	<Dialog
		v-model="open"
		:title="dialogOptions.title"
		:actions="dialogOptions.actions"
	>
		<template #default>
			<Alert
				v-if="formError"
				class="mb-4"
				theme="red"
				:title="changeProjectErrorTitle"
				:description="formError"
			/>
			<Select
				v-model="selected"
				:options="options"
				:label="__('Project')"
				:description="__('Group this subscription under a project in your cost breakdown. All subscriptions remain on one invoice.')"
			/>
		</template>
	</Dialog>
</template>
