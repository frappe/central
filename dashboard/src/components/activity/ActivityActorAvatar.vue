<script setup lang="ts">
import { Avatar } from 'frappe-ui'
import { getAvatarTheme } from '@/lib/avatar'
import type { ActivityActor } from '@/types/activity'

/** A person's avatar, or the event's kind for work the system did. */
interface Props {
	actor: ActivityActor
	/** Icon class shown in place of a system avatar. */
	icon: string
	failed?: boolean
	isRaised?: boolean
}

withDefaults(defineProps<Props>(), { failed: false, isRaised: false })
</script>

<template>
	<Avatar
		v-if="actor.kind === 'user'"
		:label="actor.label"
		:image="actor.image ?? undefined"
		:theme="getAvatarTheme(actor.id ?? actor.label)"
		size="lg"
		class="shrink-0"
	/>
	<span
		v-else
		class="flex size-7 shrink-0 items-center justify-center rounded-full"
		:class="
			failed
				? 'bg-surface-red-1 text-ink-red-6'
				: isRaised
					? 'bg-surface-gray-3 text-ink-gray-6'
					: 'bg-surface-gray-2 text-ink-gray-6'
		"
		aria-hidden="true"
	>
		<span :class="icon" class="size-3.5" />
	</span>
</template>
