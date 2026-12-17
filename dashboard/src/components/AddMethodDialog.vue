<script setup lang="ts">
import {
	Alert,
	Button,
	Dialog,
	ErrorMessage,
	LoadingText,
	TextInput,
	useCall,
} from 'frappe-ui'
import { computed, nextTick, ref, watch } from 'vue'
import { API, method } from '@/api/methods'
import PaymentNetworkMark from '@/components/PaymentNetworkMark.vue'
import TopupDialog from '@/components/TopupDialog.vue'
import { useAddPaymentMethod } from '@/composables/useAddPaymentMethod'
import { useAddStripeCard } from '@/composables/useAddStripeCard'
import { useBillingOverview } from '@/composables/useBillingOverview'
import { useSession } from '@/composables/useSession'
import { whenTeamReady } from '@/composables/useTeamScope'
import { cardCheckText } from '@/lib/collectionText'
import { getErrorMessage } from '@/lib/feedback'
import { currencySymbol, money } from '@/lib/format'
import { __ } from '@/lib/translate'
import type { PaymentInstrument, PaymentMethodOptions } from '@/types/billing'

const open = defineModel<boolean>({ default: false })
const props = withDefaults(defineProps<{ afterDecline?: boolean }>(), {
	afterDecline: false,
})
const emit = defineEmits<{ done: [res?: unknown] }>()
const { activeTeam } = useSession()

const params = () => ({ team: activeTeam.value! })
const options = useCall<PaymentMethodOptions, { team: string }>({
	url: method(API.paymentMethodOptions),
	params,
	immediate: false,
	refetch: true,
})
// The billing profile is the shared singleton — we only read its phone, so there
// is no need for a second fetch of the same payload.
const { profile } = useBillingOverview()
whenTeamReady(() => {
	options.reload()
})

function done(res?: unknown): void {
	open.value = false
	emit('done', res)
}

const {
	run,
	loading,
	error: gatewayError,
	clearError: clearGatewayError,
} = useAddPaymentMethod({ onDone: done })

// Razorpay opens its own hosted sheet on <body>. Our dialog is a modal with an
// overlay + focus trap, so leaving it open renders the sheet *behind* our overlay
// — the user has to dismiss our layers first to reach it. Drop our dialog before
// launching the sheet, and reopen it only if they cancel/it fails (on success
// `done` keeps it closed). The Stripe path stays in-dialog and never comes here.
async function launchGateway(
	methodType: string,
	contact?: string,
	instrument?: string,
	maxAmount?: number,
): Promise<void> {
	clearGatewayError()
	const keepInstrument = selected.value?.instrument ?? null
	const keepPhone = phone.value
	open.value = false
	await nextTick()
	const res = await run(
		methodType,
		contact,
		instrument,
		props.afterDecline,
		maxAmount,
	)
	if (!res) {
		open.value = true
		await nextTick()
		phone.value = keepPhone
		selected.value =
			tiles.value.find((t) => t.instrument === keepInstrument) ?? null
	}
}

const upiBlocked = computed(() => options.data && !options.data.allow_upi)

const tiles = computed(() => options.data?.instruments ?? [])
const hasUpi = computed(() =>
	tiles.value.some((t) => t.instrument.startsWith('UPI')),
)

const showTopup = ref(false)

function goToTopup(): void {
	open.value = false
	showTopup.value = true
}

function iconFor(tile: PaymentInstrument): string {
	return tile.instrument === 'UPI Autopay'
		? 'lucide-smartphone'
		: 'lucide-credit-card'
}

function blockedReason(tile: PaymentInstrument): string | null {
	if (tile.instrument === 'UPI Autopay' && upiBlocked.value)
		return (
			options.data?.upi_block_reason || 'Not available for your account yet.'
		)
	return null
}

function infoText(tile: PaymentInstrument): string | null {
	if (tile.instrument !== 'UPI Autopay') return null
	if (options.data?.upi_limit)
		return `Mandate up to ${money(options.data.upi_limit, options.data.currency)}`
	return tile.description
}

