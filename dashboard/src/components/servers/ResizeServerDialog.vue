<script setup lang="ts">
import {
	Alert,
	Button,
	Dialog,
	LoadingIndicator,
	Radio,
	RadioGroup,
	Skeleton,
	Tabs,
} from 'frappe-ui'
import { computed, ref, toRef } from 'vue'
import { useRouter } from 'vue-router'
import DialogScrollList from '@/components/common/DialogScrollList.vue'
import PlanGroup from '@/components/servers/PlanGroup.vue'
import SeeTiersLink from '@/components/servers/SeeTiersLink.vue'
import TrialUpgradePanel from '@/components/servers/TrialUpgradePanel.vue'
import { useResizeServer } from '@/composables/useResizeServer'
import { useServerMapData } from '@/composables/useServerMapData'
import { useServers, type VirtualMachineRow } from '@/composables/useServers'
import { useTrialConversion } from '@/composables/useTrialConversion'
import { configSpecs } from '@/lib/composed'
import { __ } from '@/lib/translate'
import { formatGb } from '@/lib/units'

interface Props {
	server: VirtualMachineRow | null
}

const props = defineProps<Props>()
const model = defineModel<boolean>('open', { default: false })
const emit = defineEmits<{ resized: [] }>()

const {
	configCall,
	resizeCall,
	plansLoading,
	resizable,
	trial,
	trialPlans,
	starting,
	nothingToShow,
	resizeError,
	needsBilling,
	losesLockedRate,
	lock,
	hasTabs,
	activeTab,
	classTabs,
	currentDisk,
	currentPlanKey,
	groups,
	howToFit,
	canSeeTiers,
	designableProfile,
	rateCard,
	available,
	currency,
	capacity,
	initialFor,
	selectedPlan,
	composedConfig,
	flatPresets,
	flatProfile,
	computeOnly,
	currentPrice,
	totalPrice,
	totalShape,
	selectionError,
	canConfirm,
	optionsError,
	reloadOptions,
	downtimeNote,
	changed,
	confirm,
} = useResizeServer(toRef(props, 'server'), model, {
	close: () => (model.value = false),
	resized: () => emit('resized'),
})

const { convertedPlan, awaitConversion } = useTrialConversion(
	trial,
	() => configCall.reload(),
	model,
)

const trialPanel = ref<InstanceType<typeof TrialUpgradePanel> | null>(null)

// A kept trial comes here to get its site back, so the end of the conversion leads to it.
const { sites } = useServerMapData()
const { opening, openSite } = useServers()
const convertedSite = computed(() =>
	sites.value.find((row) => row.server === props.server?.name),
)
const openSiteAction = computed(() => {
	const site = convertedSite.value
	if (!site) return undefined

	return {
		label: __('Open my site'),
		variant: 'solid' as const,
		loading: opening.value === site.name,
		onClick: () => openSite(site.name),
	}
})

const router = useRouter()
const billingAction = computed(() =>
	needsBilling.value
		? {
				label: __('Open Billing'),
				variant: 'solid' as const,
				onClick: () => {
					model.value = false
					router.push({ name: 'Billing' })
				},
			}
		: undefined,
)

const open = computed({
	get: () => model.value,
	set: (value: boolean) => {
		if (!value && !resizeCall.loading) model.value = false
	},
})

const loadResizeOptionsErrorTitle = __("Couldn't load resize options")
const resizeServerErrorTitle = __("Couldn't resize the server")
const useSizeErrorTitle = __("Can't use this size")

// A signup customer sees this dialog only to keep or upgrade the site, until it runs its paid plan.
const dialogTitle = computed(() => {
	if (trial.value || starting.value || convertedPlan.value)
		return __('Upgrade from free trial')
	return __('Resize server')
})

function getConvertedPlanTitle(plan: string): string {
	return __("You're on the {0} plan", [plan])
}
</script>

