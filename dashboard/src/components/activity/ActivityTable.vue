<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import ActivityActorAvatar from '@/components/activity/ActivityActorAvatar.vue'
import ActivityEventMark from '@/components/activity/ActivityEventMark.vue'
import ActivityEventSummary from '@/components/activity/ActivityEventSummary.vue'
import TimestampTooltip from '@/components/common/TimestampTooltip.vue'
import {
	formatClock,
	getEventTitle,
	getPersonLabel,
	getResourceKind,
	groupByDay,
} from '@/lib/activity'
import { __ } from '@/lib/translate'
import type { ActivityEvent } from '@/types/activity'

/** A newest-first feed as one row per event, grouped by day. */
interface Props {
	events: ActivityEvent[]
}

const props = defineProps<Props>()
const emit = defineEmits<{ move: [step: number]; close: [] }>()

const selected = defineModel<string | null>({ default: null })

const root = ref<HTMLElement>()
const days = computed(() => groupByDay(props.events))

const getEventCount = (count: number) =>
	count === 1 ? __('1 event') : __('{0} events', [count])

watch(selected, () =>
	nextTick(() =>
		root.value
			?.querySelector('[aria-selected="true"]')
			?.scrollIntoView({ block: 'nearest' }),
	),
)
</script>

<template>
	<div
		ref="root"
		role="listbox"
		:aria-label="__('Activity')"
		@keydown.down.prevent="emit('move', 1)"
		@keydown.up.prevent="emit('move', -1)"
		@keydown.esc="emit('close')"
	>
		<section v-for="day in days" :key="day.key" class="mt-5 first:mt-0">
			<h3
				class="sticky top-0 z-10 flex items-baseline gap-2 bg-surface-base px-2 pb-1.5 pt-1 text-sm"
			>
				<span class="text-sm-medium text-ink-gray-8">{{ day.title }}</span>
				<span class="ml-auto tabular-nums text-ink-gray-6">
					{{ getEventCount(day.events.length) }}
				</span>
			</h3>

			<div class="divide-y divide-outline-gray-1">
				<div
					v-for="event in day.events"
					:key="event.id"
					role="option"
					tabindex="0"
					:aria-selected="event.id === selected"
					class="group grid cursor-pointer grid-cols-4 items-center gap-x-4 gap-y-2 rounded-4 p-2 text-base md:grid-cols-12"
					:class="event.id === selected && 'bg-surface-gray-1'"
					@click="selected = event.id"
					@keydown.enter="selected = event.id"
				>
					<span
						class="order-1 col-span-3 flex min-w-0 items-center gap-3 md:order-none md:col-span-5"
					>
						<ActivityEventMark :event="event" />
						<span class="flex min-w-0 flex-col gap-1">
							<span class="truncate text-base-medium text-ink-gray-9">
								{{ getEventTitle(event) }}
							</span>
							<ActivityEventSummary :event="event" with-server />
						</span>
					</span>

					<span
						class="order-3 col-span-2 flex min-w-0 flex-col gap-0.5 md:order-none md:col-span-3"
					>
						<span class="truncate text-ink-gray-8 group-hover:text-ink-gray-9">
							{{ event.resource.label }}
						</span>
						<span class="text-sm text-ink-gray-6">
							{{ getResourceKind(event) }}
						</span>
					</span>

					<span
						class="order-4 col-span-2 flex min-w-0 items-center gap-2.5 text-ink-gray-8 group-hover:text-ink-gray-9 md:order-none md:col-span-2"
					>
						<ActivityActorAvatar
							:actor="event.initiator ?? event.actor"
							icon="lucide-cog"
						/>
						<span class="truncate">{{ getPersonLabel(event) }}</span>
					</span>

					<span
						class="order-2 text-right text-sm tabular-nums text-ink-gray-6 md:order-none md:col-span-2"
					>
						<TimestampTooltip :value="event.occurred_at">
							{{ formatClock(event.occurred_at) }}
						</TimestampTooltip>
					</span>
				</div>
			</div>
		</section>
	</div>
</template>
