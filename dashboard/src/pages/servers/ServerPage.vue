<script setup lang="ts">
import { Button, Skeleton, TabList, Tabs, TabTrigger } from 'frappe-ui'
import { computed, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import ConfirmDialog from '@/components/common/ConfirmDialog.vue'
import EmptyState from '@/components/common/EmptyState.vue'
import AccessTab from '@/components/servers/detail/AccessTab.vue'
import ActivityTab from '@/components/servers/detail/ActivityTab.vue'
import BackupsTab from '@/components/servers/detail/BackupsTab.vue'
import Header from '@/components/servers/detail/Header.vue'
import NetworkingTab from '@/components/servers/detail/NetworkingTab.vue'
import OverviewTab from '@/components/servers/detail/OverviewTab.vue'
import ResizeProgress from '@/components/servers/detail/ResizeProgress.vue'
import SettingsTab from '@/components/servers/detail/SettingsTab.vue'
import ImpersonateTeamDialog from '@/components/servers/ImpersonateTeamDialog.vue'
import RenameServerDialog from '@/components/servers/RenameServerDialog.vue'
import ResizeServerDialog from '@/components/servers/ResizeServerDialog.vue'
import TerminateServerDialog from '@/components/servers/TerminateServerDialog.vue'
import SnapshotsPanel from '@/components/snapshots/SnapshotsPanel.vue'
import TakeSnapshotDialog from '@/components/snapshots/TakeSnapshotDialog.vue'
import { useBreadcrumbs } from '@/composables/useBreadcrumbs'
import { useCapabilities } from '@/composables/useCapabilities'
import { useServerMapData } from '@/composables/useServerMapData'
import { useServerOverview } from '@/composables/useServerOverview'
import { useServerOwner } from '@/composables/useServerOwner'
import {
	type ServerCommand,
	useServers,
	type VirtualMachineRow,
} from '@/composables/useServers'
import { useTerminateServer } from '@/composables/useTerminateServer'
import { useTerminationProtection } from '@/composables/useTerminationProtection'
import { getServerActions } from '@/lib/capabilities'
import { successToast } from '@/lib/feedback'
import { METRIC_PERIODS } from '@/lib/serverMetrics'
import { isTerminated } from '@/lib/status'
import { __ } from '@/lib/translate'
import type { MetricsRange } from '@/types/servers'

type PowerCommand = Exclude<ServerCommand, 'terminate'>

const TABS = [
	{ label: 'Overview', value: 'overview', iconLeft: 'lucide-gauge' },
	{ label: 'Networking', value: 'networking', iconLeft: 'lucide-network' },
	{ label: 'Access', value: 'access', iconLeft: 'lucide-key-round' },
	{ label: 'Snapshots', value: 'snapshots', iconLeft: 'lucide-camera' },
	{ label: 'Activity', value: 'activity', iconLeft: 'lucide-history' },
	{ label: 'Settings', value: 'settings', iconLeft: 'lucide-settings' },
]

const route = useRoute()
const router = useRouter()
const { setBreadcrumbs } = useBreadcrumbs()

const {
	canPowerServer,
	canManageNetwork,
	canResizeServer,
	canSnapshotServer,
	canTerminateServer,
	canOpenConsole,
	canManageSSHKeys,
} = useCapabilities()

const {
	fleetServers: servers,
	fleetSites: sites,
	loaded,
	error: fleetError,
	reload,
} = useServerMapData()
const { busy, opening, runCommand, openBench, openConsole, openSite } =
	useServers()

const resourceId = computed(() => String(route.params.id))

const server = computed(() =>
	servers.value.find((row) => row.resource_id === resourceId.value),
)

const { owner } = useServerOwner(
	resourceId,
	computed(() => loaded.value && !server.value && !fleetError.value),
)
const isImpersonateOpen = ref(false)

const queryValue = (key: string): string | null =>
	typeof route.query[key] === 'string' ? route.query[key] : null

const metricsRange = computed<MetricsRange>({
	get: () => {
		const period = queryValue('period')

		return {
			period: METRIC_PERIODS.some((option) => option.value === period)
				? String(period)
				: '1h',
			start: queryValue('start'),
			end: queryValue('end'),
		}
	},
	set: ({ period, start, end }) => {
		const isCustom = period === 'custom'

		router.replace({
			query: {
				...route.query,
				period: period === '1h' ? undefined : period,
				start: isCustom ? (start ?? undefined) : undefined,
				end: isCustom ? (end ?? undefined) : undefined,
			},
		})
	},
})

const {
	overview,
	metrics,
	metricsLoading,
	metricsError,
	error: overviewError,
	reload: reloadOverview,
	reloadMetrics,
	rangeError,
} = useServerOverview(resourceId, metricsRange)

const details = computed(() =>
	overview.value?.server.resource_id === resourceId.value
		? overview.value
		: null,
)

const { setTerminationProtection, isSavingProtection } =
	useTerminationProtection(resourceId)

const protect = async (enabled: boolean): Promise<void> => {
	if (!(await setTerminationProtection(enabled))) return

	successToast(
		enabled ? 'Termination protection is on' : 'Termination protection is off',
	)
	reloadOverview()
}

const site = computed(() =>
	sites.value.find((row) => row.server === server.value?.name),
)

const actions = computed(() =>
	getServerActions(server.value, {
		open: canOpenConsole.value,
		power: canPowerServer.value,
		network: canManageNetwork.value,
		resize: canResizeServer.value,
		snapshot: canSnapshotServer.value,
		terminate: canTerminateServer.value,
		console: canOpenConsole.value,
	}),
)

// Read from the server's own capabilities: a member can be scoped to some servers only.
const canOpenBackups = computed(() =>
	server.value?.capabilities
		? server.value.capabilities.includes('server:snapshot')
		: canSnapshotServer.value,
)

const BACKUPS_TAB = {
	label: __('Backups'),
	value: 'backups',
	iconLeft: 'lucide-archive',
}

// A terminated server has no usage left to show: only what happened to it, and the
// offsite site backups its bucket still keeps.
const tabs = computed(() => {
	if (!isTerminated(server.value?.status)) return TABS

	const activity = TABS.filter((tab) => tab.value === 'activity')
	return canOpenBackups.value ? [...activity, BACKUPS_TAB] : activity
})

const activeTab = computed({
	get: () => {
		const tab = String(route.params.tab || 'overview')
		return tabs.value.some((option) => option.value === tab)
			? tab
			: tabs.value[0].value
	},
	set: (tab: string) =>
		router.replace({
			params: { ...route.params, tab: tab === 'overview' ? '' : tab },
			query: tab === 'overview' ? route.query : {},
		}),
})

watch(
	() => server.value?.title,
	(title) =>
		setBreadcrumbs([
			{ label: 'Servers', route: { path: '/servers' } },
			{ label: title || resourceId.value },
		]),
	{ immediate: true },
)

// A resize keeps the status at Resizing, so its step also triggers a reread of the strip.
watch(
	() =>
		`${server.value?.status}:${server.value?.pending_action}:${server.value?.resize_step}`,
	(_, previous) => {
		if (!previous.startsWith('undefined:')) reloadOverview()
	},
)

const isOpening = computed(
	() =>
		!!server.value &&
		(opening.value === server.value.resource_id ||
			opening.value === site.value?.name),
)

const open = (): void => {
	if (!server.value) return

	if (site.value) {
		openSite(site.value.name)
		return
	}

	openBench(server.value)
}

const pendingCommand = ref<PowerCommand | null>(null)

const commandCopy = computed(() =>
	pendingCommand.value === 'stop'
		? {
				title: 'Stop server',
				label: 'Stop',
				message:
					'Sites on this server will be unavailable until you start it again.',
			}
		: {
				title: 'Restart server',
				label: 'Restart',
				message: 'Sites on this server will be unavailable during the restart.',
			},
)

const command = async (name: PowerCommand): Promise<void> => {
	if (!server.value) return

	if (name !== 'start' && pendingCommand.value !== name) {
		pendingCommand.value = name
		return
	}

	if (await runCommand(name, server.value)) reload()

	pendingCommand.value = null
}

const resizing = ref(false)
const renaming = ref(false)
const pendingSnapshot = ref<VirtualMachineRow | null>(null)

const {
	pendingTerminate,
	terminateError,
	confirmTerminate: terminate,
} = useTerminateServer(() => router.push('/servers'))

// Search sends people here with ?action= to finish an action that needs this page's
// dialog or confirmation. The server routes still check every action.
const linkedActions: Record<string, (target: VirtualMachineRow) => void> = {
	start: () => command('start'),
	stop: () => command('stop'),
	restart: () => command('restart'),
	resize: () => (resizing.value = true),
	snapshot: (target) => (pendingSnapshot.value = target),
	terminate: (target) => (pendingTerminate.value = target),
}

watch(
	[() => route.query.action, server],
	([action, target]) => {
		if (typeof action !== 'string' || !target) return

		if (!isTerminated(target.status)) linkedActions[action]?.(target)
		router.replace({ query: { ...route.query, action: undefined } })
	},
	{ immediate: true },
)
</script>

<template>
	<div
		class="h-full overflow-y-auto"
		:class="{ 'lg:overflow-hidden': activeTab === 'overview' }"
		style="scrollbar-gutter: stable"
	>
		<div
			class="mx-auto w-full max-w-5xl p-3 md:p-4 lg:pt-8"
			:class="{ 'lg:flex lg:h-full lg:min-h-0 lg:flex-col': activeTab === 'overview' }"
		>
			<div v-if="!loaded && !fleetError" class="space-y-6" aria-busy="true">
				<Skeleton class="h-24 rounded-6" />
				<Skeleton class="h-7 w-96 max-w-full rounded-4" />
			</div>

			<EmptyState
				v-else-if="!server && fleetError"
				icon="lucide-cloud-off"
				title="Server couldn't load"
				:description="fleetError"
			>
				<template #action>
					<Button label="Retry" @click="reload" />
				</template>
			</EmptyState>

			<EmptyState
				v-else-if="!server"
				icon="lucide-server-off"
				title="Server not found"
				description="It may have been terminated, or it belongs to another team."
			>
				<template #action>
					<div class="flex gap-2">
						<Button label="Back to servers" route="/servers" />
						<Button
							v-if="owner"
							variant="solid"
							:label="__('Open as {0}', [owner.label])"
							@click="isImpersonateOpen = true"
						/>
					</div>
				</template>
			</EmptyState>

			<template v-else>
				<Header
					class="shrink-0"
					:server="server"
					:details="details?.server ?? null"
					:actions="actions"
					:site-url="site?.url ?? null"
					:opening="isOpening"
					:busy="busy === server.resource_id"
					:is-saving-protection="isSavingProtection"
					@open="open"
					@pilot="openBench(server)"
					@command="command"
					@console="openConsole(server, $event)"
					@rename="renaming = true"
					@snapshot="pendingSnapshot = server"
					@resize="resizing = true"
					@terminate="pendingTerminate = server"
					@protect="protect"
				/>

<<<<<<< HEAD
				<Tabs v-model="activeTab" class="mt-4 shrink-0 overflow-x-auto md:mt-8">
=======
				<ResizeProgress
					v-if="details?.server.resize_progress"
					class="mt-6 shrink-0"
					:progress="details.server.resize_progress"
				/>

				<Tabs v-model="activeTab" class="mt-4 shrink-0 md:mt-8">
>>>>>>> 7b7f987 (feat(dashboard): show resize progress on the server page and list (#748))
					<TabList variant="browser-tab" size="md">
						<TabTrigger
							v-for="tab in tabs"
							:key="tab.value"
							:value="tab.value"
							:label="tab.label"
							:icon-left="tab.iconLeft"
						/>
					</TabList>
				</Tabs>
				<ActivityTab
					v-if="activeTab === 'activity'"
					:resource-id="server.resource_id"
					class="mt-6"
				/>

				<BackupsTab
					v-else-if="activeTab === 'backups'"
					:resource-id="server.resource_id"
					:can-manage="canOpenBackups"
					class="mt-6"
				/>

				<SnapshotsPanel
					v-else-if="activeTab === 'snapshots'"
					:server="server"
					class="mt-6"
				/>

				<SettingsTab
					v-else-if="activeTab === 'settings'"
					:server="server"
					:actions="actions"
					class="mt-6"
					@resize="resizing = true"
					@terminate="pendingTerminate = server"
				/>

				<EmptyState
					v-else-if="!details && overviewError"
					icon="lucide-cloud-off"
					title="Details couldn't load"
					:description="overviewError"
					class="mt-6"
				>
					<template #action>
						<Button label="Retry" @click="reloadOverview" />
					</template>
				</EmptyState>

				<div v-else-if="!details" class="mt-6 space-y-4" aria-busy="true">
					<Skeleton class="h-5 w-24 rounded-4" />
					<div class="grid gap-3 md:grid-cols-3 md:gap-4">
						<Skeleton v-for="index in 3" :key="index" class="h-32 rounded-6" />
					</div>
				</div>

				<OverviewTab
					v-else-if="activeTab === 'overview'"
					v-model:range="metricsRange"
					:overview="details"
					:metrics="metrics"
					:metrics-loading="metricsLoading"
					:metrics-error="metricsError"
					:range-error="rangeError"
					@refresh="reloadMetrics"
					class="mt-3 lg:min-h-0 lg:flex-1"
				/>

				<NetworkingTab
					v-else-if="activeTab === 'networking'"
					:server="server"
					:overview="details"
					:can-manage-network="!!actions.network"
					class="mt-6"
					@changed="reloadOverview"
				/>

				<AccessTab
					v-else-if="activeTab === 'access'"
					:overview="details"
					:can-manage-keys="canManageSSHKeys"
					:can-manage-network="!!actions.network"
					:is-access-locked="actions.isAccessLocked"
					class="mt-6"
					@changed="reloadOverview"
					@upgrade="resizing = true"
				/>
			</template>
		</div>

		<ConfirmDialog
			v-model:target="pendingCommand"
			:title="commandCopy.title"
			:confirm-label="commandCopy.label"
			:loading="busy === server?.resource_id"
			@confirm="command"
		>
			<p class="text-p-base text-ink-gray-7">{{ commandCopy.message }}</p>
		</ConfirmDialog>

		<TerminateServerDialog
			v-model:target="pendingTerminate"
			:loading="busy === pendingTerminate?.resource_id"
			:error="terminateError"
			:can-snapshot="actions.snapshot && !actions.isAccessLocked"
			:is-protected="!!details?.server.is_termination_protected"
			@confirm="terminate"
		/>

		<TakeSnapshotDialog v-model:server="pendingSnapshot" />

		<ImpersonateTeamDialog
			v-if="owner"
			v-model:open="isImpersonateOpen"
			:owner="owner"
			:resource-id="resourceId"
		/>
		<RenameServerDialog
			v-if="server"
			v-model:open="renaming"
			:server="server"
			@renamed="reload"
		/>

		<ResizeServerDialog
			v-model:open="resizing"
			:server="server ?? null"
			@resized="reload(); reloadOverview()"
		/>
	</div>
</template>

<style scoped>
/* temporary for now  until i add this inf rappeui*/
:deep([data-slot="tab-list"][data-variant="browser-tab"]) {
	@apply border-b-outline-gray-2;
}

:deep([data-variant="browser-tab"] [data-slot="tab-indicator"]) {
	@apply border-x-outline-gray-2 border-t-outline-gray-2;
}
</style>
