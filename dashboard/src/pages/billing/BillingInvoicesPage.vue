<script setup lang="ts">
import { Badge, Button, LoadingText, Spinner, TabButtons } from 'frappe-ui'
import { computed, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import InvoiceListView from '@/components/billing/InvoiceListView.vue'
import RefundsCard from '@/components/billing/RefundsCard.vue'
import StatementCard from '@/components/billing/StatementCard.vue'
import SidePanel from '@/components/common/SidePanel.vue'
import { useBillingReports } from '@/composables/useBillingReports'
import { useCapabilities } from '@/composables/useCapabilities'
import { useInvoiceDetail } from '@/composables/useInvoiceDetail'
import { useInvoices } from '@/composables/useInvoices'
import { usePayInvoice } from '@/composables/usePayInvoice'
import { usePayInvoiceCheckout } from '@/composables/usePayInvoiceCheckout'
import { billingPeriod, shortDate } from '@/lib/date'
import { money } from '@/lib/format'
import { downloadInvoice } from '@/lib/invoicePdf'
import { invoiceTheme } from '@/lib/status'
import { __ } from '@/lib/translate'
import type { InvoiceSummary } from '@/types/billing'

// Billing › Invoices (#70) — list (left) + docked 24rem receipt panel (right)
// that slides in, mirroring the FC V2 prototype's invoice anatomy. Invoices come
// from the team-scoped list_invoices/get_invoice endpoints (curated fields, not
// raw reportview), so we filter client-side over that list.
const route = useRoute()
const { canManageBilling } = useCapabilities()
const reports = useBillingReports({ statementOnly: true })
const view = ref('invoices')
const viewOptions = [
	{ label: 'All invoices', value: 'invoices', iconLeft: 'lucide-receipt' },
	{ label: 'Statement', value: 'statement', iconLeft: 'lucide-file-text' },
]
const {
	invoices,
	loading: invoicesLoading,
	reload: reloadInvoices,
} = useInvoices()

// ── Detail panel ──
const selected = ref<InvoiceSummary | null>(null)
const {
	activeTeam,
	detail,
	isPreparing,
	isPayable,
	isOverdue,
	settling,
	hasDue,
	manualMode,
	paidWithIcon,
	load,
	reload: reloadDetail,
	eventDetail,
} = useInvoiceDetail()

// The invoice's own GST ("IGST 18%", "No GST (SEZ)"), so an issued invoice keeps its tax.
const taxLineLabel = computed(() => {
	const invoice = detail.data
	if (!invoice) return ''
	if (invoice.tax_label) return invoice.tax_label
	if (!invoice.output_tax_rate) return invoice.output_tax_type || __('Tax')
	return `${invoice.output_tax_type || __('Tax')} ${invoice.output_tax_rate}%`
})

// Activity is folded away by default — for a settled invoice the log is
// reference, not news. Fold it again when switching invoices.
const activityExpanded = ref(false)

// Holds the invoice while the panel slides out, so the receipt doesn't blank
// mid-animation. `detail` keeps its data, so the body follows suit.
const shown = ref<InvoiceSummary | null>(null)
watch(selected, (invoice) => {
	if (invoice) shown.value = invoice
})

async function selectRow(inv: InvoiceSummary): Promise<void> {
	selected.value = inv
	activityExpanded.value = false
	await load(inv.name)
}

watch(
	() => invoices.value,
	(rows) => {
		const row = rows.find((r) => r.name === route.query.invoice)
		if (row && !selected.value) selectRow(row)
	},
	{ immediate: true },
)

watch(activeTeam, (team, previous) => {
	if (!previous || team === previous) return
	selected.value = null
	shown.value = null
})

// Outstanding OR Overdue is still collectable — an overdue invoice is the one the customer
// most needs to settle (dunning failed on the card), so it must offer Pay too.
const canPay = computed(
	() =>
		canManageBilling.value &&
		isPayable.value &&
		!settling.value &&
		hasDue.value,
)

watch(view, () => {
	selected.value = null
})

function refresh(): void {
	reloadInvoices()
	reloadDetail(selected.value?.name)
}
const { run: payInvoice, loading: paying } = usePayInvoice({ onDone: refresh })
const { run: payCheckout, loading: payingCheckout } = usePayInvoiceCheckout({
	onDone: refresh,
})

// manual_checkout teams settle on-session (any amount, no ₹15k limit); everyone
// else uses the off-session charge against their saved method.
const payBusy = computed(() => paying.value || payingCheckout.value)
function pay(name: string): Promise<unknown> {
	return manualMode.value ? payCheckout(name) : payInvoice(name)
}

// Timeline dot colour per event theme; gray for informational events, so color
// stays reserved for outcomes.
const DOTS: Record<string, string> = {
	green: 'bg-[var(--ink-green-6)]',
	red: 'bg-[var(--ink-red-6)]',
}
const dotClass = (theme: string): string =>
	DOTS[theme] || 'bg-[var(--ink-gray-4)]'

// "31 May 2026, 09:00" → "31 May 2026": the date carries the story; the
// clock time is noise at timeline granularity.
const eventDate = (at: string | null): string => String(at ?? '').split(',')[0]
</script>

<template>
	<div class="relative flex h-full min-h-0">
		<!-- LIST — capped and centered so rows stay scannable when the panel is
         closed; the cap matches the Limit tiers page. -->
		<div class="min-w-0 flex-1 overflow-y-auto">
			<div
				class="mx-auto flex w-full max-w-3xl flex-col gap-4 p-3 md:p-4 lg:pt-8"
			>
				<TabButtons
					v-model="view"
					class="self-start"
					aria-label="Invoice views"
					:options="viewOptions"
				/>

				<InvoiceListView
					v-if="view === 'invoices'"
					:invoices="invoices"
					:loading="invoicesLoading && !invoices.length"
					:active-name="selected?.name"
					@row-click="selectRow"
				/>

				<StatementCard
					v-else
					:statement="reports.statement.data ?? null"
					:loading="reports.statementLoading.value"
					:export-url="reports.exportUrl('statement')"
					@retry="reports.statement.reload()"
				/>

				<RefundsCard v-if="view === 'invoices'" />
			</div>
		</div>

		<!-- Docked receipt panel — the shared SidePanel, slides in beside the
         list, never over it. Header carries all invoice identity: number +
         status together, so the body never needs a labelled "Status" row.
         GROUNDING GAP (#70): no email-invoice endpoint yet, so that action
         stays disabled. -->
		<SidePanel
			:open="!!selected"
			@update:open="(v: boolean) => !v && (selected = null)"
		>
			<template #title>
				<div v-if="shown" class="flex items-center gap-2">
					<span class="truncate text-base-semibold text-ink-gray-9">
						{{ shown.name }}
					</span>
					<Badge :theme="invoiceTheme(shown.status)" :label="shown.status" />
				</div>
			</template>
			<template #subtitle>
				<div v-if="shown" class="truncate text-p-sm text-ink-gray-5">
					{{ shown.invoice_type }}
					·
					{{ billingPeriod(shown.period_start, shown.period_end) }}
					<span v-if="shown.due_date">
						· Due {{ shortDate(shown.due_date) }}</span
					>
				</div>
			</template>
			<template #actions>
				<Button
					variant="ghost"
					icon="lucide-mail"
					:disabled="true"
					title="Email invoice (coming soon)"
					label="Email invoice"
				/>
				<Button
					variant="ghost"
					icon="lucide-download"
					:disabled="!shown?.has_pdf"
					:title="shown?.has_pdf ? 'Download PDF' : 'The PDF is ready once the invoice is issued'"
					label="Download PDF"
					@click="shown && downloadInvoice(shown.name)"
				/>
			</template>

			<LoadingText
				v-if="detail.loading && !detail.data"
				:lines="6"
				class="p-4"
			/>

			<!-- Body: the receipt list scrolls on its own; the cost breakdown and
           Activity sit below it, so the totals never shift as the list
           scrolls. Activity opens below and is revealed by scrolling. -->
			<div v-else-if="detail.data" class="flex min-h-0 flex-1 flex-col">
				<p
					v-if="isOverdue"
					class="flex items-center gap-1.5 px-4 pt-4 text-p-sm text-ink-red-7"
				>
					<span class="lucide-triangle-alert size-3.5 shrink-0" />
					Due {{ shortDate(detail.data.due_date) }} (overdue)
				</p>

				<!-- Receipt: plan charges per server, then metered add-ons — each
               section a plain eyebrow with its subtotal, like the V2 receipt. -->
				<!-- No inner scroll: the panel already scrolls, and a second scroller
					     here clipped the receipt mid-row once a team had more than one
					     machine on the invoice. -->
				<ChargeBreakdown
					:lines="detail.data.items"
					:currency="detail.data.currency"
					class="shrink-0 px-4 pt-4"
				/>

				<!-- Cost breakdown + Activity -->
				<div class="mt-4 border-t border-outline-gray-2 px-4">
					<dl class="space-y-2 py-3 text-sm">
						<div class="flex justify-between gap-3">
							<dt class="text-ink-gray-5">Subtotal</dt>
							<dd class="tabular-nums text-ink-gray-8">
								{{ money(detail.data.subtotal, detail.data.currency) }}
							</dd>
						</div>
						<div
							v-if="detail.data.partner_discount"
							class="flex justify-between gap-3"
						>
							<dt class="text-ink-gray-5">
								{{ __('Partner discount ({0}%)', [detail.data.partner_discount_percent]) }}
							</dt>
							<dd class="tabular-nums text-ink-gray-8">
								−{{ money(detail.data.partner_discount, detail.data.currency) }}
							</dd>
						</div>
						<div
							v-if="detail.data.output_tax_amount || detail.data.tax_label"
							class="flex justify-between gap-3"
						>
							<dt class="text-ink-gray-5">{{ taxLineLabel }}</dt>
							<dd class="tabular-nums text-ink-gray-8">
								{{ money(detail.data.output_tax_amount, detail.data.currency) }}
							</dd>
						</div>
						<p v-if="detail.data.tax_reason" class="text-p-sm text-ink-gray-5">
							{{ detail.data.tax_reason }}
						</p>
						<div
							v-if="detail.data.credit_applied"
							class="flex justify-between gap-3"
						>
							<dt class="text-ink-green-5">Credits applied</dt>
							<dd class="tabular-nums text-ink-green-5">
								−{{ money(detail.data.credit_applied, detail.data.currency) }}
							</dd>
						</div>
						<div
							v-if="detail.data.advance_tax_applied"
							class="flex justify-between gap-3"
						>
							<dt class="text-ink-green-5">
								{{ __('{0} paid with top-ups', [detail.data.tax_label || __('GST')]) }}
							</dt>
							<dd class="tabular-nums text-ink-green-5">
								−{{ money(detail.data.advance_tax_applied, detail.data.currency) }}
							</dd>
						</div>
						<div
							class="mt-1 flex justify-between gap-3 border-t border-outline-gray-1 pt-2.5 text-sm-semibold"
						>
							<dt class="text-ink-gray-8">Total</dt>
							<dd class="tabular-nums text-ink-gray-9">
								{{ money(detail.data.total, detail.data.currency) }}
							</dd>
						</div>
						<!-- Which method settled it — a quiet receipt line, not a form
                   row. Falls back to the paid amount when the method is gone. -->
						<div
							v-if="detail.data.paid_with"
							class="flex justify-between gap-3 text-p-sm text-ink-gray-5"
						>
							<dt>Paid with</dt>
							<dd class="flex min-w-0 items-center gap-1.5">
								<span
									class="size-3.5 shrink-0 text-ink-gray-4"
									:class="paidWithIcon"
									aria-hidden="true"
								/>
								<span class="truncate">{{ detail.data.paid_with.label }}</span>
							</dd>
						</div>
						<div
							v-else-if="detail.data.amount_paid"
							class="flex justify-between gap-3 text-p-sm text-ink-gray-5"
						>
							<dt>Paid</dt>
							<dd class="tabular-nums">
								{{ money(detail.data.amount_paid, detail.data.currency) }}
							</dd>
						</div>
					</dl>

					<!-- Activity — this invoice's own history. Folded away entirely:
                 for a settled invoice the log is reference, not news. -->
					<section
						v-if="detail.data.activity?.length"
						class="border-t border-outline-gray-1 py-3"
					>
						<button
							class="flex w-full items-center gap-1.5 text-left"
							:aria-expanded="activityExpanded"
							@click="activityExpanded = !activityExpanded"
						>
							<span
								class="lucide-chevron-right size-3.5 shrink-0 text-ink-gray-5 transition-transform duration-150 ease-out"
								:class="activityExpanded ? 'rotate-90' : ''"
							/>
							<h3 class="text-sm-medium text-ink-gray-8">Activity</h3>
							<span class="text-p-sm text-ink-gray-5">
								{{ detail.data.activity.length }}
							</span>
						</button>
						<ol v-if="activityExpanded" class="relative mt-3">
							<li
								v-for="(ev, idx) in detail.data.activity"
								:key="idx"
								class="relative flex gap-3 pb-4 last:pb-0"
							>
								<!-- Rail: one continuous line running through the column, with
                       the solid dot sitting on top of it. The line is dropped on
                       the last row so it doesn't dangle. -->
								<div class="relative flex w-2.5 shrink-0 justify-center">
									<span
										v-if="idx < detail.data.activity.length - 1"
										class="absolute left-1/2 top-2 h-[calc(100%+1rem)] w-px -translate-x-1/2 bg-[var(--outline-gray-2)]"
									/>
									<span
										class="relative z-10 mt-1 size-2 shrink-0 rounded-full"
										:class="dotClass(ev.theme)"
									/>
								</div>
								<div class="min-w-0 flex-1">
									<div class="flex items-baseline justify-between gap-2">
										<span class="text-sm-medium text-ink-gray-8">
											{{ ev.title }}
										</span>
										<span
											class="shrink-0 tabular-nums text-p-sm text-ink-gray-5"
										>
											{{ eventDate(ev.at) }}
										</span>
									</div>
									<p
										v-if="eventDetail(ev)"
										class="mt-0.5 break-words text-p-sm text-ink-gray-5"
									>
										{{ eventDetail(ev) }}
									</p>
								</div>
							</li>
						</ol>
					</section>
				</div>
			</div>

			<!-- The footer carries only the one state-dependent action. Settling an
           invoice is the helpful way out of an overdue state, not a
           destructive act — the default solid, not red. -->
			<template v-if="isPreparing" #footer>
				<p class="text-p-sm text-ink-gray-6">
					This invoice is being prepared. You can pay it once it is issued.
				</p>
			</template>
			<template v-else-if="detail.data && (canPay || settling)" #footer>
				<Button
					v-if="canPay"
					variant="solid"
					class="w-full"
					icon-left="lucide-credit-card"
					:label="`Pay ${money(detail.data.expected_collection, detail.data.currency)} now`"
					:loading="payBusy"
					@click="pay(detail.data.name)"
				/>
				<div
					v-else
					class="flex items-center justify-center gap-2 py-1 text-p-sm text-ink-gray-6"
				>
					<Spinner size="md" />
					<span>Waiting for your bank to confirm the payment…</span>
				</div>
			</template>
		</SidePanel>
	</div>
</template>
