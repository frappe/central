<script setup lang="ts">
import { Avatar, Badge, Button, Tooltip } from 'frappe-ui'
import { formatDate } from '@/lib/format'
import type { MyInvitation } from '@/types/api'

interface Props {
	invitation: MyInvitation
	/** The name of the invitation an answer is in flight for, or empty. */
	busy: string
}

defineProps<Props>()

const emit = defineEmits<{
	accept: [invitation: MyInvitation]
	decline: [invitation: MyInvitation]
}>()
</script>

<template>
	<div class="flex items-center gap-3">
		<Avatar :label="invitation.team_name" size="lg" shape="square" />
		<div class="min-w-0 flex-1">
			<p class="flex items-center gap-2 text-base-medium text-ink-gray-8">
				<span class="truncate">{{ invitation.team_name }}</span>
				<Badge :label="invitation.role_name" />
			</p>
			<p class="truncate text-p-sm text-ink-gray-5">
				<template v-if="invitation.invited_by">
					Invited by
					<Tooltip :text="invitation.invited_by">
						<span
							tabindex="0"
							class="rounded-2 focus-visible:ring-2 focus-visible:ring-outline-gray-3"
							>{{ invitation.invited_by_name || invitation.invited_by }}</span
						>
					</Tooltip>
				</template>
				<template v-if="invitation.invited_by && invitation.expires_on">
					·
				</template>
				<template v-if="invitation.expires_on"
					>Expires {{ formatDate(invitation.expires_on) }}</template
				>
			</p>
		</div>
		<Button
			label="Decline"
			:disabled="!!busy"
			:loading="busy === invitation.name"
			@click="emit('decline', invitation)"
		/>
		<Button
			variant="solid"
			label="Accept"
			:disabled="!!busy"
			:loading="busy === invitation.name"
			@click="emit('accept', invitation)"
		/>
	</div>
</template>
