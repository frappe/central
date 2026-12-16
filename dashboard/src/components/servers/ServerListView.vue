<script setup lang="ts">
import { Select, TabButtons, Tooltip } from 'frappe-ui'
import { computed, ref } from 'vue'
import { type LocationQueryRaw, useRoute, useRouter } from 'vue-router'
import {
	createListViewQuery,
	ListView,
	type ListViewColumn,
	type ListViewFilter,
	type ListViewQuery,
} from '@/components/common/list-view'
import ImageIcon from '@/components/servers/ImageIcon.vue'
import ServerAddress from '@/components/servers/ServerAddress.vue'
import ServerRowActions from '@/components/servers/ServerRowActions.vue'
import { useAuth } from '@/composables/useAuth'
import type { ConsoleMode, VirtualMachineRow } from '@/composables/useServers'
import { useSession } from '@/composables/useSession'
import { queryString } from '@/lib/auth'
import { formatCalendarDate } from '@/lib/datetime'
import {
	DEFAULT_SERVER_SORT,
	getServerListParameters,
	getServerListQuery,
	saveServerListQuery,
} from '@/lib/serverListFilters'
import { imageLabel, type ResourceRow } from '@/lib/serverMap'
import { __ } from '@/lib/translate'
import { formatMemory, gigabytesToMegabytes } from '@/lib/units'

interface ServerListViewProps {
	rows: ResourceRow[]
	canOpen: boolean
	canPower: boolean
	canResize: boolean
	canTerminate: boolean
	canSnapshot?: boolean
	canOpenConsole?: boolean
	busy: string | null
	opening: string | null
}

const props = defineProps<ServerListViewProps>()

defineEmits<{
	openRow: [row: ResourceRow]
	overview: [server: VirtualMachineRow]
	open: [server: VirtualMachineRow]
	pilot: [server: VirtualMachineRow]
	start: [server: VirtualMachineRow]
	stop: [server: VirtualMachineRow]
	restart: [server: VirtualMachineRow]
	resize: [server: VirtualMachineRow]
	snapshot: [server: VirtualMachineRow]
	console: [server: VirtualMachineRow, mode: ConsoleMode]
	terminate: [server: VirtualMachineRow]
}>()

const { currentUser } = useAuth()
const { activeTeam } = useSession()
const route = useRoute()
const router = useRouter()

type StatusTab = 'all' | 'running' | 'stopped' | 'broken' | 'terminated'

const STATUS_TABS: Record<StatusTab, (row: ResourceRow) => boolean> = {
	// Terminated servers are history, so All lists only the servers that still exist.
	all: (row) => row.visual.key !== 'terminated',
	running: (row) =>
		['active', 'settingUp', 'resizing'].includes(row.visual.key),
	stopped: (row) => ['stopped', 'sleeping', 'paused'].includes(row.visual.key),
	broken: (row) => row.visual.key === 'broken',
	terminated: (row) => row.visual.key === 'terminated',
}

const localQuery = ref(
	createListViewQuery({ pageSize: 20, sort: DEFAULT_SERVER_SORT }),
)

// Remember the last URL change, so two quick changes (like "Clear filters") do not overwrite each other.
let pendingRouteQuery: LocationQueryRaw | null = null

function replaceRouteQuery(patch: LocationQueryRaw): void {
	const query = { ...(pendingRouteQuery ?? route.query), ...patch }
	pendingRouteQuery = query
	saveServerListQuery(activeTeam.value, query)
	void router.replace({ query }).finally(() => {
		if (pendingRouteQuery === query) pendingRouteQuery = null
	})
}

// Keep search, sort and filters in the URL, so they come back after Back, a refresh or a shared link.
const query = computed<ListViewQuery>({
	get: () => {
		const urlQuery = getServerListQuery(route.query)
		// A filter with no control on screen, such as Region in a one-region team, would hide every row.
		const shownKeys = new Set(filters.value.map((filter) => filter.key))
		const shownFilters = Object.entries(urlQuery.filters).filter(([key]) =>
			shownKeys.has(key),
		)
		return {
			...localQuery.value,
			...urlQuery,
			filters: Object.fromEntries(shownFilters),
		}
	},
	set: (next) => {
		localQuery.value = next
		replaceRouteQuery(getServerListParameters(next))
	},
})
const isStatusTab = (value: string): value is StatusTab => value in STATUS_TABS

// The URL owns the tab so that a refresh, the back button and a shared link keep the view.
const statusTab = computed<StatusTab>({
	get: () => {
		const status = queryString(route.query.status)
		return isStatusTab(status) ? status : 'all'
	},
	// A new tab has a different row count, so the old page may not exist in it.
	set: (status) => {
		localQuery.value = { ...localQuery.value, page: 1 }
		replaceRouteQuery({ status: status === 'all' ? undefined : status })
	},
})

const tabRows = computed(() => props.rows.filter(STATUS_TABS[statusTab.value]))