<template>
	<Dialog v-model="open" :title="dialogTitle" size="3xl">
		<template #default>
			<!-- Keep the dialog stable while Central accepts the resize request. -->
			<div
				v-if="resizeCall.loading"
				class="flex flex-col items-center gap-3 py-10 text-center"
			>
				<LoadingIndicator class="h-6 w-6 text-ink-gray-5" />
				<p class="text-p-base-medium text-ink-gray-8">
					{{ __('Starting resize…') }}
				</p>
				<p class="max-w-xs text-p-sm text-ink-gray-5">
					{{ __('Follow progress in the server list.') }}
				</p>
			</div>
			<div
				v-else-if="(configCall.loading && !trial && !starting) || plansLoading"
				class="space-y-4"
				aria-busy="true"
				:aria-label="__('Loading resize options')"
			>
				<div class="space-y-2">
					<Skeleton class="h-4 w-full rounded-4" />
					<Skeleton class="h-4 w-2/3 rounded-4" />
				</div>
				<div class="grid gap-3 sm:grid-cols-2">
					<Skeleton v-for="index in 2" :key="index" class="h-16 rounded-6" />
				</div>
				<div class="grid gap-3 sm:grid-cols-3">
					<Skeleton v-for="index in 6" :key="index" class="h-24 rounded-6" />
				</div>
			</div>
			<div v-else-if="optionsError" class="space-y-3">
				<Alert
					theme="red"
					:title="loadResizeOptionsErrorTitle"
					:description="optionsError"
				/>
				<Button :label="__('Retry')" @click="reloadOptions" />
			</div>
			<TrialUpgradePanel
				v-else-if="trial"
				ref="trialPanel"
				:trial="trial"
				:plans="trialPlans"
				:checking="configCall.loading"
				:server-id="server?.resource_id ?? ''"
				@check="awaitConversion"
			/>
			<Alert
				v-else-if="starting"
				theme="blue"
				:title="__('Your payment method is confirmed')"
				:description="__('We are moving your server to its paid plan. This takes a few minutes, then the plans show here.')"
			/>
			<p
				v-else-if="!resizable || nothingToShow"
				class="text-p-sm text-ink-gray-5"
			>
				{{ __("This server can't be resized right now.") }}
			</p>
			<div v-else class="flex max-h-[calc(100vh-14rem)] flex-col gap-4">
				<Alert
					v-if="convertedPlan"
					theme="green"
					:title="getConvertedPlanTitle(convertedPlan.title)"
					:description="__('Your site is open again and billing has started. You can also choose a bigger size below.')"
					:primary-action="openSiteAction"
				/>
				<Alert
					v-if="resizeError"
					theme="red"
					:title="resizeServerErrorTitle"
					:description="resizeError"
					:primary-action="billingAction"
				/>
				<Alert
					v-if="losesLockedRate && lock"
					theme="amber"
					:title="__('Resizing will change your rate')"
					:description="__('Resizing uses today’s rates. Your current rate cannot be restored.')"
				/>

				<p class="text-p-sm text-ink-gray-7">
					{{ __('Choose a new CPU and memory size. You can also increase storage, but you cannot reduce it later.') }}
				</p>
				<RadioGroup v-model="computeOnly" padded>
					<template #label>
						<span class="text-sm-medium text-ink-gray-9"
							>{{ __('Storage') }}</span
						>
					</template>
					<Radio
						:value="true"
						:label="__('Keep current {0} GB disk size', [formatGb(currentDisk)])"
					/>
					<Radio :value="false" :label="__('Increase storage')">
						<template #description>
							<strong class="text-p-sm-medium text-ink-amber-7">
								{{ __('Disk size cannot be decreased later.') }}
							</strong>
						</template>
					</Radio>
				</RadioGroup>
				<div class="flex items-center justify-between gap-3 text-p-sm">
					<p class="text-ink-gray-6">{{ __('Prices include storage.') }}</p>
					<SeeTiersLink v-if="canSeeTiers" />
				</div>

				<Tabs v-if="hasTabs" v-model="activeTab" :tabs="classTabs">
					<template #tab-panel="{ tab }">
						<DialogScrollList class="mt-4">
							<PlanGroup
								:omit-disk="computeOnly"
								:min-disk="computeOnly ? undefined : currentDisk"
								:current-disk="currentDisk"
								:current-plan="currentPlanKey"
								:presets="groups[tab.value] ?? []"
								:how-to-fit="howToFit"
								:profile="designableProfile(String(tab.value))"
								:rate-card="rateCard"
								:available="available ?? 0"
								:currency="currency ?? 'USD'"
								:capacity="capacity"
								:initial="initialFor(designableProfile(String(tab.value)))"
								v-model:selected-plan="selectedPlan"
								v-model:composed-config="composedConfig"
							/>
						</DialogScrollList>
					</template>
				</Tabs>
				<DialogScrollList v-else fill>
					<PlanGroup
						:omit-disk="computeOnly"
						:min-disk="computeOnly ? undefined : currentDisk"
						:current-disk="currentDisk"
						:current-plan="currentPlanKey"
						:presets="flatPresets"
						:how-to-fit="howToFit"
						:profile="flatProfile"
						:rate-card="rateCard"
						:available="available ?? 0"
						:currency="currency ?? 'USD'"
						:capacity="capacity"
						:initial="initialFor(flatProfile)"
						v-model:selected-plan="selectedPlan"
						v-model:composed-config="composedConfig"
					/>
				</DialogScrollList>
				<Alert
					v-if="changed && selectionError"
					theme="red"
					:title="useSizeErrorTitle"
					:description="selectionError"
				/>
				<div
					v-if="totalShape && changed"
					class="space-y-2 border-t border-outline-gray-2 pt-4"
					aria-live="polite"
				>
					<p class="text-sm-medium text-ink-gray-9">
						{{ __('After resizing') }}
					</p>
					<p class="text-p-sm text-ink-gray-7">{{ configSpecs(totalShape) }}</p>
					<p class="text-p-sm text-ink-gray-6">
						{{ __('{0} Your files are kept.', [downtimeNote]) }}
					</p>
				</div>
			</div>
		</template>
		<template #actions>
			<div v-if="starting" class="flex justify-end">
				<Button
					:label="__('Check again')"
					:loading="configCall.loading"
					@click="configCall.reload()"
				/>
			</div>
			<div v-else-if="trial && trialPanel" class="flex justify-end">
				<Button
					v-if="trial.can_keep"
					variant="solid"
					icon-left="lucide-play"
					:label="__('Upgrade from trial')"
					:disabled="!trialPanel?.canContinue"
					:loading="trialPanel?.saving"
					@click="trialPanel?.choosePlan()"
				/>
				<Button
					v-else-if="trial.held"
					variant="solid"
					:label="__('Use this plan')"
					:disabled="!trialPanel?.canContinue"
					:loading="trialPanel?.saving || configCall.loading"
					@click="trialPanel?.choosePlan()"
				/>
				<Button
					v-else-if="trialPanel?.methodAdded"
					:label="__('Check again')"
					:loading="configCall.loading"
					@click="configCall.reload()"
				/>
				<Button
					v-else
					variant="solid"
					icon-left="lucide-credit-card"
					:label="__('Add payment method')"
					:disabled="!trialPanel?.canContinue"
					:loading="trialPanel?.saving"
					@click="trialPanel?.addMethod()"
				/>
			</div>
			<div
				v-else-if="resizable && !resizeCall.loading"
				class="flex items-center justify-end gap-4"
			>
				<p v-if="totalPrice" class="text-p-sm text-ink-gray-6">
					{{ currentPrice }}
					<span
						class="lucide-arrow-right mx-1 inline-block size-3.5 align-[-2px]"
						:aria-label="__('to')"
					/>
					<span class="text-p-sm-medium text-ink-gray-9">{{ totalPrice }}</span>
				</p>
				<Button
					variant="solid"
					:label="__('Resize')"
					:disabled="!canConfirm"
					@click="confirm"
				/>
			</div>
		</template>
	</Dialog>
</template>
