<script setup lang="ts">
import { Checkbox, Dialog, Textarea } from 'frappe-ui'
import { computed, ref, watch } from 'vue'
import { useServers } from '@/composables/useServers'
import { useSession } from '@/composables/useSession'
import { __ } from '@/lib/translate'

const { supportServer, openBench } = useServers()
const { impersonatedTeam, getSupportReason } = useSession()

const reason = ref('')
const notifyTeam = ref(true)

const open = computed({
	get: () => supportServer.value !== null,
	set: (isOpen: boolean) => {
		if (!isOpen) supportServer.value = null
	},
})
const title = computed(() =>
	__('Open {0} as administrator', [
		supportServer.value?.title || supportServer.value?.resource_id || '',
	]),
)
// A Support Operator always emails the team. Central enforces it.
const canSkipEmail = computed(() => !impersonatedTeam.value?.is_read_only)

watch(supportServer, (server) => {
	if (!server) return

	reason.value = getSupportReason(server.name)
	notifyTeam.value = true
})

function submit(): void {
	const server = supportServer.value
	if (!server || !reason.value.trim()) return

	supportServer.value = null
	void openBench(server, {
		support: { reason: reason.value.trim(), notifyTeam: notifyTeam.value },
	})
}
</script>

<template>
	<Dialog
		v-model="open"
		:title="title"
		:actions="[
			{
				label: __('Open Pilot'),
				variant: 'solid',
				disabled: !reason.trim(),
				onClick: submit,
			},
		]"
	>
		<template #default>
			<div class="space-y-4">
				<p class="text-p-base text-ink-gray-7">
					{{ __('This server belongs to {0}. You get full access to Pilot and every site on it.', [impersonatedTeam?.label ?? '']) }}
				</p>

				<div class="space-y-1.5">
					<Textarea
						v-model="reason"
						:rows="3"
						:label="__('Reason')"
						required
						autofocus
					/>
					<p class="text-p-sm text-ink-gray-5">
						{{ canSkipEmail
								? __('Recorded on the server for staff. The team does not see it.')
								: __('Recorded on the server for staff. The team does not see it, but gets an email that support opened this server.') }}
					</p>
				</div>

				<div v-if="canSkipEmail" class="space-y-1">
					<Checkbox v-model="notifyTeam" :label="__('Email the team')" />
					<p class="text-p-sm text-ink-gray-5">
						{{ __('Tell the team that support opened this server. Clear this only when they must not know, such as during an abuse review. Pilot still logs the sign-in, without your name.') }}
					</p>
				</div>
			</div>
		</template>
	</Dialog>
</template>
