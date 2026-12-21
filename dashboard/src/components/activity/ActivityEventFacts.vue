<script setup lang="ts">
import { computed } from 'vue'
import ActivityActorAvatar from '@/components/activity/ActivityActorAvatar.vue'
import { useTeamMembers } from '@/composables/useTeamMembers'
import { useTeamRoles } from '@/composables/useTeamRoles'
import {
	formatDetailValue,
	formatExactTime,
	getPersonLabel,
	getSummaryDetails,
} from '@/lib/activity'
import { __ } from '@/lib/translate'
import type { ActivityEvent } from '@/types/activity'

/** What an event's row has no room for: each change, the error, who and when. */
interface Props {
	event: ActivityEvent
}

const props = defineProps<Props>()

const { members } = useTeamMembers()
const { roleLabel } = useTeamRoles()

const details = computed(() => getSummaryDetails(props.event))
const hasBefore = computed(() => details.value.some((detail) => detail.from))
const member = computed(() =>
	members.value.find((row) => row.user === props.event.actor.id),
)

const personNote = computed(() => {
	if (member.value)
		return member.value.roles.map((grant) => roleLabel(grant.role)).join(', ')
	if (props.event.initiator) return __('Started the job')
	if (props.event.actor.kind === 'system') return __('Ran on its own')

	return __('No longer on the team')
})
</script>

<template>
	<div class="flex flex-col gap-4">
		<p v-if="event.error" class="flex gap-2 text-p-base text-ink-red-6">
			<span
				class="lucide-circle-alert mt-0.5 size-4 shrink-0"
				aria-hidden="true"
			/>
			{{ event.error }}
		</p>

		<dl v-if="details.length" class="flex flex-col">
			<div
				v-for="(detail, index) in details"
				:key="`${detail.label}-${index}`"
				class="flex flex-wrap items-center justify-between gap-x-4 gap-y-1 border-b border-outline-gray-2 py-2.5 text-base tabular-nums"
			>
				<dt class="text-ink-gray-6">
					{{ detail.label }}
				</dt>
				<dd
					class="ml-auto flex min-w-0 flex-wrap items-center justify-end gap-x-2 gap-y-1"
				>
					<template v-if="hasBefore">
						<span class="break-all text-ink-gray-6">
							{{ detail.from ? formatDetailValue(detail.label, detail.from) : __('None') }}
						</span>
						<span
							class="lucide-arrow-right size-3.5 text-ink-gray-4"
							role="img"
							:aria-label="__('changed to')"
						/>
					</template>
					<span
						class="break-all text-base-medium"
						:class="event.error ? 'text-ink-gray-6' : 'text-ink-gray-9'"
					>
						{{ detail.to ? formatDetailValue(detail.label, detail.to) : __('Cleared') }}
					</span>
				</dd>
			</div>
		</dl>

		<dl class="flex flex-col gap-4 text-base">
			<div class="flex items-center gap-3">
				<dt class="sr-only">{{ __('By') }}</dt>
				<ActivityActorAvatar
					:actor="event.initiator ?? event.actor"
					icon="lucide-cog"
					is-raised
				/>
				<dd class="flex min-w-0 flex-col gap-1">
					<span class="truncate text-base-medium text-ink-gray-9">
						{{ getPersonLabel(event) }}
					</span>
					<span class="truncate text-sm text-ink-gray-6">{{ personNote }}</span>
				</dd>
			</div>

			<div class="flex items-center gap-3">
				<dt class="flex size-7 items-center justify-center">
					<span
						class="lucide-clock size-4 text-ink-gray-4"
						aria-hidden="true"
					/>
					<span class="sr-only">{{ __('When') }}</span>
				</dt>
				<dd class="text-ink-gray-8">
					{{ formatExactTime(event.occurred_at) }}
				</dd>
			</div>
		</dl>
	</div>
</template>
