<script setup lang="ts">
import { Avatar, Badge, Button, Tooltip } from 'frappe-ui'
import { computed } from 'vue'
import { formatDate } from '@/lib/format'
import { __ } from '@/lib/translate'
import type { MyInvitation } from '@/types/api'

interface Props {
	invitation: MyInvitation
	/** The name of the invitation an answer is in flight for, or empty. */
	busy: string
}

const props = defineProps<Props>()

const emit = defineEmits<{
	accept: [invitation: MyInvitation]
	decline: [invitation: MyInvitation]
}>()

// A long name is cut off in the row, so the hover gives the whole name with the email.
const inviterHelp = computed(() => {
	const { invited_by: email, invited_by_name: name } = props.invitation
	return name && name !== email ? `${name} · ${email}` : (email ?? '')
})
</script>

<template>
	<div class="flex items-center gap-3">
		<Avatar
			:label="invitation.team_name"
			size="lg"
			shape="square"
			class="shrink-0"
		/>
		<div class="min-w-0 flex-1">
			<p
				class="flex min-w-0 items-center gap-2 text-base-medium text-ink-gray-8"
			>
				<span class="min-w-0 truncate" :title="invitation.team_name"
					>{{ invitation.team_name }}</span
				>
				<Badge class="min-w-0" :title="invitation.role_name">
					<span class="min-w-0 truncate">{{ invitation.role_name }}</span>
				</Badge>
			</p>
			<p class="flex min-w-0 items-center gap-1 text-p-sm text-ink-gray-5">
				<span v-if="invitation.invited_by" class="shrink-0"
					>{{ __('Invited by') }}</span
				>
				<Tooltip v-if="invitation.invited_by" :text="inviterHelp">
					<span
						tabindex="0"
						class="min-w-0 truncate rounded-2 focus-visible:ring-2 focus-visible:ring-outline-gray-3"
						>{{ invitation.invited_by_name || invitation.invited_by }}</span
					>
				</Tooltip>
				<span
					v-if="invitation.invited_by && invitation.expires_on"
					class="shrink-0"
					aria-hidden="true"
					>·</span
				>
				<span v-if="invitation.expires_on" class="shrink-0 whitespace-nowrap"
					>{{ __('Expires {0}', [formatDate(invitation.expires_on)]) }}</span
				>
			</p>
		</div>
		<Button
			class="shrink-0"
			:label="__('Decline')"
			:disabled="!!busy"
			:loading="busy === invitation.name"
			@click="emit('decline', invitation)"
		/>
		<Button
			class="shrink-0"
			variant="solid"
			:label="__('Accept')"
			:disabled="!!busy"
			:loading="busy === invitation.name"
			@click="emit('accept', invitation)"
		/>
	</div>
</template>
