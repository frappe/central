<script setup lang="ts">
import { Button, Skeleton } from 'frappe-ui'
import EmptyState from '@/components/common/EmptyState.vue'
import MyInvitationItem from '@/components/team/MyInvitationItem.vue'
import { useMyInvitations } from '@/composables/useMyInvitations'

// Invitations addressed to you. Accepting joins the team and switches to it.
const { invitations, loading, error, busy, reload, accept, decline } =
	useMyInvitations()
</script>

<template>
	<div class="pt-6">
		<EmptyState
			v-if="error"
			icon="lucide-cloud-off"
			title="Invitations couldn't load"
			:description="error"
		>
			<template #action>
				<Button label="Retry" @click="reload" />
			</template>
		</EmptyState>

		<div v-else-if="loading && !invitations.length" class="space-y-2">
			<Skeleton v-for="n in 2" :key="n" class="h-16 rounded-6" />
		</div>

		<EmptyState
			v-else-if="!invitations.length"
			icon="lucide-mail-check"
			title="No pending invitations"
			description="When a team invites you, the invitation shows here."
		/>

		<ul v-else class="divide-y divide-outline-gray-1 rounded-6 border">
			<li v-for="invite in invitations" :key="invite.name" class="px-4 py-3">
				<MyInvitationItem
					:invitation="invite"
					:busy="busy"
					@accept="accept"
					@decline="decline"
				/>
			</li>
		</ul>
	</div>
</template>
