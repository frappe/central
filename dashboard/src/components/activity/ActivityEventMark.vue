<script setup lang="ts">
import { Avatar } from 'frappe-ui'
import { getEventIcon, isEventFailed } from '@/lib/activity'
import { getAvatarTheme } from '@/lib/avatar'
import type { ActivityEvent } from '@/types/activity'

/** The event's kind as an icon tile, with the person's avatar on its corner. */
interface Props {
	event: ActivityEvent
	withPerson?: boolean
}

withDefaults(defineProps<Props>(), { withPerson: false })
</script>

<template>
	<span
		class="relative flex size-8 shrink-0 items-center justify-center rounded-4"
		:class="
			isEventFailed(event)
				? 'bg-surface-red-1 text-ink-red-6'
				: 'bg-surface-gray-2 text-ink-gray-7'
		"
	>
		<span :class="getEventIcon(event)" class="size-4" aria-hidden="true" />
		<span
			v-if="withPerson && event.actor.kind === 'user'"
			class="absolute -bottom-2 -right-2 flex rounded-full bg-surface-base p-0.5"
		>
			<Avatar
				:label="event.actor.label"
				:image="event.actor.image ?? undefined"
				:theme="getAvatarTheme(event.actor.id ?? event.actor.label)"
				size="xs"
			/>
		</span>
	</span>
</template>
