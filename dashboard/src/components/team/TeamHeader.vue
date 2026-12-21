<script setup lang="ts">
import { Avatar } from 'frappe-ui'
import { computed } from 'vue'
import { useSession } from '@/composables/useSession'
import { useTeamInvitations } from '@/composables/useTeamInvitations'
import { useTeamMembers } from '@/composables/useTeamMembers'
import { __ } from '@/lib/translate'

const { activeTeamLabel, activeTeamLogo } = useSession()
const { members } = useTeamMembers()
const { invitations } = useTeamInvitations()

const summary = computed(() => {
	const count = members.value.length
	const pending = invitations.value.filter(
		(invitation) => invitation.status === 'Pending',
	).length
	const memberText = count === 1 ? __('1 member') : __('{0} members', [count])

	if (!pending) return memberText

	return pending === 1
		? __('{0}, 1 invite pending', [memberText])
		: __('{0}, {1} invites pending', [memberText, pending])
})
</script>

<template>
	<div class="flex items-center gap-3">
		<!-- Square: this is the organisation, not a person. Circles stay
		     reserved for people across the console. -->
		<Avatar
			:image="activeTeamLogo ?? undefined"
			:label="activeTeamLabel"
			size="2xl"
			shape="square"
		/>
		<div>
			<p class="text-lg-semibold text-ink-gray-9">
				{{ activeTeamLabel }}
			</p>
			<p class="mt-0.5 text-base text-ink-gray-6">
				{{ summary }}
			</p>
		</div>
	</div>
</template>