const selected = ref<PaymentInstrument | null>(null)

function select(tile: PaymentInstrument): void {
	if (blockedReason(tile)) return
	clearGatewayError()
	selected.value = tile
	if (isUpiSelected.value) upiLimit.value = maxUpiLimit.value
}

watch(
	() => options.data,
	(d) => {
		upiLimit.value = d?.upi_limit ?? undefined
		if (!selected.value) return
		const fresh = d?.instruments?.find(
			(t) => t.instrument === selected.value?.instrument,
		)
		selected.value = fresh && !blockedReason(fresh) ? fresh : null
	},
)

function onContinue(): void {
	const tile = selected.value
	if (!tile || blockedReason(tile)) return
	if (tile.adapter_key === 'Stripe') {
		void startStripeMode()
		return
	}
	launchGateway(
		tile.instrument === 'UPI Autopay' ? 'UPI Autopay' : 'Card',
		phone.value.trim() || undefined,
		tile.instrument,
		chosenUpiLimit(),
	)
}

const canContinue = computed(
	() =>
		!!selected.value &&
		!blockedReason(selected.value) &&
		!loading.value &&
		!(askPhone.value && !phone.value.trim()) &&
		!upiLimitError.value,
)

// The UPI Autopay limit the customer chose. It starts at the most a mandate can have,
// and some banks and UPI apps allow less for Autopay.
const upiLimit = ref<number | string>()
// The entered limit as a number, or null while the field is empty or not a number.
const upiLimitAmount = computed<number | null>(() => {
	if (upiLimit.value === undefined || upiLimit.value === '') return null
	const value = Number(upiLimit.value)
	return Number.isNaN(value) ? null : value
})
const maxUpiLimit = computed(() => options.data?.upi_limit ?? 0)
const isUpiSelected = computed(
	() => selected.value?.instrument === 'UPI Autopay',
)

function rupees(amount: number): string {
	return money(amount, options.data?.currency, { trimTrailingZeros: true })
}

function isValidUpiLimit(value: number): boolean {
	return Number.isInteger(value) && value >= 1 && value <= maxUpiLimit.value
}

const upiLimitError = computed(() => {
	if (!isUpiSelected.value || !maxUpiLimit.value) return ''
	const value = upiLimitAmount.value
	if (value !== null && isValidUpiLimit(value)) return ''
	return __('Enter an amount from {0} to {1}.', [
		rupees(1),
		rupees(maxUpiLimit.value),
	])
})

const upiLimitWarning = computed(() => {
	const lastInvoice = options.data?.upi_last_invoice ?? 0
	const value = upiLimitAmount.value
	if (
		!isUpiSelected.value ||
		upiLimitError.value ||
		value === null ||
		value >= lastInvoice
	)
		return ''
	return __(
		'Your last invoice was {0}. An invoice above {1} is paid from credits or another payment method.',
		[rupees(lastInvoice), rupees(value)],
	)
})

// Only a lower limit is sent. Without one, the server registers the most the mandate can have.
function chosenUpiLimit(): number | undefined {
	const value = upiLimitAmount.value
	if (!isUpiSelected.value || value === null) return undefined
	return value < maxUpiLimit.value ? value : undefined
}

// A Razorpay card mandate needs a customer contact. Phone is optional on the
// billing profile, so collect it inline when it's missing. This asks the *tile*
// which rail it sits on, because the rail of a card depends on the currency.
const hasPhone = computed(() => !!String(profile.data?.phone || '').trim())

function needsPhone(tile: PaymentInstrument): boolean {
	return (
		tile.adapter_key === 'Razorpay' &&
		tile.instrument !== 'UPI Autopay' &&
		!hasPhone.value
	)
}
const askPhone = computed(() => !!selected.value && needsPhone(selected.value))
const phone = ref('')

