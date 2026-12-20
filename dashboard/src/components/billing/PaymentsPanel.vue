<script setup lang="ts">
import { Button, dayjs, Skeleton, Tooltip } from 'frappe-ui'
import { computed, ref } from 'vue'
import AddMethodDialog from '@/components/AddMethodDialog.vue'
import BudgetAlertDialog from '@/components/billing/BudgetAlertDialog.vue'
import { useBillingOverview } from '@/composables/useBillingOverview'
import { useBillingSetup } from '@/composables/useBillingSetup'
import { useCapabilities } from '@/composables/useCapabilities'
import { shortDate } from '@/lib/date'
import { type DunningTone, getDunningSteps } from '@/lib/dunning'
import { compactMoney, money } from '@/lib/format'
import { __ } from '@/lib/translate'

interface Props {
	outstanding: number
	walletActive: boolean
}

const BLOCKER_NOTES: Record<string, string> = {
	over_silent_threshold: __('Needs approval'),
	mandate_reauth_pending: __('Approve auto-pay'),
	on_session_mode: __('Paid manually'),
	card_expiring: __('Card expires first'),
}

const props = defineProps<Props>()

defineEmits<{
	openSchedule: []
	openWallet: []
	addCredit: [amount?: number]
}>()

const { nextPayment, credit, forecast, methods, currency, reloadMethods } =
	useBillingOverview()

const { canManageBilling } = useCapabilities()
const { requireSetup } = useBillingSetup()

const loading = computed(
	() =>
		(!nextPayment.data && !nextPayment.error) ||
		(!credit.data && !credit.error),
)

const hasOutstanding = computed(() => props.outstanding > 0)
const dunningSteps = computed(() =>
	hasOutstanding.value ? getDunningSteps(nextPayment.data) : [],
)

const dunningToneClass: Record<DunningTone, string> = {
	neutral: 'text-ink-gray-9',
	warning: 'text-ink-amber-8',
	danger: 'text-ink-red-6',
}

const balance = computed(() => Number(credit.data?.balance ?? 0))
const shortfall = computed(() => Number(forecast.data?.shortfall ?? 0))
const isCovered = computed(
	() => Number(forecast.data?.projected_total ?? 0) > 0 && !shortfall.value,
)
const topupAmount = computed(() => Math.ceil(shortfall.value / 100) * 100)

const primaryMethod = computed(
	() =>
		(methods.data ?? []).find((method) => method.status === 'Active') ??
		methods.data?.[0],
)

const dayAndMonth = (date: string) => dayjs(date).format('D MMM')

const nextPaymentOn = computed(() => {
	const date = nextPayment.data?.charge_on

	return date ? dayAndMonth(date) : '—'
})
const nextPaymentFailed = computed(() =>
	Boolean(nextPayment.error && !nextPayment.data),
)

const budgetAlert = ref(0)
const showBudgetAlert = ref(false)

const alertTone = computed(() => {
	const subtotal = Number(forecast.data?.subtotal ?? 0)

	if (!budgetAlert.value || subtotal < 0.8 * budgetAlert.value)
		return 'text-ink-gray-7'

	return subtotal >= budgetAlert.value ? 'text-ink-red-6' : 'text-ink-amber-8'
})

const walletNote = computed(() => {
	if (isCovered.value) return __('Covers this bill')

	return shortfall.value
		? __('{0} short', [compactMoney(shortfall.value, currency.value)])
		: ''
})

const expiryNote = computed(() => {
	const grant = credit.data?.expiring?.[0]

	if (!grant) return ''

	const date = shortDate(grant.expires_on)

	if (grant.amount >= balance.value) return __('Expires {0}', [date])

	return __('{0} expires {1}', [money(grant.amount, currency.value), date])
})

const blocker = computed(() =>
	!hasOutstanding.value && Number(nextPayment.data?.amount ?? 0) > 0
		? nextPayment.data?.blockers?.[0]
		: undefined,
)

const paymentNote = computed(() => {
	const step = dunningSteps.value.slice(-1)[0]

	if (step)
		return {
			text: nextPayment.data?.suspended_since
				? __('Suspended {0}', [dayAndMonth(step.date)])
				: `${step.label} ${dayAndMonth(step.date)}`,
			tone: dunningToneClass[step.tone],
		}

	return {
		text: BLOCKER_NOTES[blocker.value?.code ?? ''] ?? '',
		tone: 'text-ink-amber-8',
	}
})

const paymentHint = computed(() => {
	if (blocker.value)
		return [blocker.value.title, blocker.value.fix].filter(Boolean).join('. ')

	return dunningSteps.value
		.map((step) => `${step.label} ${dayAndMonth(step.date)}. ${step.hint}`)
		.join(' ')
})

const nextPaymentTone = computed(() => {
	if (nextPaymentFailed.value) return 'text-ink-red-6'

	return blocker.value ? 'text-ink-amber-8' : 'text-ink-gray-9'
})

