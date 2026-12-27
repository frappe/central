<script setup lang="ts">
import {
	Alert,
	Badge,
	Button,
	Dialog,
	type DropdownOptions,
	dayjs,
	LoadingText,
	Select,
	Spinner,
	TextInput,
	Tooltip,
} from 'frappe-ui'
import { computed, ref, watch } from 'vue'
import ConfirmDialog from '@/components/common/ConfirmDialog.vue'
import ListViewPagination from '@/components/common/list-view/ListViewPagination.vue'
import RowActionsMenu from '@/components/common/RowActionsMenu.vue'
import TranslatedText from '@/components/common/TranslatedText.vue'
import Quickstart from '@/components/services/llm/Quickstart.vue'
import { useAI } from '@/composables/useAI'
import { useLatestFailure } from '@/composables/useLatestFailure'
import { formatCalendarDate, formatDateTime } from '@/lib/datetime'
import {
	GENERIC_ERROR_MESSAGE,
	getErrorMessage,
	reportError,
} from '@/lib/feedback'
import { limitChips } from '@/lib/limits'
import { __ } from '@/lib/translate'
import type { AIApiKey } from '@/types/ai'

interface Props {
	canManage: boolean
	active: boolean
}

const props = defineProps<Props>()

const {
	ai,
	apiKeys,
	apiKeysLoading,
	apiKeysError,
	busyKey,
	loadApiKeys,
	createApiKey,
	setCaps,
	capsSaving,
	models,
	modelsLoading,
	modelsGeography,
	loadModels,
	revokeApiKey,
} = useAI()

loadApiKeys()

const prepaid = computed(() => !!ai.value?.spend)
const spend = computed(() => ai.value?.spend)
// A plan that counts per key: the same limit for each key, across every model it calls.
const keyLimits = computed(() =>
	spend.value?.limit_scope === 'Key'
		? limitChips(spend.value.limits, 'per key, across every model')
		: [],
)
const asOf = computed(() =>
	ai.value?.usage?.as_of
		? formatDateTime(ai.value.usage.as_of)
		: 'the last count',
)
const activeKeys = computed(() =>
	apiKeys.value.filter((key) => key.status === 'active'),
)
const canSetCaps = computed(
	() => prepaid.value && props.canManage && activeKeys.value.length > 0,
)
const searchable = computed(() => apiKeys.value.length > 6)

const sortedKeys = computed(() =>
	[...apiKeys.value].sort(
		(a, b) => Number(a.status === 'revoked') - Number(b.status === 'revoked'),
	),
)

const PAGE_SIZE = 10

/** A title search over `keys`, shown a page at a time. */
const usePagedSearch = (keys: () => AIApiKey[]) => {
	const query = ref('')
	const page = ref(1)
	const matches = computed(() => {
		const search = query.value.trim().toLowerCase()
		return keys().filter((key) => key.title.toLowerCase().includes(search))
	})
	const pageCount = computed(() => Math.ceil(matches.value.length / PAGE_SIZE))
	const rows = computed(() =>
		matches.value.slice((page.value - 1) * PAGE_SIZE, page.value * PAGE_SIZE),
	)
	watch(pageCount, (count) => {
		page.value = Math.min(page.value, Math.max(count, 1))
	})
	watch(query, () => {
		page.value = 1
	})
	return { query, page, matches, pageCount, rows }
}

const {
	query,
	page,
	matches: visibleKeys,
	pageCount,
	rows: pagedKeys,
} = usePagedSearch(() => sortedKeys.value)
const isCapReached = (key: AIApiKey): boolean =>
	key.cap > 0 && key.month_spent >= key.cap
const capPercent = (key: AIApiKey): number =>
	Math.min(100, (key.month_spent / key.cap) * 100)
const capBarClass = (key: AIApiKey): string =>
	isCapReached(key)
		? 'bg-surface-red-5'
		: capPercent(key) >= 80
			? 'bg-surface-amber-7'
			: 'bg-surface-gray-10'
// Grove counts use by UTC day: shown as that calendar date in every time zone.
const lastUsed = (key: AIApiKey): string =>
	formatCalendarDate(dayjs(key.last_used).valueOf())
const geographies = computed(() => ai.value?.geographies ?? [])
const mintable = computed(() => geographies.value.filter((g) => g.endpoint))
const geographyLabel = (name: string): string =>
	geographies.value.find((g) => g.name === name)?.label ?? name