const stripeMode = ref(false)
const stripeLoading = ref(false)
const dialogError = ref('')
const cardEl = ref<HTMLElement | null>(null)
const {
	mount: mountStripe,
	submit: submitStripe,
	destroy: destroyStripe,
	complete: stripeComplete,
	submitting: stripeSubmitting,
	error: stripeError,
} = useAddStripeCard({ onDone: done })
const paymentError = computed(
	() => dialogError.value || stripeError.value || gatewayError.value,
)

async function startStripeMode(): Promise<void> {
	dialogError.value = ''
	stripeMode.value = true
	stripeLoading.value = true
	await nextTick() // the Element needs its mount node in the DOM
	try {
		await mountStripe(cardEl.value!, {
			team: activeTeam.value!,
			publishableKey: options.data?.publishable_key,
		})
		if (!stripeMode.value || !open.value) destroyStripe()
	} catch (e) {
		dialogError.value = getErrorMessage(e, 'Could not start Stripe card setup.')
		cancelStripe()
	} finally {
		stripeLoading.value = false
	}
}

function cancelStripe(): void {
	destroyStripe()
	stripeMode.value = false
}

watch(open, (isOpen) => {
	if (!isOpen) return
	options.reload()
	profile.reload()
	destroyStripe()
	stripeMode.value = false
	stripeLoading.value = false
	phone.value = ''
	selected.value = null
	dialogError.value = ''
})

const addPaymentMethodErrorTitle = __("Couldn't add the payment method")
</script>

