<script setup lang="ts">
import { Alert, Dialog } from 'frappe-ui'
import { computed, ref } from 'vue'
import TranslatedText from '@/components/common/TranslatedText.vue'
import { useLatestFailure } from '@/composables/useLatestFailure'
import { useSession } from '@/composables/useSession'
import { useTeamMembers } from '@/composables/useTeamMembers'
import { __ } from '@/lib/translate'
import type { TeamMemberRow } from '@/types/api'

interface Props {
	member: TeamMemberRow | null
}

const props = defineProps<Props>()
const open = defineModel<boolean>('open', { default: false })

const { remove } = useTeamMembers()
const { activeTeamLabel } = useSession()

const removing = ref(false)
const { message: formError, run } = useLatestFailure(
	"The member couldn't be removed.",
	[open, () => props.member],
)

const confirmRemove = async (): Promise<void> => {
	if (!props.member) return
	const user = props.member.user
	removing.value = true
	const removed = await run(() => remove(user, { throwOnError: true }))
	removing.value = false
	if (removed) open.value = false
}

const dialogOptions = computed(() => ({
	actions: [
		{
			label: __('Cancel'),
			variant: 'outline' as const,
			onClick: () => {
				open.value = false
			},
		},
		{
			label: __('Remove'),
			variant: 'solid' as const,
			theme: 'red' as const,
			onClick: confirmRemove,
		},
	],
}))

const removeMemberErrorTitle = __("Couldn't remove the member")
const loseAccessText = __(
	"They'll immediately lose access to {0} team and all its servers and sites. You can re-invite them at any time.",
)
</script>

<template>
	<Dialog
		v-model="open"
		:title="__('Remove {0}?', [member?.full_name])"
		size="sm"
		:actions="dialogOptions.actions"
	>
		<div class="space-y-4">
			<Alert
				v-if="formError"
				theme="red"
				:title="removeMemberErrorTitle"
				:description="formError"
			/>
			<p class="text-p-base text-ink-gray-7">
				<TranslatedText :text="loseAccessText">
					<template #0>
						<span class="text-p-base-semibold text-ink-gray-9"
							>{{ __("{0}'s", [activeTeamLabel]) }}</span
						>
					</template>
				</TranslatedText>
			</p>
		</div>
	</Dialog>
</template>
