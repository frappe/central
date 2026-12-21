<script setup lang="ts">
import { Badge, Button, Select, Skeleton, TextInput } from 'frappe-ui'
import { computed, ref } from 'vue'
import AssignProjectDialog from '@/components/billing/AssignProjectDialog.vue'
import CreateProjectDialog from '@/components/billing/CreateProjectDialog.vue'
import ProjectMembersDialog from '@/components/billing/ProjectMembersDialog.vue'
import RenameProjectDialog from '@/components/billing/RenameProjectDialog.vue'
import StopAllServersButton from '@/components/billing/StopAllServersButton.vue'
import SubscriptionRowActions from '@/components/billing/SubscriptionRowActions.vue'
import ConfirmDialog from '@/components/common/ConfirmDialog.vue'
import LoadError from '@/components/common/LoadError.vue'
import { useCapabilities } from '@/composables/useCapabilities'
import { usePayingFor } from '@/composables/usePayingFor'
import { useProjects } from '@/composables/useProjects'
import { money } from '@/lib/format'
import {
	rowStatus,
	serverPlan,
	serviceIcon,
	showRate,
	usageLabel,
} from '@/lib/payingForRow'
import { subscriptionTitle } from '@/lib/subscriptions'
import type { PayingForItem } from '@/types/billing'

interface Props {
	full?: boolean
}

const props = defineProps<Props>()

defineEmits<{ openProjects: [] }>()

const VISIBLE = 6
const UNASSIGNED = 'Unassigned'
const ALL_PRODUCTS = 'All products'
const ALL_PROJECTS = 'All projects'

const { canManageBilling } = useCapabilities()
const {
	projects,
	pendingRename,
	pendingManageMembers,
	manageMembersOpen,
	reloadProjects,
} = useProjects()

const {
	rows,
	loading,
	failed,
	reload,
	currency,
	busy,
	pendingPause,
	pendingAssignProject,
	openServer,
	askPause,
	confirmPause,
	onResume,
	askAssignProject,
	onAssignedProject,
} = usePayingFor()

const query = ref('')
const product = ref(ALL_PRODUCTS)
const project = ref(ALL_PROJECTS)
const isGrouped = ref(false)
const showCreate = ref(false)

const productOptions = [ALL_PRODUCTS, 'Servers', 'Metered services']

const projectOptions = computed(() => [
	ALL_PROJECTS,
	...(projects.data ?? []).map((item) => item.title),
	UNASSIGNED,
])

const nameOf = (row: PayingForItem) =>
	row.kind === 'server'
		? subscriptionTitle(row.sub)
		: row.service.title || row.service.plan

const projectOf = (row: PayingForItem) =>
	(row.kind === 'server' ? row.sub.project_title : null) || UNASSIGNED

const detailOf = (row: PayingForItem) => {
	if (row.kind === 'service') return usageLabel(row.service)

	const plan = serverPlan(row.sub)

	return [plan.name, plan.details].filter(Boolean).join(' · ')
}

const hasFilters = computed(
	() =>
		Boolean(query.value.trim()) ||
		product.value !== ALL_PRODUCTS ||
		project.value !== ALL_PROJECTS,
)

const filtered = computed(() => {
	const needle = query.value.trim().toLowerCase()

	return rows.value
		.filter(
			(row) =>
				(product.value === ALL_PRODUCTS ||
					(product.value === 'Servers') === (row.kind === 'server')) &&
				(project.value === ALL_PROJECTS || projectOf(row) === project.value) &&
				[nameOf(row), detailOf(row), projectOf(row)]
					.join(' ')
					.toLowerCase()
					.includes(needle),
		)
		.sort(
			(a, b) =>
				(isGrouped.value ? projectOf(a).localeCompare(projectOf(b)) : 0) ||
				(b.cost ?? 0) - (a.cost ?? 0),
		)
})

const visible = computed(() =>
	props.full ? filtered.value : filtered.value.slice(0, VISIBLE),
)

const filteredTotal = computed(() =>
	filtered.value.reduce((sum, row) => sum + (row.cost ?? 0), 0),
)

const groupTotal = (name: string) =>
	filtered.value
		.filter((row) => projectOf(row) === name)
		.reduce((sum, row) => sum + (row.cost ?? 0), 0)

const groupCount = (name: string) =>
	filtered.value.filter((row) => projectOf(row) === name).length

const startsGroup = (row: PayingForItem, index: number) =>
	isGrouped.value &&
	(index === 0 || projectOf(visible.value[index - 1]) !== projectOf(row))

const clearFilters = () => {
	query.value = ''
	product.value = ALL_PRODUCTS
	project.value = ALL_PROJECTS
	isGrouped.value = false
}

const quote = (cell: string | number) => `"${String(cell).replace(/"/g, '""')}"`