<template>
	<Dialog
		v-model:open="open"
		:title="__('Add payment method')"
		:dismissible="!stripeSubmitting"
		:show-close-button="!stripeSubmitting"
		@after-leave="destroyStripe"
	>
		<template #default>
			<Alert
				v-if="paymentError"
				class="mb-4"
				theme="red"
				:title="addPaymentMethodErrorTitle"
				:description="paymentError"
			/>
			<LoadingText v-if="options.loading && !options.data" :lines="3" />

			<!-- Stripe card entry: Element renders inside the iframe Stripe hosts. -->
			<div v-else-if="stripeMode" class="space-y-3">
				<p class="text-p-sm text-ink-gray-6">
					{{ cardCheckText }}
				</p>
				<p v-if="stripeLoading" class="text-p-sm text-ink-gray-6">
					{{ __('Loading secure card field…') }}
				</p>
				<div
					ref="cardEl"
					class="rounded-4 border border-outline-gray-2 px-3 py-3"
				/>
				<p class="text-p-sm text-ink-gray-6">
					<template v-if="stripeSubmitting">
						{{ __("Checking your card. This can take a few seconds, so please don't close this window.") }}
					</template>
					<template v-else>
						{{ __("Card details are entered on Stripe's secure field. We never see your card number.") }}
					</template>
				</p>
			</div>

			<div v-else-if="options.data" class="space-y-4">
				<div class="flex items-center gap-2">
					<span
						class="lucide-lock size-3.5 shrink-0 text-ink-gray-5"
						aria-hidden="true"
					/>
					<p class="text-p-sm text-ink-gray-6">
						{{ hasUpi
								? __("Authorised on your bank's page. We never see your card or UPI details.")
								: __("Authorised on your bank's page. We never see your card details.") }}
					</p>
				</div>

				<div :aria-label="__('Payment method')" class="space-y-2.5">
					<button
						v-for="tile in tiles"
						:key="tile.instrument"
						type="button"
						:aria-pressed="selected?.instrument === tile.instrument"
						class="flex w-full items-center gap-2.5 rounded-6 border p-4 text-left transition-colors disabled:cursor-not-allowed disabled:opacity-60"
						:class="
							selected?.instrument === tile.instrument
								? 'border-outline-gray-6 bg-surface-gray-2'
								: 'border-outline-gray-2 hover:border-outline-gray-3'
						"
						:disabled="loading || !!blockedReason(tile)"
						@click="select(tile)"
					>
						<span
							:class="iconFor(tile)"
							class="size-4 shrink-0 text-ink-gray-7"
							aria-hidden="true"
						/>
						<span class="text-base-medium text-ink-gray-9"
							>{{ tile.label }}</span
						>
						<span
							v-if="infoText(tile) && !blockedReason(tile)"
							class="min-w-0 truncate text-p-sm text-ink-gray-5"
						>
							{{ infoText(tile) }}
						</span>
						<span
							v-if="blockedReason(tile)"
							class="ml-auto text-right text-p-sm text-ink-amber-6"
							>{{ blockedReason(tile) }}</span
						>
						<span v-else class="ml-auto flex shrink-0 items-center gap-1.5">
							<span
								v-if="selected?.instrument === tile.instrument"
								class="lucide-circle-check mr-1 size-4 text-ink-gray-9"
								aria-hidden="true"
							/>
							<PaymentNetworkMark
								v-for="mark in tile.networks"
								:key="mark"
								:network="mark"
							/>
						</span>
					</button>
				</div>

				<div
					v-if="askPhone"
					class="rounded-6 border border-outline-gray-2 px-4 py-3"
				>
					<TextInput
						v-model="phone"
						:label="__('Phone number')"
						:placeholder="__('Mobile number')"
						:description="__('A phone number is required to set up automatic card payments. It will be saved to your billing profile.')"
					/>
				</div>

				<div
					v-if="isUpiSelected && maxUpiLimit"
					class="rounded-6 border border-outline-gray-2 px-4 py-3"
				>
					<TextInput
						v-model="upiLimit"
						type="number"
						step="1"
						min="1"
						:max="maxUpiLimit"
						:label="__('Mandate limit')"
						:description="__('The most we debit at one time, up to {0}. Set a lower limit if your bank or UPI app allows less for Autopay.', [rupees(maxUpiLimit)])"
					>
						<template #prefix>
							<span class="text-sm text-ink-gray-5"
								>{{ currencySymbol(options.data.currency) }}</span
							>
						</template>
					</TextInput>
					<ErrorMessage
						v-if="upiLimitError"
						class="mt-1.5"
						:message="upiLimitError"
					/>
					<p
						v-else-if="upiLimitWarning"
						class="mt-1.5 text-p-sm text-ink-amber-6"
					>
						{{ upiLimitWarning }}
					</p>
				</div>

				<div v-if="options.data.note" class="flex items-center gap-2">
					<span
						class="lucide-info size-3.5 shrink-0 text-ink-gray-4"
						aria-hidden="true"
					/>
					<p class="text-p-sm text-ink-gray-6">
						{{ __("Amex and Diners can't be auto-charged. Add credit instead.") }}
					</p>
				</div>
			</div>

			<div v-else class="space-y-3">
				<p class="text-p-sm text-ink-gray-6">
					{{ __("Couldn't load payment options.") }}
				</p>
				<Button :label="__('Retry')" @click="options.reload()" />
			</div>
		</template>

		<template #actions>
			<div v-if="stripeMode" class="flex justify-end gap-2">
				<Button
					variant="outline"
					:label="__('Cancel')"
					:disabled="stripeSubmitting"
					@click="cancelStripe"
				/>
				<Button
					variant="solid"
					:label="stripeSubmitting ? __('Validating…') : __('Add card')"
					:loading="stripeSubmitting"
					:disabled="!stripeComplete"
					@click="submitStripe"
				/>
			</div>
			<div v-else class="flex items-center gap-2">
				<Button
					v-if="options.data?.note"
					:label="__('Add credit')"
					@click="goToTopup"
				/>
				<div class="flex-1" />
				<Button variant="outline" :label="__('Cancel')" @click="open = false" />
				<Button
					variant="solid"
					:label="__('Continue')"
					:loading="loading"
					:disabled="!canContinue"
					@click="onContinue"
				/>
			</div>
		</template>
	</Dialog>

	<TopupDialog
		v-model="showTopup"
		:currency="options.data?.currency || 'INR'"
		instrument="Card"
		@done="(res: unknown) => emit('done', res)"
	/>
</template>
