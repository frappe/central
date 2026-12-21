<script setup lang="ts">
import { Button, ScrollArea, Select, Skeleton, TextInput } from 'frappe-ui'
import { computed, ref, watch } from 'vue'
import ActivityStoryPanel from '@/components/activity/ActivityStoryPanel.vue'
import ActivityTable from '@/components/activity/ActivityTable.vue'
import DateRangeFilter from '@/components/common/DateRangeFilter.vue'
import EmptyState from '@/components/common/EmptyState.vue'
import { useActivityFeed } from '@/composables/useActivity'
import { ACTIVITY_PERIODS, TEAM_ACTIVITY_TYPES } from '@/lib/activity'
import { __ } from '@/lib/translate'
import type { ActivityEvent, ActivityServer } from '@/types/activity'

const server = ref<ActivityServer | null>(null)
const selected = ref<ActivityEvent | null>(null)
const shown = ref<ActivityEvent | null>(null)

const feed = useActivityFeed(
	computed(() => (server.value ? 'server' : 'team')),
	computed(() => server.value?.id ?? null),
)
const { category, period, search, events, nextCursor, loading } = feed

const isFiltered = computed(() =>
	Boolean(category.value || period.value[0] || search.value || server.value),
)

const select = (id: string | null) => {
	selected.value = events.value.find((event) => event.id === id) ?? null
}

const move = (step: number) => {
	const index = events.value.findIndex(
		(event) => event.id === selected.value?.id,
	)
	const next = events.value[index + step]

	if (next) selected.value = next
}

watch(selected, (event) => {
	if (event) shown.value = event
})

const onPanelSettled = (event: TransitionEvent) => {
	if (event.target === event.currentTarget && !selected.value)
		shown.value = null
}

const clearFilters = () => {
	category.value = ''
	period.value = []
	search.value = ''
	server.value = null
}
</script>

<template>
	<section
		class="relative flex min-h-0 flex-1 md:grid md:grid-rows-1 md:overflow-hidden md:transition-grid-columns md:duration-300 md:ease-out motion-reduce:transition-none"
		:class="selected ? 'md:grid-cols-with-panel' : 'md:grid-cols-without-panel'"
		:aria-label="__('Activity')"
		@transitionend="onPanelSettled"
	>
		<div class="flex min-h-0 min-w-0 flex-1 flex-col pl-3 pt-3 md:pl-4 md:pt-4">
			<div class="flex shrink-0 flex-wrap items-center gap-2 pb-3 pr-3 md:pr-4">
				<slot name="controls" />
				<TextInput
					v-model="search"
					class="w-full md:w-56"
					type="search"
					:placeholder="__('Search by name')"
					:aria-label="__('Search activity by name')"
				>
					<template #prefix>
						<span
							class="lucide-search size-4 text-ink-gray-4"
							aria-hidden="true"
						/>
					</template>
				</TextInput>
				<Select
					v-model="category"
					class="w-36"
					:options="TEAM_ACTIVITY_TYPES"
					:aria-label="__('Filter by type')"
				/>
				<Button
					v-if="server"
					icon-left="lucide-server"
					icon-right="lucide-x"
					:label="server.label"
					:tooltip="__('Show every server')"
					@click="server = null"
				/>
				<DateRangeFilter
					v-model="period"
					class="md:ml-auto md:flex-none"
					:presets="ACTIVITY_PERIODS"
					:any-label="__('Last 12 months')"
				/>
			</div>

			<ScrollArea
				class="-ml-3 min-h-0 min-w-0 flex-1"
				viewport-class="pl-1 pr-1 md:pr-2"
			>
				<div v-if="loading && !events.length" aria-busy="true">
					<span class="sr-only">{{ __('Loading activity') }}</span>
					<div
						v-for="row in 10"
						:key="row"
						class="grid grid-cols-4 items-center gap-4 border-b border-outline-gray-1 p-2 md:grid-cols-12"
					>
						<span class="col-span-3 flex items-center gap-3 md:col-span-5">
							<Skeleton class="size-8 shrink-0 rounded-4" />
							<Skeleton class="h-4 w-36 rounded-4" />
						</span>
						<Skeleton
							class="hidden h-4 w-32 rounded-4 md:col-span-3 md:block"
						/>
						<Skeleton
							class="hidden h-4 w-28 rounded-4 md:col-span-2 md:block"
						/>
						<Skeleton class="ml-auto h-4 w-16 rounded-4 md:col-span-2" />
					</div>
				</div>

				<div v-else-if="feed.error.value && !events.length" class="px-2">
					<EmptyState
						icon="lucide-cloud-off"
						:title="__('Activity couldn\'t load')"
						:description="feed.error.value"
					>
						<template #action>
							<Button :label="__('Retry')" @click="feed.reload" />
						</template>
					</EmptyState>
				</div>

				<div v-else-if="!events.length" class="px-2">
					<EmptyState
						icon="lucide-history"
						:title="isFiltered ? __('No matching activity') : __('No activity yet')"
						:description="
							isFiltered
								? __('Try another name, type or date range.')
								: __('Changes to the team, its members and its servers show here.')
						"
					>
						<template v-if="isFiltered" #action>
							<Button :label="__('Clear filters')" @click="clearFilters" />
						</template>
					</EmptyState>
				</div>

				<div v-else :class="{ 'opacity-60': loading }" :aria-busy="loading">
					<ActivityTable
						:model-value="selected?.id ?? null"
						:events="events"
						@update:model-value="select"
						@move="move"
						@close="selected = null"
					/>

					<p
						v-if="feed.error.value"
						class="flex items-center gap-3 p-2 text-p-sm text-ink-red-6"
					>
						{{ feed.error.value }}
						<Button :label="__('Retry')" @click="feed.reload" />
					</p>

					<div v-else-if="nextCursor" class="px-2 pb-10 pt-4">
						<Button
							:label="__('Load more')"
							:loading="feed.loadingMore.value"
							@click="feed.loadMore"
						/>
					</div>
				</div>
			</ScrollArea>
		</div>

		<ActivityStoryPanel
			v-if="shown"
			:class="!selected && 'hidden md:flex'"
			:event="shown"
			:is-server-filtered="server?.id === shown.server?.id"
			@close="selected = null"
			@select="selected = $event"
			@filter="server = $event"
		/>
	</section>
</template>