const countIn = (tab: StatusTab) => props.rows.filter(STATUS_TABS[tab]).length

const statusTabOptions = computed(() => [
	{ label: __('All'), value: 'all' },
	{ label: __('Running'), value: 'running' },
	{ label: __('Stopped'), value: 'stopped' },
	{ label: __('Broken'), value: 'broken' },
	{ label: __('Terminated'), value: 'terminated' },
])

// A select has no tab row around it, so its All option names what it counts.
const compactStatusOptions = computed(() =>
	statusTabOptions.value.map((option) =>
		option.value === 'all' ? { ...option, label: __('All servers') } : option,
	),
)

// Most teams run in one region, where a region column and filter would say nothing.
const regionLabels = computed(() => [
	...new Set(props.rows.map((row) => row.regionLabel).filter(Boolean)),
])
const isMultiRegion = computed(() => regionLabels.value.length > 1)

const isRunningAction = (row: ResourceRow) => row.visual.motion === 'progress'

const creatorLabel = (server?: VirtualMachineRow) =>
	server?.created_by === currentUser.value
		? __('You')
		: server?.created_by_name || server?.created_by || ''

const creatorFirstName = (server?: VirtualMachineRow) =>
	creatorLabel(server).split(' ')[0]

const sizeOf = (server?: VirtualMachineRow) =>
	[
		server?.vcpus && `${server.vcpus} vCPU`,
		server?.memory_megabytes && formatMemory(server.memory_megabytes),
	]
		.filter(Boolean)
		.join(' · ')

const diskOf = (server?: VirtualMachineRow) =>
	server?.disk_gigabytes
		? __('{0} disk', [
				formatMemory(gigabytesToMegabytes(server.disk_gigabytes)),
			])
		: ''

const compareBy =
	(read: (server?: VirtualMachineRow) => string | number | null | undefined) =>
	(left: ResourceRow, right: ResourceRow) =>
		String(read(left.server) ?? '').localeCompare(
			String(read(right.server) ?? ''),
			undefined,
			{ numeric: true },
		)

const columns = computed<ListViewColumn<ResourceRow>[]>(() => [
	{
		key: 'name',
		label: __('Server'),
		value: (row) => `${row.name} ${imageLabel(row.server)}`,
		width: 'minmax(14rem,2fr)',
		sortable: true,
		compare: (left, right) => left.name.localeCompare(right.name),
	},
	{
		key: 'status',
		label: __('Status'),
		value: (row) => row.visual.label,
		width: 'minmax(9rem,1fr)',
		sortable: true,
	},
	{
		key: 'address',
		label: __('Address'),
		value: (row) => `${row.site?.url ?? ''} ${row.server?.public_ipv4 ?? ''}`,
		width: 'minmax(10rem,0.9fr)',
	},
	{
		key: 'size',
		label: __('Size'),
		value: (row) => sizeOf(row.server),
		width: 'minmax(8rem,0.8fr)',
		sortable: true,
		compare: compareBy(
			(server) => (server?.vcpus ?? 0) * 1e6 + (server?.memory_megabytes ?? 0),
		),
	},
	...(isMultiRegion.value
		? [
				{
					key: 'region',
					label: __('Region'),
					value: (row: ResourceRow) => row.regionLabel,
					width: 'minmax(7rem,0.8fr)',
					sortable: true,
				},
			]
		: []),
	{
		key: 'created',
		label: __('Created'),
		value: (row) =>
			`${creatorLabel(row.server)} ${row.server?.created_by_email ?? ''} ${formatCalendarDate(row.server?.creation)}`,
		width: 'minmax(9rem,0.9fr)',
		sortable: true,
		compare: compareBy((server) => server?.creation),
	},
	{ key: 'actions', label: '', width: '2.5rem', align: 'end' },
])

const optionsFrom = (
	pairs: [value: string | null | undefined, label: string | null | undefined][],
) =>
	[...new Map(pairs.filter(([value]) => value) as [string, string][]).entries()]
		.map(([value, label]) => ({ label: label || value, value }))
		.sort((left, right) => left.label.localeCompare(right.label))

// The signed-in user leads the creator filter, as "You".
const creatorOptions = computed(() => {
	const options = optionsFrom(
		props.rows.map((row) => [row.server?.created_by, creatorLabel(row.server)]),
	)
	const isYou = (option: { value: string }) =>
		option.value === currentUser.value
	return [
		...options.filter(isYou),
		...options.filter((option) => !isYou(option)),
	]
})

const filters = computed<ListViewFilter[]>(() => [
	{
		key: 'created',
		label: __('Created by'),
		allLabel: __('Anyone'),
		options: creatorOptions.value,
	},
	{
		key: 'name',
		label: __('Image'),
		allLabel: __('All images'),
		options: optionsFrom(
			props.rows.map((row) => [imageLabel(row.server), imageLabel(row.server)]),
		),
	},
	...(isMultiRegion.value
		? [
				{
					key: 'region',
					label: __('Region'),
					allLabel: __('All regions'),
					options: regionLabels.value.map((label) => ({ label, value: label })),
				},
			]
		: []),
])
</script>