const rowActions = (key: AIApiKey): DropdownOptions => [
	...(prepaid.value
		? [
				{
					label: __('Set cap'),
					icon: 'lucide-wallet',
					onClick: () => openCaps(key.name),
				},
			]
		: []),
	{
		label: __('Revoke'),
		icon: 'lucide-trash-2',
		theme: 'red',
		onClick: () => (revokeTarget.value = key),
	},
]

const usd = (value: number): string =>
	value.toLocaleString(undefined, {
		style: 'currency',
		currency: 'USD',
		maximumFractionDigits: 2,
	})

const createOpen = ref(false)
const newLabel = ref('')
const newGeography = ref('')
const newCap = ref('')
const newExpiry = ref('Never')
const creating = ref(false)
const { message: createError, run: runCreate } = useLatestFailure(
	GENERIC_ERROR_MESSAGE,
	[createOpen, newLabel, newGeography, newCap, newExpiry],
)

const openCreate = (): void => {
	newLabel.value = ''
	newGeography.value =
		mintable.value.find((g) => g.is_default)?.name ??
		mintable.value[0]?.name ??
		''
	newCap.value = ''
	newExpiry.value = 'Never'
	createOpen.value = true
}

const geographyOptions = computed(() =>
	mintable.value.map((g) => ({ label: g.label, value: g.name })),
)

// Grove's expiry rules, by name. Never is sent as no rule.
const expiryOptions = [
	{ label: __('Never'), value: 'Never' },
	{ label: __('1 day'), value: '1 Day' },
	{ label: __('7 days'), value: '7 Days' },
	{ label: __('14 days'), value: '14 Days' },
	{ label: __('30 days'), value: '30 Days' },
]

const canCreate = computed(
	() =>
		!!newLabel.value.trim() && !!newGeography.value && isValidCap(newCap.value),
)

const create = async (): Promise<void> => {
	if (!canCreate.value) return

	creating.value = true
	const created = await runCreate(() =>
		createApiKey({
			label: newLabel.value.trim(),
			geography: newGeography.value,
			cap: Number(newCap.value),
			expiry: newExpiry.value === 'Never' ? undefined : newExpiry.value,
		}),
	)
	creating.value = false
	if (created) createOpen.value = false
}

const capsOpen = ref(false)
// The one key the dialog is open for, from its row; blank is every live key.
const capsOnly = ref('')
// Keys with no cap yet lead: Save waits on them, so they must not sit on a later page.
const capKeys = computed(() =>
	activeKeys.value
		.filter((key) => !capsOnly.value || key.name === capsOnly.value)
		.sort((a, b) => Number(a.cap >= 1) - Number(b.cap >= 1)),
)
const {
	query: capsQuery,
	page: capsPage,
	matches: capMatches,
	pageCount: capsPageCount,
	rows: capRows,
} = usePagedSearch(() => capKeys.value)
const capValues = ref<Record<string, string>>({})
const { message: capsError, run: runCaps } = useLatestFailure(
	GENERIC_ERROR_MESSAGE,
	[capsOpen, () => JSON.stringify(capValues.value)],
)
const committedTotal = computed(() =>
	apiKeys.value.reduce(
		(sum, key) =>
			sum +
			(key.status === 'active'
				? Math.max(Number(capValues.value[key.name]) || 0, key.month_spent)
				: key.month_spent),
		0,
	),
)
const capsOverLimit = computed(
	() =>
		committedTotal.value > (spend.value?.spend_limit ?? 0) &&
		committedTotal.value > (spend.value?.committed ?? 0),
)
const isValidCap = (value: string): boolean =>
	Number.isInteger(Number(value)) && Number(value) >= 1
const capsInvalid = computed(() =>
	capKeys.value.some((key) => !isValidCap(capValues.value[key.name])),
)

const openCaps = (only = ''): void => {
	capsOnly.value = only
	capValues.value = Object.fromEntries(
		activeKeys.value.map((key) => [key.name, String(key.cap)]),
	)
	capsQuery.value = ''
	capsPage.value = 1
	capsOpen.value = true
}

const saveCaps = async (): Promise<void> => {
	const changed = Object.fromEntries(
		capKeys.value
			.filter((key) => Number(capValues.value[key.name]) !== key.cap)
			.map((key) => [key.name, Number(capValues.value[key.name])]),
	)
	const saved = await runCaps(async () => {
		if (Object.keys(changed).length) await setCaps(changed)
	})
	if (saved) capsOpen.value = false
}

