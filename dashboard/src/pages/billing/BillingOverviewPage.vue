<script setup lang="ts">
import { Alert, ScrollArea } from 'frappe-ui'
import { computed, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import BillReceipt from '@/components/billing/BillReceipt.vue'
import BreakdownCard from '@/components/billing/BreakdownCard.vue'
import CollectionActionBanner from '@/components/billing/CollectionActionBanner.vue'
import CycleBreakdownPanel from '@/components/billing/CycleBreakdownPanel.vue'
import EditBillingProfileDialog from '@/components/billing/EditBillingProfileDialog.vue'
import GstStateBanner from '@/components/billing/GstStateBanner.vue'
import GstStatusBanner from '@/components/billing/GstStatusBanner.vue'
import LimitsCard from '@/components/billing/LimitsCard.vue'
import OutstandingAlert from '@/components/billing/OutstandingAlert.vue'
import PaymentSchedulePanel from '@/components/billing/PaymentSchedulePanel.vue'
import PaymentsPanel from '@/components/billing/PaymentsPanel.vue'
import ProjectsPanel from '@/components/billing/ProjectsPanel.vue'
import ReplaceCardBanner from '@/components/billing/ReplaceCardBanner.vue'
import SpendCard from '@/components/billing/SpendCard.vue'
import SubscriptionsCard from '@/components/billing/SubscriptionsCard.vue'
import TiersPanel from '@/components/billing/TiersPanel.vue'
import TrialBillingBanner from '@/components/billing/TrialBillingBanner.vue'
import WalletHistoryPanel from '@/components/billing/WalletHistoryPanel.vue'
import ResizeServerDialog from '@/components/servers/ResizeServerDialog.vue'
import TopupDialog from '@/components/TopupDialog.vue'
import { useBillingOverview } from '@/composables/useBillingOverview'
import { useBillingReports } from '@/composables/useBillingReports'
import { useBillingSetup } from '@/composables/useBillingSetup'
import { useCapabilities } from '@/composables/useCapabilities'
import { useServerMapData } from '@/composables/useServerMapData'
import { sessionReady, useSession } from '@/composables/useSession'
import { fetchBillingSetup } from '@/data/billingSetup'
import { parseTopupAmount } from '@/lib/topupAmount'

const { complete, profile, setupDialogOpen, requireSetup } = useBillingSetup()
// Until the profile loads `complete` is false, so the banner waits for it.
const needsDetails = computed(() => !!profile.value && !complete.value)
const { currency, reloadMoney } = useBillingOverview()

const reports = useBillingReports()
// The Spend range filters `reports`; what is owed must not change with it.
const standing = useBillingReports({ statementOnly: true })
const standingFailed = computed(() =>
	Boolean(standing.statement.error && !standing.statement.data),
)

const outstanding = computed(() => {
	const statement = standing.statement.data

	return (
		Number(statement?.closing_outstanding ?? 0) +
		Number(statement?.opening_outstanding ?? 0)
	)
})

type Tray = 'wallet' | 'cycle' | 'schedule' | 'projects' | 'tiers' | null

const tray = ref<Tray>(null)

const trayModel = (name: Exclude<Tray, null>) =>
	computed({
		get: () => tray.value === name,
		set: (open: boolean) => {
			tray.value = open ? name : null
		},
	})

const showWalletHistory = trayModel('wallet')
const showCycleBreakdown = trayModel('cycle')
const showSchedule = trayModel('schedule')
const showProjects = trayModel('projects')
const showTiers = trayModel('tiers')

const showTopup = ref(false)
const topupAmount = ref<number>()

// The trial's Upgrade dialog opens here, so the customer stays on Billing.
const { servers } = useServerMapData()
const upgradeServerName = ref<string | null>(null)
const upgradeServer = computed(
	() =>
		servers.value.find((row) => row.name === upgradeServerName.value) ?? null,
)
const showUpgrade = computed({
	get: () => !!upgradeServer.value,
	set: (open: boolean) => {
		if (!open) upgradeServerName.value = null
	},
})

const onAddCredits = (amount?: number) => {
	topupAmount.value = amount
	if (requireSetup()) showTopup.value = true
}

// A top-up reminder links here with the amount; billing managers get the dialog.
const route = useRoute()
const router = useRouter()
const { activeTeam } = useSession()
const { canManageBilling, reload: reloadCapabilities } = useCapabilities()

async function openTopupLink(value: unknown) {
	await sessionReady
	const { topup: _topup, ...query } = route.query
	router.replace({ query })
	const amount = parseTopupAmount(value)
	if (!amount || !activeTeam.value) return
	await Promise.all([fetchBillingSetup(activeTeam.value), reloadCapabilities()])
	if (canManageBilling.value) onAddCredits(amount)
}

watch(
	() => route.query.topup,
	(value) => {
		if (value !== undefined) void openTopupLink(value)
	},
	{ immediate: true },
)
</script>

<template>
	<div class="relative flex h-full min-h-0">
		<ScrollArea class="min-w-0 flex-1">
			<div
				class="grid auto-rows-max grid-cols-1 content-start gap-4 p-4 pb-24 [container-type:inline-size]"
			>
				<Alert
					v-if="standingFailed"
					title="Couldn't check for unpaid invoices"
					:primary-action="{ label: 'Retry', onClick: standing.reload }"
				/>

				<OutstandingAlert
					v-else
					:statement="standing.statement.data ?? null"
					:attempts="reports.attempts.data ?? null"
				/>
				<Alert
					v-if="needsDetails"
					theme="amber"
					title="Add your billing details"
					description="Currency, legal name, and address are needed to add credit, save a payment method, and provision servers."
					:primary-action="{ label: 'Add billing details', onClick: () => { setupDialogOpen = true } }"
				/>
				<CollectionActionBanner
					:hide-top-up="standing.statementLoading.value || standingFailed || outstanding > 0"
					@add-credit="onAddCredits"
				/>

				<TrialBillingBanner @upgrade="upgradeServerName = $event" />
				<ReplaceCardBanner />
				<GstStatusBanner @edit="setupDialogOpen = true" />
				<GstStateBanner @edit="setupDialogOpen = true" />

				<div class="grid gap-4 lg:grid-cols-2 xl:grid-cols-3">
					<BillReceipt @open="showCycleBreakdown = true" />

					<BreakdownCard />

					<PaymentsPanel
						:outstanding="outstanding"
						:wallet-active="showWalletHistory"
						@open-schedule="showSchedule = true"
						@open-wallet="showWalletHistory = true"
						@add-credit="onAddCredits"
					/>
				</div>

				<SubscriptionsCard @open-projects="showProjects = true" />

				<div class="grid gap-4 xl:grid-cols-3">
					<SpendCard :reports="reports" class="xl:col-span-2" />

					<LimitsCard @open-tiers="showTiers = true" />
				</div>
			</div>
		</ScrollArea>

		<WalletHistoryPanel v-model:open="showWalletHistory" />
		<CycleBreakdownPanel v-model:open="showCycleBreakdown" />
		<PaymentSchedulePanel v-model:open="showSchedule" />
		<ProjectsPanel v-model:open="showProjects" />
		<TiersPanel v-model:open="showTiers" />
	</div>

	<EditBillingProfileDialog v-model="setupDialogOpen" />
	<TopupDialog
		v-model="showTopup"
		:currency="currency"
		:initial-amount="topupAmount"
		@done="reloadMoney"
	/>
	<ResizeServerDialog
		v-model:open="showUpgrade"
		:server="upgradeServer"
		@resized="reloadMoney"
	/>
</template>