const exportCsv = () => {
	const header = [
		'Subscription',
		'Status',
		'Project',
		'Plan or usage',
		'Cycle cost',
	]

	const records = filtered.value.map((row) => [
		nameOf(row),
		rowStatus(row)?.label ?? '',
		projectOf(row),
		detailOf(row),
		(row.cost ?? 0).toFixed(2),
	])

	const body = [header, ...records]
		.map((record) => record.map(quote).join(','))
		.join('\r\n')

	const link = document.createElement('a')

	link.href = URL.createObjectURL(new Blob([body], { type: 'text/csv' }))
	link.download = 'subscriptions.csv'
	link.click()
	URL.revokeObjectURL(link.href)
}

const columns =
	'grid grid-cols-[minmax(0,1fr)_auto_1.75rem] sm:grid-cols-[minmax(0,1fr)_6rem_7rem_1.75rem] lg:grid-cols-[minmax(0,1.2fr)_minmax(6rem,0.6fr)_minmax(0,0.7fr)_minmax(0,1.7fr)_minmax(0,0.7fr)_1.75rem] items-center gap-3 px-4'
</script>

<template>
	<section
		class="overflow-hidden rounded-6 border border-outline-gray-1.5 bg-surface-base"
	>
		<header v-if="!full" class="flex items-center gap-2 px-4 py-3">
			<h2 class="text-base-semibold text-ink-gray-9">
				{{ __('Subscriptions') }}
			</h2>

			<Badge v-if="rows.length && !failed" :label="String(rows.length)" />
		</header>

		<div
			v-if="!failed && (loading || rows.length)"
			class="flex flex-wrap items-center gap-2 px-4 pb-3 first:pt-3"
		>
			<TextInput
				v-model="query"
				class="w-full sm:w-64"
				:placeholder="__('Search subscriptions')"
				:aria-label="__('Search subscriptions')"
			>
				<template #prefix>
					<span
						class="lucide-search size-4 text-ink-gray-4"
						aria-hidden="true"
					/>
				</template>
			</TextInput>

			<Select v-model="product" :options="productOptions" />

			<Select v-model="project" :options="projectOptions" />

			<Button
				:variant="isGrouped ? 'solid' : 'subtle'"
				theme="gray"
				icon-left="lucide-layers"
				:label="__('Group by project')"
				@click="isGrouped = !isGrouped"
			/>

			<Button
				class="sm:ml-auto"
				icon-left="lucide-download"
				:label="__('Export CSV')"
				@click="exportCsv"
			/>

			<StopAllServersButton />
		</div>

		<div
			v-if="!failed && (loading || rows.length)"
			:class="columns"
			class="hidden border-t border-outline-gray-1 bg-surface-gray-1 py-2 text-sm text-ink-gray-6 sm:grid"
		>
			<span>{{ __('Subscription') }}</span>

			<span>{{ __('Status') }}</span>

			<span class="hidden lg:block">{{ __('Project') }}</span>

			<span class="hidden lg:block">{{ __('Plan or usage') }}</span>

			<span class="text-right">{{ __('Cycle cost') }}</span>

			<span />
		</div>

		<LoadError
			v-if="failed"
			class="border-t border-outline-gray-1 px-4 py-3 first:border-t-0"
			:message="__('Couldn\'t load your subscriptions.')"
			@retry="reload"
		/>

		<template v-else-if="loading">
			<div
				v-for="index in VISIBLE"
				:key="index"
				:class="columns"
				class="border-t border-outline-gray-1 py-3"
			>
				<div class="flex items-center gap-2.5">
					<Skeleton class="size-7 rounded-4" />
					<Skeleton class="h-3 w-28 rounded-4" />
				</div>

				<Skeleton class="hidden h-3 w-16 rounded-4 sm:block" />
				<Skeleton class="hidden h-3 w-20 rounded-4 lg:block" />
				<Skeleton class="hidden h-3 w-48 rounded-4 lg:block" />
				<Skeleton class="ml-auto h-3 w-20 rounded-4" />
			</div>

			<div class="flex h-13 items-center border-t border-outline-gray-1 px-4">
				<Skeleton class="h-3 w-64 rounded-4" />
			</div>
		</template>

		<div
			v-else-if="!rows.length"
			class="flex flex-wrap items-center justify-between gap-3 border-t border-outline-gray-1 px-4 py-3 first:border-t-0"
		>
			<p class="text-p-base text-ink-gray-6">
				{{ __('Servers and metered services you subscribe to show here with what they cost.') }}
			</p>

			<Button
				v-if="canManageBilling"
				:label="__('Open Object Storage')"
				:route="{ name: 'ObjectStorage' }"
			/>
		</div>

		<template v-else>
			<p
				v-if="!filtered.length"
				class="border-t border-outline-gray-1 px-4 py-6 text-center text-p-sm text-ink-gray-6"
			>
				{{ __('No matching subscriptions') }}
			</p>

			<template v-for="(row, index) in visible" :key="row.id">
				<div
					v-if="startsGroup(row, index)"
					class="flex justify-between border-t border-outline-gray-1 bg-surface-gray-1 px-4 py-2 text-sm"
				>
					<span class="text-base-medium text-ink-gray-8">
						{{ projectOf(row) }}
						<span class="text-ink-gray-6">
							· {{ groupCount(projectOf(row)) }}
						</span>
					</span>

					<span class="tabular-nums text-ink-gray-8">
						{{ money(groupTotal(projectOf(row)), currency) }}
					</span>
				</div>

				<div :class="columns" class="border-t border-outline-gray-1 py-3">
					<div class="flex min-w-0 items-center gap-2.5">
						<span
							class="grid size-7 shrink-0 place-items-center rounded-4 bg-surface-gray-2 text-ink-gray-7"
							aria-hidden="true"
						>
							<span
								class="size-4"
								:class="row.kind === 'server' ? 'lucide-server' : serviceIcon(row.service)"
							/>
						</span>

						<div class="flex min-w-0 flex-col gap-1">
							<span class="flex min-w-0 items-center gap-2">
								<span class="min-w-0 truncate text-base-medium text-ink-gray-9">
									{{ nameOf(row) }}
								</span>

								<Badge
									v-if="rowStatus(row) && rowStatus(row)!.theme !== 'green'"
									class="shrink-0 sm:hidden"
									:theme="rowStatus(row)!.theme"
									:label="rowStatus(row)!.label"
								/>
							</span>

							<span class="truncate text-sm text-ink-gray-6 lg:hidden">
								{{ projectOf(row) }}
								· {{ detailOf(row) }}
							</span>
						</div>
					</div>

					<span
						class="hidden min-w-0 items-center gap-2 text-sm text-ink-gray-7 sm:flex"
					>
						<template v-if="rowStatus(row)">
							<span
								class="size-2 shrink-0 rounded-full"
								:style="{ background: rowStatus(row)!.dot }"
								aria-hidden="true"
							/>

							<span class="min-w-0 truncate">{{ rowStatus(row)!.label }}</span>
						</template>

						<template v-else>—</template>
					</span>

					<span class="hidden truncate text-sm text-ink-gray-6 lg:block">
						{{ projectOf(row) }}
					</span>

					<span class="hidden truncate text-sm text-ink-gray-6 lg:block">
						{{ detailOf(row) }}
					</span>

					<span class="flex flex-col gap-1 text-right tabular-nums">
						<span class="text-base-medium text-ink-gray-9">
							{{ money(row.cost ?? 0, currency) }}
						</span>

						<span
							v-if="row.kind === 'server' && showRate(row)"
							class="text-sm text-ink-gray-6"
						>
							{{ __('{0}/mo', [money(row.sub.monthly_rate, currency, { trimTrailingZeros: true })]) }}
						</span>
					</span>

					<SubscriptionRowActions
						v-if="row.kind === 'server'"
						:subscription="row.sub"
						:can-manage="canManageBilling"
						:busy="busy === row.sub.name"
						@open="openServer"
						@pause="askPause"
						@resume="onResume"
						@assign-project="askAssignProject"
					/>
				</div>
			</template>

			<footer
				class="flex flex-wrap items-center gap-2 border-t border-outline-gray-1 px-4 py-3 text-sm text-ink-gray-6"
			>
				<span class="mr-auto">
					{{ __('Showing {0} of {1} · {2} before tax', [visible.length, filtered.length, money(filteredTotal, currency)]) }}
				</span>

				<Button
					v-if="filtered.length > visible.length"
					variant="ghost"
					:label="__('View all {0}', [filtered.length])"
					:route="{ name: 'BillingSubscriptions' }"
				/>

				<Button
					v-if="hasFilters"
					variant="ghost"
					:label="__('Clear filters')"
					@click="clearFilters"
				/>
			</footer>
		</template>

		<div
			v-if="!full"
			class="flex flex-wrap items-center gap-2 border-t border-outline-gray-1 px-4 py-3"
		>
			<span class="lucide-layers size-4 text-ink-gray-5" aria-hidden="true" />

			<h3 class="mr-auto text-base text-ink-gray-9">{{ __('Projects') }}</h3>

			<Button
				v-if="projects.data?.length"
				:label="__('View all')"
				@click="$emit('openProjects')"
			/>

			<Button
				v-if="canManageBilling"
				icon-left="lucide-plus"
				:label="__('New project')"
				@click="showCreate = true"
			/>
		</div>

		<CreateProjectDialog v-model="showCreate" @created="reloadProjects" />

		<RenameProjectDialog
			v-model:project="pendingRename"
			@saved="reloadProjects"
		/>

		<ProjectMembersDialog
			v-model:open="manageMembersOpen"
			:project="pendingManageMembers"
			@changed="reloadProjects"
		/>

		<ConfirmDialog
			v-model:target="pendingPause"
			:title="__('Pause billing')"
			:message="__('Pause {0}? The server stops and you are not charged for it until you resume.', [pendingPause ? subscriptionTitle(pendingPause) : ''])"
			:confirm-label="__('Pause billing')"
			:loading="busy === pendingPause?.name"
			@confirm="confirmPause"
		/>

		<AssignProjectDialog
			v-model:subscription="pendingAssignProject"
			@assigned="onAssignedProject"
		/>
	</section>
</template>