<template>
	<ListView
		v-model:query="query"
		min-width="60rem"
		:rows="tabRows"
		:columns="columns"
		:row-key="(row) => row.id"
		:filters="filters"
		searchable
		:search-placeholder="__('Search by name, domain or IP')"
		:show-count="false"
		row-class="min-h-11"
		:empty-state="{
			title: __('No servers match'),
			description: __('Try a different search or clear the filters.'),
		}"
		:external-filter-active="statusTab !== 'all'"
		@row-click="$emit('openRow', $event)"
		@clear-filters="statusTab = 'all'"
	>
		<template #scope="{ compact }">
			<Select
				v-if="compact"
				v-model="statusTab"
				class="min-w-28"
				:aria-label="__('Server status')"
				:options="compactStatusOptions"
			>
				<template #trigger="{ selectedOption }">
					<span class="truncate">{{ selectedOption?.label }}</span>
					<span class="-ml-1 text-ink-gray-5">{{ countIn(statusTab) }}</span>
					<span
						class="lucide-chevron-down ml-auto size-4 shrink-0 text-ink-gray-4"
						aria-hidden="true"
					/>
				</template>
			</Select>
			<TabButtons
				v-else
				v-model="statusTab"
				:aria-label="__('Server status')"
				:options="statusTabOptions"
			>
				<template #suffix="{ button }">
					<span class="-ml-1 text-sm text-ink-gray-5">
						{{ countIn(button.value as StatusTab) }}
					</span>
				</template>
			</TabButtons>
		</template>

		<template #name="{ row }">
			<span class="flex min-w-0 items-center gap-3">
				<Tooltip :text="imageLabel(row.server)">
					<span
						class="relative grid size-8 shrink-0 place-items-center rounded-4 bg-surface-gray-2 text-ink-gray-5 dark:bg-surface-gray-1"
					>
						<ImageIcon class="size-4" :offering="row.server?.image_offering" />
					</span>
				</Tooltip>
				<span class="truncate text-base-medium text-ink-gray-9">
					{{ row.name }}
				</span>
			</span>
		</template>

		<template #status="{ row }">
			<span class="flex min-w-0 items-center gap-2 text-base text-ink-gray-7">
				<span class="relative flex size-2 shrink-0">
					<span
						v-if="isRunningAction(row)"
						class="absolute inset-0 animate-ping rounded-full opacity-60"
						:style="{ background: row.visual.dot }"
					/>
					<span
						v-if="row.visual.icon"
						:class="[row.visual.icon, 'relative size-3 -m-0.5 text-ink-gray-5']"
						aria-hidden="true"
					/>
					<span
						v-else
						class="relative size-2 rounded-full"
						:style="{ background: row.visual.dot }"
					/>
				</span>
				<span class="truncate">{{ row.visual.label }}</span>
			</span>
		</template>

		<template #address="{ row }">
			<ServerAddress :row="row" />
		</template>

		<template #size="{ row }">
			<Tooltip :text="diskOf(row.server)">
				<span class="relative truncate text-sm tabular-nums text-ink-gray-7">
					{{ sizeOf(row.server) || '-' }}
				</span>
			</Tooltip>
		</template>

		<template #region="{ row }">
			<span class="truncate text-base text-ink-gray-7">
				{{ row.regionLabel }}
			</span>
		</template>

		<template #created="{ row }">
			<Tooltip :text="creatorLabel(row.server)">
				<span
					class="relative flex min-w-0 items-baseline gap-1.5 text-sm tabular-nums"
				>
					<span class="shrink-0 text-ink-gray-7">
						{{ formatCalendarDate(row.server?.creation) }}
					</span>
					<span
						v-if="creatorLabel(row.server)"
						class="truncate text-ink-gray-4"
					>
						{{ __('by {0}', [creatorFirstName(row.server)]) }}
					</span>
				</span>
			</Tooltip>
		</template>

		<template #actions="{ row }">
			<ServerRowActions
				v-if="row.server"
				:server="row.server"
				:can-open="canOpen"
				:can-power="canPower"
				:can-resize="canResize"
				:can-terminate="canTerminate"
				:can-snapshot="canSnapshot"
				:can-open-console="canOpenConsole"
				:site="row.site?.name"
				:busy="busy === row.server.resource_id"
				:opening="
					opening === row.server.resource_id || opening === row.site?.name
				"
				@overview="$emit('overview', $event)"
				@open="$emit('open', $event)"
				@pilot="$emit('pilot', $event)"
				@start="$emit('start', $event)"
				@stop="$emit('stop', $event)"
				@restart="$emit('restart', $event)"
				@resize="$emit('resize', $event)"
				@snapshot="$emit('snapshot', $event)"
				@console="(server, mode) => $emit('console', server, mode)"
				@terminate="$emit('terminate', $event)"
			/>
		</template>
	</ListView>
</template>
