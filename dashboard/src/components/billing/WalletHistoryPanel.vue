<script setup lang="ts">
import { Button, LoadingText } from 'frappe-ui'
import { computed, ref } from 'vue'
import TransferCreditDialog from '@/components/billing/TransferCreditDialog.vue'
import SidePanel from '@/components/common/SidePanel.vue'
import TopupDialog from '@/components/TopupDialog.vue'
import { useBillingOverview } from '@/composables/useBillingOverview'
import { useBillingSetup } from '@/composables/useBillingSetup'
import { useCapabilities } from '@/composables/useCapabilities'
import { money, signedMoney } from '@/lib/format'
import { downloadReceipt } from '@/lib/invoicePdf'
import { __ } from '@/lib/translate'
import type { CreditLedgerEntry } from '@/types/billing'

// Wallet history — a docked side panel (like the invoice detail tray), opened
// from the compact Wallet card. The page owns whether it's mounted; the close
// button clears that.
const open = defineModel<boolean>('open', { default: false })
const { credit, ledger, currency, reloadMoney } = useBillingOverview()
const { canManageBilling } = useCapabilities()
const { requireSetup } = useBillingSetup()

const balance = computed(() => Number(credit.data?.balance ?? 0))

const showTopup = ref(false)
const showTransfer = ref(false)
function onAddCredit(): void {
	if (requireSetup()) showTopup.value = true
}

function gstPaid(entry: CreditLedgerEntry): string {
	const amount = money(entry.tax_amount, entry.currency || currency.value)
	if (entry.reference_type === 'Credit Transfer')
		return __('GST moved: {0}', [amount])
	return entry.tax_label
		? __('GST paid: {0} ({1})', [amount, entry.tax_label])
		: __('GST paid: {0}', [amount])
}

function isCredit(entry: CreditLedgerEntry): boolean {
	return Number(entry.amount) >= 0 && entry.entry_type !== 'Debit'
}
</script>

<template>
	<!-- The shared docked SidePanel (billing invoice anatomy). -->
	<SidePanel
		v-model:open="open"
		title="Wallet history"
		:subtitle="`Balance ${money(balance, currency)}`"
	>
		<!-- Ledger -->
		<div class="min-h-0 flex-1 overflow-y-auto">
			<LoadingText
				v-if="ledger.loading && !ledger.data"
				:lines="5"
				class="p-4"
			/>
			<div
				v-else-if="!ledger.data?.length"
				class="px-4 py-12 text-center text-p-sm text-ink-gray-5"
			>
				No credit activity yet.
			</div>
			<ul v-else class="divide-y divide-outline-gray-1 px-4">
				<li
					v-for="e in ledger.data"
					:key="e.name"
					class="flex items-center gap-3 py-3"
				>
					<span
						class="grid size-8 shrink-0 place-items-center rounded-full"
						:class="isCredit(e) ? 'bg-surface-green-2' : 'bg-surface-gray-2'"
					>
						<span
							class="size-4"
							:class="
                isCredit(e)
                  ? 'lucide-arrow-down-left text-ink-green-7'
                  : 'lucide-arrow-up-right text-ink-gray-6'
              "
							aria-hidden="true"
						/>
					</span>
					<div class="min-w-0 flex-1">
						<p class="truncate text-sm text-ink-gray-8">
							{{ e.note || e.entry_type }}
						</p>
						<p class="text-p-sm text-ink-gray-5">
							{{ e.created_at }}
							<span v-if="Number(e.tax_amount)"> · {{ gstPaid(e) }}</span>
						</p>
					</div>
					<span
						class="shrink-0 text-sm tabular-nums"
						:class="isCredit(e) ? 'text-ink-green-7' : 'text-ink-gray-8'"
					>
						{{ signedMoney(e.amount, e.currency || currency, isCredit(e)) }}
					</span>
					<Button
						v-if="e.has_receipt"
						variant="ghost"
						icon="lucide-download"
						label="Download receipt"
						title="Download receipt"
						@click="downloadReceipt(e.name)"
					/>
				</li>
			</ul>
		</div>

		<TopupDialog v-model="showTopup" :currency="currency" @done="reloadMoney" />
		<TransferCreditDialog v-model="showTransfer" />

		<template v-if="canManageBilling" #footer>
			<Button
				variant="solid"
				label="Add credit"
				class="w-full"
				@click="onAddCredit"
			>
				<template #prefix
					><span class="lucide-plus size-4" aria-hidden="true" /></template
				>
			</Button>
			<Button
				:label="__('Transfer credit')"
				class="mt-2 w-full"
				@click="showTransfer = true"
			>
				<template #prefix
					><span
						class="lucide-arrow-right-left size-4"
						aria-hidden="true"
					/></template
				>
			</Button>
		</template>
	</SidePanel>
</template>
