<script setup lang="ts">
import { Button } from 'frappe-ui'
import { computed, ref } from 'vue'
import { useSession } from '@/composables/useSession'
import { reportError } from '@/lib/feedback'
import { __ } from '@/lib/translate'

const { impersonatedTeam, endImpersonation } = useSession()
const isExiting = ref(false)

const message = computed(() => {
	const team = impersonatedTeam.value
	if (!team) return ''
	if (!team.is_read_only) {
		return __(
			'You are viewing {0} as its owner. Your changes apply to this team.',
			[team.label],
		)
	}
	const servers = (team.support_servers ?? []).map(
		(server) => server.title || server.name,
	)
	return servers.length
		? __(
				'You are viewing {0} for support. You can open the site, Pilot and the terminal of {1}. Everything else is read-only.',
				[team.label, servers.join(', ')],
			)
		: __('You are viewing {0} for support. You cannot change anything.', [
				team.label,
			])
})

async function exit(): Promise<void> {
	isExiting.value = true
	try {
		await endImpersonation()
	} catch (error) {
		isExiting.value = false
		reportError(error, { title: __('Could not end the support session') })
	}
}
</script>

<template>
	<div
		v-if="impersonatedTeam"
		role="status"
		class="flex shrink-0 items-center justify-between gap-3 border-b border-outline-amber-2 bg-surface-amber-2 px-4 py-1.5"
	>
		<p class="min-w-0 text-p-sm text-ink-amber-8">
			{{ message }}
		</p>
		<Button size="sm" :label="__('Exit')" :loading="isExiting" @click="exit" />
	</div>
</template>