const listClass = 'mt-2 flex flex-1 flex-col divide-y divide-outline-gray-1'
const rowClass = 'flex flex-1 items-center gap-3 py-2.5'
const iconClass =
	'grid size-7 shrink-0 place-items-center rounded-4 bg-surface-gray-2 text-ink-gray-7'
const labelClass = 'w-full text-sm text-ink-gray-6'
const valueClass =
	'mr-auto flex min-w-0 flex-wrap items-baseline gap-x-2 gap-y-1'

const showAddMethod = ref(false)

const onAddMethod = () => {
	if (requireSetup()) showAddMethod.value = true
}
</script>

<template>
	<section
		class="flex min-w-0 flex-col rounded-6 border border-outline-gray-1.5 bg-surface-base px-4 pt-4"
	>
		<header class="flex h-5 items-center justify-between gap-2">
			<h2 class="text-lg-semibold text-ink-gray-9">{{ __('Payments') }}</h2>

			<Button
				class="-mr-2"
				variant="ghost"
				:label="__('Wallet history')"
				:disabled="walletActive"
				@click="$emit('openWallet')"
			/>
		</header>

		<div v-if="loading" :class="listClass">
			<div v-for="index in 4" :key="index" :class="rowClass">
				<Skeleton class="size-7 rounded-4" />

				<div class="mr-auto flex flex-col gap-2 py-1">
					<Skeleton class="h-3 w-24 rounded-4" />
					<Skeleton class="h-3 w-32 rounded-4" />
				</div>

				<Skeleton class="h-3 w-16 rounded-4" />
			</div>
		</div>

		<dl v-else :class="listClass">
			<div :class="rowClass">
				<span :class="iconClass">
					<span class="lucide-wallet size-4" aria-hidden="true" />
				</span>

				<div :class="valueClass">
					<dt :class="labelClass">{{ __('Wallet balance') }}</dt>

					<Tooltip :text="expiryNote" :disabled="!expiryNote">
						<dd class="text-base-medium tabular-nums text-ink-gray-9">
							{{ money(balance, currency) }}
						</dd>
					</Tooltip>

					<dd
						v-if="walletNote"
						class="text-sm tabular-nums"
						:class="isCovered ? 'text-ink-green-7' : 'text-ink-gray-6'"
					>
						{{ walletNote }}
					</dd>
				</div>

				<Button
					v-if="canManageBilling"
					class="-mr-2"
					variant="ghost"
					:label="__('Add credit')"
					@click="$emit('addCredit', shortfall ? topupAmount : undefined)"
				/>
			</div>

			<div :class="rowClass">
				<span :class="iconClass">
					<span class="lucide-credit-card size-4" aria-hidden="true" />
				</span>

				<div :class="valueClass">
					<dt :class="labelClass">{{ __('Payment method') }}</dt>

					<dd class="min-w-0 truncate text-base text-ink-gray-7">
						{{ primaryMethod ? primaryMethod.display_label || primaryMethod.method_type : __('None saved') }}
					</dd>
				</div>

				<Button
					v-if="!primaryMethod && canManageBilling"
					class="-mr-2"
					variant="ghost"
					:label="__('Add card')"
					@click="onAddMethod"
				/>
			</div>

			<div :class="rowClass">
				<span :class="iconClass">
					<span class="lucide-calendar size-4" aria-hidden="true" />
				</span>

				<div :class="valueClass">
					<dt :class="labelClass">{{ __('Next payment date') }}</dt>

					<dd class="text-base-medium tabular-nums" :class="nextPaymentTone">
						{{ nextPaymentFailed ? __("Couldn't load") : nextPaymentOn }}
					</dd>

					<Tooltip v-if="paymentNote.text" :text="paymentHint">
						<dd class="text-sm tabular-nums" :class="paymentNote.tone">
							{{ paymentNote.text }}
						</dd>
					</Tooltip>
				</div>

				<Button
					v-if="nextPaymentFailed"
					class="-mr-2"
					variant="ghost"
					:label="__('Retry')"
					@click="nextPayment.reload()"
				/>

				<Button
					v-else-if="canManageBilling"
					class="-mr-2"
					variant="ghost"
					:label="__('Change')"
					@click="$emit('openSchedule')"
				/>
			</div>

			<div :class="rowClass">
				<span :class="iconClass">
					<span class="lucide-bell size-4" aria-hidden="true" />
				</span>

				<div :class="valueClass">
					<dt :class="labelClass">{{ __('Budget alert') }}</dt>

					<dd class="text-base tabular-nums" :class="alertTone">
						{{ budgetAlert ? money(budgetAlert, currency) : __('Off') }}
					</dd>
				</div>

				<Button
					v-if="canManageBilling"
					class="-mr-2"
					variant="ghost"
					:label="budgetAlert ? __('Edit') : __('Set alert')"
					@click="showBudgetAlert = true"
				/>
			</div>
		</dl>

		<AddMethodDialog v-model="showAddMethod" @done="reloadMethods" />

		<BudgetAlertDialog
			v-model:open="showBudgetAlert"
			v-model:threshold="budgetAlert"
		/>
	</section>
</template>