const helpOpen = ref(false)
const helpGeography = computed({
	get: () => modelsGeography.value,
	set: (name: string) => loadModels(name).catch(reportError),
})
const helpGatewayUrl = computed(
	() =>
		geographies.value.find((g) => g.name === helpGeography.value)?.endpoint ??
		'',
)

const openHelp = (): void => {
	if (!mintable.value.some((g) => g.name === helpGeography.value))
		helpGeography.value =
			mintable.value.find((g) => g.is_default)?.name ??
			mintable.value[0]?.name ??
			''
	helpOpen.value = true
}

defineExpose({ openCreate, openHelp })

const revokeTarget = ref<AIApiKey | null>(null)
const revokeError = ref('')

const revoke = async (key: AIApiKey): Promise<void> => {
	revokeError.value = ''
	try {
		await revokeApiKey(key.name)
		revokeTarget.value = null
	} catch (e) {
		revokeError.value = getErrorMessage(e)
	}
}

const geographyDescription = __(
	"Where the key's requests are served. It cannot be changed later: create another key for another geography.",
)
const saveSpendingCapsErrorTitle = __("Couldn't save the spending caps")
const revokePrepaidText = __(
	"Revoke {0}? Any app using it stops working within a few minutes and its cap frees room for another key. This can't be undone.",
)
const revokeText = __(
	"Revoke {0}? Any app using it stops working within a few minutes. This can't be undone.",
)
</script>

