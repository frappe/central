<script setup lang="ts">
import { Badge } from 'frappe-ui'
import { formatDate, money } from '@/lib/format'
import { __ } from '@/lib/translate'
import type { CustomerSummary } from '@/types/api'

interface CustomerConsumptionProps {
	consumption: CustomerSummary['consumption']
	invoices: CustomerSummary['invoices']
	currency: string
}

defineProps<CustomerConsumptionProps>()

const INVOICE_THEMES: Record<string, 'green' | 'amber' | 'red' | 'gray'> = {
	Paid: 'green',
	Outstanding: 'amber',
	Overdue: 'red',
}
</script>

<template>
	<section class="rounded-6 border border-outline-gray-2 p-4">
		<h2 class="text-base-medium text-ink-gray-8">{{ __('This month') }}</h2>
		<p class="mt-0.5 text-p-sm text-ink-gray-5">
			{{ __('Before tax. The forecast runs to {0}.', [formatDate(consumption.period_end)]) }}
		</p>

		<dl class="mt-4 grid grid-cols-2 gap-4">
			<div>
				<dt class="text-xs text-ink-gray-5">{{ __('So far') }}</dt>
				<dd class="mt-1 text-lg-semibold tabular-nums text-ink-gray-9">
					{{ money(consumption.so_far, currency) }}
				</dd>
			</div>
			<div>
				<dt class="text-xs text-ink-gray-5">{{ __('Forecast') }}</dt>
				<dd class="mt-1 text-lg-semibold tabular-nums text-ink-gray-9">
					{{ money(consumption.forecast, currency) }}
				</dd>
			</div>
		</dl>

		<ul
			v-if="consumption.breakdown.length"
			class="mt-4 divide-y divide-outline-gray-1 border-t border-outline-gray-1"
		>
			<li
				v-for="row in consumption.breakdown"
				:key="row.label"
				class="flex justify-between py-2 text-sm"
			>
				<span class="text-ink-gray-7">{{ row.label }}</span>
				<span class="tabular-nums text-ink-gray-8">
					{{ money(row.amount, currency) }}
				</span>
			</li>
		</ul>

		<template v-if="invoices.length">
			<h3 class="mt-5 text-sm-medium text-ink-gray-8">
				{{ __('Recent invoices') }}
			</h3>
			<ul class="mt-2 divide-y divide-outline-gray-1">
				<li
					v-for="invoice in invoices"
					:key="invoice.name"
					class="flex items-center gap-3 py-2 text-sm"
				>
					<span class="flex-1 text-ink-gray-7">
						{{ formatDate(invoice.period_start) }}
						–
						{{ formatDate(invoice.period_end) }}
					</span>
					<Badge
						variant="subtle"
						:theme="INVOICE_THEMES[invoice.status] ?? 'gray'"
						:label="invoice.status"
					/>
					<span class="w-24 text-right tabular-nums text-ink-gray-8">
						{{ money(invoice.subtotal, invoice.currency) }}
					</span>
				</li>
			</ul>
		</template>
	</section>
</template>
