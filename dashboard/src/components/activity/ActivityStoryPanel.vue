<script setup lang="ts">
import { Button, ScrollArea, Skeleton } from 'frappe-ui'
import { computed, toRef } from 'vue'
import ActivityEventFacts from '@/components/activity/ActivityEventFacts.vue'
import ActivityEventMark from '@/components/activity/ActivityEventMark.vue'
import ActivityEventSummary from '@/components/activity/ActivityEventSummary.vue'
import { useEventWindow } from '@/composables/useActivity'
import {
	formatShortDate,
	getEventHeadline,
	getEventTitle,
	getResourceKind,
	isEventFailed,
} from '@/lib/activity'
import { __ } from '@/lib/translate'
import type { ActivityEvent, ActivityServer } from '@/types/activity'

interface Props {
	event: ActivityEvent
	/** True while the table already shows only this server. */
	isServerFiltered: boolean
}

const props = defineProps<Props>()
const emit = defineEmits<{
	close: []
	select: [event: ActivityEvent]
	filter: [server: ActivityServer]
}>()

const story = useEventWindow(toRef(props, 'event'))
const events = story.events

const hasSummary = (item: ActivityEvent) =>
	item.id !== props.event.id && getEventHeadline(item) === getEventTitle(item)

const title = computed(
	() => props.event.server?.label ?? props.event.resource.label,
)
const subtitle = computed(() =>
	props.event.server ? __('Server') : getResourceKind(props.event),
)
</script>

<template>
	<aside
		class="absolute inset-0 z-20 flex flex-col overflow-hidden bg-surface-base md:static md:my-4 md:ml-2 md:mr-4 md:w-96 md:shrink-0 md:rounded-6 md:border md:border-outline-gray-1.5 md:bg-surface-gray-0"
		:aria-label="__('Event history')"
		@keydown.esc="emit('close')"
	>
		<header
			class="mx-4 flex items-center gap-3 border-b border-outline-gray-1.5 py-3"
		>
			<span
				class="flex size-8 shrink-0 items-center justify-center rounded-4 bg-surface-gray-2"
			>
				<span
					:class="event.server ? 'lucide-server' : 'lucide-history'"
					class="size-4 text-ink-gray-7"
					aria-hidden="true"
				/>
			</span>
			<div class="flex min-w-0 flex-1 flex-col gap-1">
				<h2 class="truncate text-lg-semibold text-ink-gray-9">{{ title }}</h2>
				<p class="text-sm text-ink-gray-6">{{ subtitle }}</p>
			</div>

			<Button
				v-if="event.server && !isServerFiltered"
				variant="ghost"
				icon="lucide-filter"
				:tooltip="__('Show only this server')"
				:aria-label="__('Show only this server')"
				@click="emit('filter', event.server)"
			/>
			<Button
				variant="ghost"
				icon="lucide-x"
				:tooltip="__('Close')"
				:aria-label="__('Close')"
				@click="emit('close')"
			/>
		</header>

		<ScrollArea class="min-h-0 flex-1">
			<div v-if="story.newerCursor.value" class="px-4 pt-4">
				<Button
					:label="__('Show newer')"
					icon-left="lucide-arrow-up"
					:loading="story.loadingNewer.value"
					@click="story.loadNewer"
				/>
			</div>

			<ol class="flex flex-col p-4">
				<li
					v-for="(item, index) in events"
					:key="item.id"
					class="relative flex gap-3 pb-6 last:pb-0"
				>
					<span
						v-if="index < events.length - 1"
						class="absolute bottom-1 left-4 top-9 border-l border-dashed border-outline-gray-2"
						aria-hidden="true"
					/>
					<ActivityEventMark :event="item" with-person />

					<div class="min-w-0 flex-1">
						<button
							type="button"
							class="group flex min-h-8 w-full cursor-pointer items-center gap-3 text-left"
							:aria-expanded="item.id === event.id"
							@click="emit('select', item)"
						>
							<span class="flex min-w-0 flex-1 flex-col gap-0.5">
								<span
									class="truncate"
									:class="[
										item.id === event.id
											? 'text-base-medium text-ink-gray-9'
											: 'text-base text-ink-gray-7 group-hover:text-ink-gray-9',
										isEventFailed(item) && 'text-ink-red-6',
									]"
								>
									{{ getEventHeadline(item) }}
								</span>

								<ActivityEventSummary v-if="hasSummary(item)" :event="item" />
							</span>
							<span class="text-sm tabular-nums text-ink-gray-6">
								{{ formatShortDate(item.occurred_at) }}
							</span>
							<span
								class="lucide-chevron-down size-4 shrink-0 text-ink-gray-4 transition-transform group-hover:text-ink-gray-7"
								:class="item.id === event.id && 'rotate-180'"
								aria-hidden="true"
							/>
						</button>

						<ActivityEventFacts
							v-if="item.id === event.id"
							:event="item"
							class="mt-3 rounded-5 bg-surface-gray-2 p-3 dark:bg-surface-gray-1"
						/>
					</div>
				</li>

				<li
					v-for="row in story.loading.value ? 3 : 0"
					:key="row"
					class="flex items-center gap-3 pb-4"
				>
					<Skeleton class="size-8 shrink-0 rounded-4" />
					<Skeleton class="h-4 w-40 rounded-4" />
				</li>
			</ol>

			<div
				v-if="story.error.value"
				class="flex items-center gap-3 px-4 pb-4 text-p-sm text-ink-gray-6"
			>
				<span class="min-w-0 flex-1">{{ story.error.value }}</span>
				<Button :label="__('Retry')" @click="story.reload" />
			</div>

			<div v-else-if="story.olderCursor.value" class="px-4 pb-6">
				<Button
					:label="__('Show older')"
					icon-left="lucide-arrow-down"
					:loading="story.loadingOlder.value"
					@click="story.loadOlder"
				/>
			</div>
		</ScrollArea>

		<footer v-if="event.server" class="p-3">
			<Button
				class="w-full"
				:label="__('Open server')"
				icon-right="lucide-arrow-up-right"
				:route="{ name: 'Server', params: { id: event.server.id } }"
			/>
		</footer>
	</aside>
</template>