<template>
	<section>
		<Teleport v-if="active" defer to="#ai-tab-controls">
			<div class="flex items-center gap-3">
				<TextInput
					v-if="searchable"
					v-model="query"
					class="w-56"
					:placeholder="__('Search keys')"
					:aria-label="__('Search keys by title')"
				>
					<template #prefix>
						<span
							class="lucide-search size-4 text-ink-gray-5"
							aria-hidden="true"
						/>
					</template>
				</TextInput>

				<Button
					v-if="canSetCaps"
					:label="__('Set caps')"
					icon-left="lucide-wallet"
					@click="openCaps()"
				/>
			</div>
		</Teleport>

		<LoadingText v-if="apiKeysLoading && !apiKeys.length" :lines="3" />

		<div
			v-else-if="apiKeysError && !apiKeys.length"
			class="flex items-center justify-between gap-3 rounded-5 border border-outline-gray-1 px-4 py-3"
		>
			<p class="text-p-sm text-ink-gray-6">
				{{ getErrorMessage(apiKeysError, "Couldn't load your keys.") }}
			</p>
			<Button :label="__('Retry')" @click="loadApiKeys" />
		</div>

		<div
			v-else-if="!apiKeys.length"
			class="flex flex-wrap items-center justify-between gap-3 rounded-5 border border-dashed border-outline-gray-2 px-4 py-3"
		>
			<p class="text-p-sm text-ink-gray-6">
				{{ __('No keys yet. Create one to call the models from your own apps.') }}
			</p>
			<Button
				v-if="canManage"
				:label="__('Create key')"
				icon-left="lucide-plus"
				:disabled="ai?.key_handover_pending"
				@click="openCreate"
			/>
		</div>

		<p
			v-else-if="!visibleKeys.length"
			class="rounded-5 border border-dashed border-outline-gray-2 px-4 py-3 text-p-sm text-ink-gray-6"
		>
			{{ __('No key is named that. Try another name, or clear the search.') }}
		</p>

		<table v-else class="w-full border-separate border-spacing-0 text-left">
			<thead>
				<tr class="text-sm text-ink-gray-5">
					<th scope="col" class="pb-2 font-normal">{{ __('Name') }}</th>
					<th scope="col" class="hidden w-32 pb-2 font-normal sm:table-cell">
						{{ __('Geography') }}
					</th>
					<th scope="col" class="hidden w-32 pb-2 font-normal md:table-cell">
						{{ __('Created') }}
					</th>
					<th scope="col" class="hidden w-32 pb-2 font-normal xl:table-cell">
						{{ __('Last used') }}
					</th>
					<th scope="col" class="hidden w-32 pb-2 font-normal lg:table-cell">
						{{ __('Expires') }}
					</th>
					<th v-if="prepaid" scope="col" class="w-36 pb-2 font-normal">
						{{ __('This month') }}
					</th>
					<th scope="col" class="w-10 pb-2">
						<span class="sr-only">{{ __('Actions') }}</span>
					</th>
				</tr>
			</thead>

			<tbody>
				<tr
					v-for="key in pagedKeys"
					:key="key.name"
					:class="key.status === 'revoked' && 'text-ink-gray-5'"
				>
					<td class="border-t border-outline-gray-1 py-2.5 pr-3">
						<span class="flex min-w-0 items-center gap-2">
							<span
								class="truncate text-base-medium"
								:class="key.status === 'active' && 'text-ink-gray-9'"
							>
								{{ key.title }}
							</span>
							<Badge v-if="key.status === 'revoked'" :label="__('Revoked')" />
						</span>
						<span
							class="mt-0.5 flex flex-wrap items-baseline gap-x-2 text-xs text-ink-gray-5"
						>
							<span class="whitespace-nowrap font-mono">{{ key.masked }}</span>
							<Tooltip
								v-if="key.status === 'active' && key.expires_at"
								:text="formatDateTime(key.expires_at)"
							>
								<span class="whitespace-nowrap lg:hidden">
									{{ __('Expires {0}', [formatCalendarDate(key.expires_at)]) }}
								</span>
							</Tooltip>
						</span>
					</td>

					<td
						class="hidden border-t border-outline-gray-1 py-2.5 pr-3 text-sm sm:table-cell"
						:class="key.status === 'active' && 'text-ink-gray-6'"
					>
						<Tooltip :text="key.gateway_url">
							<span>{{ geographyLabel(key.geography) }}</span>
						</Tooltip>
					</td>

					<td
						class="hidden border-t border-outline-gray-1 py-2.5 pr-3 text-sm md:table-cell"
						:class="key.status === 'active' && 'text-ink-gray-6'"
					>
						<Tooltip :text="formatDateTime(key.creation)">
							<span>{{ formatCalendarDate(key.creation) }}</span>
						</Tooltip>
					</td>

					<td
						class="hidden border-t border-outline-gray-1 py-2.5 pr-3 text-sm xl:table-cell"
						:class="key.status === 'active' && 'text-ink-gray-6'"
					>
						<Tooltip
							v-if="key.last_used"
							:text="__('The last day (UTC) this key was used, as of {0}.', [asOf])"
						>
							<span>{{ lastUsed(key) }}</span>
						</Tooltip>
						<template v-else>—</template>
					</td>

					<td
						class="hidden border-t border-outline-gray-1 py-2.5 pr-3 text-sm lg:table-cell"
						:class="key.status === 'active' && 'text-ink-gray-6'"
					>
						<template v-if="key.status === 'revoked'">—</template>
						<Tooltip
							v-else-if="key.expires_at"
							:text="formatDateTime(key.expires_at)"
						>
							<span>{{ formatCalendarDate(key.expires_at) }}</span>
						</Tooltip>
						<template v-else>{{ __('Never') }}</template>
					</td>

					<td v-if="prepaid" class="border-t border-outline-gray-1 py-2.5 pr-3">
						<template v-if="key.status === 'active'">
							<Tooltip
								v-if="!key.cap"
								:text="__('Refused until it gets a monthly cap.')"
							>
								<Badge theme="orange" :label="__('No cap yet')" />
							</Tooltip>
							<Tooltip
								v-else
								:text="
									isCapReached(key)
										? __('Cap reached: refused until the month ends or the cap is raised.')
										: __('Spent this month of its {0} monthly cap.', [usd(key.cap)])
								"
							>
								<div>
									<div class="text-sm tabular-nums text-ink-gray-5">
										<span class="text-ink-gray-9"
											>{{ usd(key.month_spent) }}</span
										>
										/ {{ usd(key.cap) }}
									</div>
									<div
										class="mt-1.5 h-1 w-full overflow-hidden rounded-full bg-surface-gray-2"
										role="meter"
										:aria-valuenow="key.month_spent"
										aria-valuemin="0"
										:aria-valuemax="key.cap"
										:aria-label="__('{0}: spent this month of its cap', [key.title])"
									>
										<span
											class="block h-full rounded-full transition-[width] duration-300 ease-out"
											:class="capBarClass(key)"
											:style="{ width: `${capPercent(key)}%` }"
										/>
									</div>
								</div>
							</Tooltip>
						</template>
						<span v-else class="text-sm tabular-nums">
							{{ usd(key.month_spent) }}
						</span>
					</td>

					<td class="border-t border-outline-gray-1 py-2.5 text-right">
						<RowActionsMenu
							v-if="canManage && key.status === 'active'"
							:options="rowActions(key)"
							:label="__('Actions for {0}', [key.title])"
							:busy="busyKey === key.name"
						/>
					</td>
				</tr>
			</tbody>
		</table>

		<p
			v-if="keyLimits.length && apiKeys.length"
			class="mt-3 flex flex-wrap items-center gap-x-2 text-p-xs text-ink-gray-5"
		>
			{{ __('Every key is limited to') }}
			<template v-for="(chip, index) in keyLimits" :key="chip.key">
				<span v-if="index" aria-hidden="true">·</span>
				<Tooltip :text="chip.text">
					<span class="tabular-nums text-ink-gray-7">{{ chip.label }}</span>
				</Tooltip>
			</template>
		</p>

		<ListViewPagination
			v-if="pageCount > 1"
			class="mt-3"
			:page="page"
			:page-count="pageCount"
			:page-size="PAGE_SIZE"
			:can-previous="page > 1"
			:can-next="page < pageCount"
			:show-page-size="false"
			:count-text="`${visibleKeys.length} keys`"
			@first="page = 1"
			@previous="page--"
			@next="page++"
			@last="page = pageCount"
		/>
	</section>

	<Dialog v-model="helpOpen" :title="__('How to call the models')" size="2xl">
		<template #default>
			<div class="space-y-4">
				<div class="flex items-start justify-between gap-4">
					<p class="text-p-sm text-ink-gray-6">
						{{ __("A key works in its own geography, on both surfaces: point the OpenAI or the Anthropic SDK at that geography's base URL and use it as you would with the vendor.") }}
					</p>
					<Select
						v-model="helpGeography"
						class="w-fit shrink-0"
						:options="geographyOptions"
						:aria-label="__('Geography')"
					>
						<template #prefix>
							<span class="text-ink-gray-5">{{ __('Geography') }}</span>
						</template>
					</Select>
				</div>
				<div v-if="modelsLoading" class="flex justify-center py-8">
					<Spinner class="size-5 text-ink-gray-5" />
				</div>
				<Quickstart v-else :gateway-url="helpGatewayUrl" :models="models" />
			</div>
		</template>
	</Dialog>

	<Dialog v-model="createOpen" :title="__('Create API key')" size="xl">
		<template #default>
			<div class="space-y-4">
				<TextInput
					v-model="newLabel"
					:label="__('Title')"
					required
					:placeholder="__('e.g. n8n prod')"
					:description="__('A name to recognise this key by. New keys can take a few minutes to start working.')"
					@keyup.enter="create"
				/>
				<Select
					v-model="newGeography"
					:label="__('Geography')"
					:options="geographyOptions"
					required
					:description="geographyDescription"
				/>
				<TextInput
					v-model="newCap"
					type="number"
					min="1"
					step="1"
					:label="__('Cap (USD)')"
					required
					:placeholder="__('e.g. 10')"
					:description="__('What this key may spend each month.')"
					@keyup.enter="create"
				/>
				<Select
					v-model="newExpiry"
					:label="__('Expires after')"
					:options="expiryOptions"
					:description="__('The key stops working this long after it is created. It cannot be changed later.')"
				/>
			</div>
			<p v-if="createError" class="mt-2 text-p-sm text-ink-red-6">
				{{ createError }}
			</p>
		</template>
		<template #actions>
			<div class="flex items-center justify-end gap-3">
				<p v-if="prepaid" class="mr-auto text-p-sm text-ink-gray-5">
					{{ __("Caps and this month's spend take up {0} of your plan's {1} a month, as of {2}.", [usd(spend?.committed ?? 0), usd(spend?.spend_limit ?? 0), asOf]) }}
				</p>
				<Button
					variant="solid"
					:label="__('Create')"
					:loading="creating"
					:disabled="!canCreate"
					@click="create"
				/>
			</div>
		</template>
	</Dialog>

	<Dialog
		v-model="capsOpen"
		:title="capsOnly ? __('Set cap') : __('Set caps')"
		size="2xl"
	>
		<template #default>
			<Alert
				v-if="capsError"
				class="mb-4"
				theme="red"
				:title="saveSpendingCapsErrorTitle"
				:description="capsError"
			/>
			<TextInput
				v-if="capKeys.length > PAGE_SIZE"
				v-model="capsQuery"
				class="mb-4"
				:placeholder="__('Search keys')"
				:aria-label="__('Search keys by title')"
			>
				<template #prefix>
					<span
						class="lucide-search size-4 text-ink-gray-5"
						aria-hidden="true"
					/>
				</template>
			</TextInput>
			<p v-if="!capRows.length" class="py-3 text-p-sm text-ink-gray-6">
				{{ __('No key is named that. Try another name, or clear the search.') }}
			</p>
			<div
				v-else
				class="mb-2 grid grid-cols-[2fr_1fr_1fr_1fr] gap-3 text-sm-medium text-ink-gray-6"
				aria-hidden="true"
			>
				<span class="min-w-0">{{ __('Key') }}</span>
				<span class="text-center">{{ __('Geography') }}</span>
				<span class="text-center">{{ __('Spent this month') }}</span>
				<span>{{ __('Cap (USD)') }}</span>
			</div>
			<div class="space-y-3">
				<div
					v-for="(key, index) in capRows"
					:key="key.name"
					class="grid grid-cols-[2fr_1fr_1fr_1fr] items-center gap-3"
				>
					<div class="min-w-0 truncate text-base text-ink-gray-8">
						{{ key.title }}
					</div>
					<span class="min-w-0 truncate text-center text-base text-ink-gray-7">
						{{ geographyLabel(key.geography) }}
					</span>
					<span class="text-center text-base tabular-nums text-ink-gray-7">
						{{ usd(key.month_spent) }}
					</span>
					<TextInput
						v-model="capValues[key.name]"
						type="number"
						min="1"
						step="1"
						:placeholder="__('e.g. 10')"
						:autofocus="index === 0"
						:aria-label="__('Monthly cap for {0} (USD)', [key.title])"
						:disabled="capsSaving"
						@keyup.enter="saveCaps"
					/>
				</div>
			</div>
			<ListViewPagination
				v-if="capsPageCount > 1"
				class="mt-3"
				:page="capsPage"
				:page-count="capsPageCount"
				:page-size="PAGE_SIZE"
				:can-previous="capsPage > 1"
				:can-next="capsPage < capsPageCount"
				:show-page-size="false"
				:count-text="`${capMatches.length} keys`"
				@first="capsPage = 1"
				@previous="capsPage--"
				@next="capsPage++"
				@last="capsPage = capsPageCount"
			/>
			<p class="mt-4 text-p-sm text-ink-gray-5">
				{{ __('Every key needs a cap of at least $1. Spend is as of {0}: The live figure is checked when you save.', [asOf]) }}
			</p>
		</template>
		<template #actions>
			<div class="flex items-center justify-between gap-3">
				<p
					class="max-w-sm text-p-sm"
					:class="capsOverLimit ? 'text-ink-red-6' : 'text-ink-gray-5'"
					aria-live="polite"
				>
					{{ __("{0} of your plan's {1} a month, caps and this month's spend together, as of {2}", [usd(committedTotal), usd(spend?.spend_limit ?? 0), asOf]) }}
				</p>
				<div class="flex items-center gap-2">
					<Button
						:label="__('Cancel')"
						:disabled="capsSaving"
						@click="capsOpen = false"
					/>
					<Button
						variant="solid"
						:label="capsOnly ? __('Save cap') : __('Save caps')"
						:loading="capsSaving"
						:disabled="capsInvalid || capsOverLimit"
						@click="saveCaps"
					/>
				</div>
			</div>
		</template>
	</Dialog>

	<ConfirmDialog
		v-model:target="revokeTarget"
		:title="__('Revoke API key')"
		:confirm-label="__('Revoke')"
		theme="red"
		:loading="busyKey === revokeTarget?.name"
		:error="revokeError"
		@confirm="revoke"
		@after-leave="revokeError = ''"
	>
		<template v-if="revokeTarget">
			<p class="text-p-base text-ink-gray-7">
				<TranslatedText
					:text="
						prepaid
							? revokePrepaidText
							: revokeText
					"
				>
					<template #0>
						<span class="text-base-semibold text-ink-gray-9"
							>{{ revokeTarget.title }}</span
						>
					</template>
				</TranslatedText>
			</p>
		</template>
	</ConfirmDialog>
</template>
