<script setup lang="ts">
import { Alert, Checkbox, Dialog, Textarea } from 'frappe-ui'
import { computed, ref, watch } from 'vue'
import { useImpersonateTeam } from '@/composables/useImpersonateTeam'
import { __ } from '@/lib/translate'
import type { ServerOwner } from '@/types/servers'

interface Props {
	owner: ServerOwner
	resourceId: string
}

const props = defineProps<Props>()
const open = defineModel<boolean>('open', { default: false })

const reason = ref('')
const notifyOwner = ref(true)
const { openAsTeam, opening, error, clearError } = useImpersonateTeam()

watch(open, (isOpen) => {
	if (!isOpen) return

	reason.value = ''
	notifyOwner.value = true
	clearError()
})
watch([reason, notifyOwner], clearError)

const access = computed(() =>
	props.owner.is_read_only
		? __('You can view this team for two hours. You cannot change anything.')
		: __('You act as the owner. Your changes apply to this team.'),
)

const canOpen = computed(() => !!reason.value.trim() && !opening.value)

function submit(): void {
	if (!canOpen.value) return

	openAsTeam(
		props.owner.team,
		props.resourceId,
		reason.value.trim(),
		notifyOwner.value,
	)
}
</script>

<template>
	<Dialog
		v-model="open"
		:title="__('Open as {0}', [owner.label])"
		:actions="[
			{
				label: __('Open console'),
				variant: 'solid',
				disabled: !canOpen,
				loading: opening,
				onClick: submit,
			},
		]"
	>
		<template #default>
			<div class="space-y-4">
				<p class="text-p-base text-ink-gray-7">{{ access }}</p>

				<Alert
					v-if="error"
					theme="red"
					:title="__('Couldn\'t open the team')"
					:description="error"
				/>

				<div class="space-y-1.5">
					<Textarea
						v-model="reason"
						:rows="3"
						:label="__('Reason')"
						required
						autofocus
					/>
					<p class="text-p-sm text-ink-gray-5">
						{{ __('Recorded on the team for staff. The owner does not see it.') }}
					</p>
				</div>

				<div class="space-y-1">
					<Checkbox v-model="notifyOwner" :label="__('Email the owner')" />
					<p class="text-p-sm text-ink-gray-5">
						{{ __('Tell the owner that support opened their team. Clear this only when the owner must not know, such as during an abuse review.') }}
					</p>
				</div>
			</div>
		</template>
	</Dialog>
</template>
