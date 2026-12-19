<script setup lang="ts">
import { shortDate } from '@/lib/date'
import { money } from '@/lib/format'
import { __ } from '@/lib/translate'
import type { InvoiceWaiver } from '@/types/billing'

// The days an incident waiver took off the invoice. The receipt above leaves
// them out, so this says why a service bills fewer days than the period has.
interface InvoiceWaiversProps {
	waivers: InvoiceWaiver[]
	currency: string
}

defineProps<InvoiceWaiversProps>()

function days(waiver: InvoiceWaiver): string {
	if (waiver.from_date === waiver.to_date) return shortDate(waiver.from_date)
	return `${shortDate(waiver.from_date)} – ${shortDate(waiver.to_date)}`
}
</script>

<template>
	<section v-if="waivers.length">
		<p class="mb-1 text-sm-medium text-ink-gray-6">{{ __('Waived') }}</p>
		<ul class="divide-y divide-outline-gray-1">
			<li
				v-for="(waiver, idx) in waivers"
				:key="idx"
				class="py-2 first:pt-0.5 last:pb-0"
			>
				<div class="flex items-center justify-between gap-3">
					<p class="truncate text-sm text-ink-gray-8">{{ waiver.service }}</p>
					<!-- A row that waived only usage has no plan price, so it shows no amount. -->
					<span
						v-if="waiver.plan_price_waived"
						class="shrink-0 pl-3 text-p-sm tabular-nums text-ink-gray-6"
					>
						{{ money(waiver.plan_price_waived, currency) }}
					</span>
				</div>
				<p class="text-p-sm tabular-nums text-ink-gray-5">{{ days(waiver) }}</p>
				<p class="break-words text-p-sm text-ink-gray-5">{{ waiver.reason }}</p>
			</li>
		</ul>
	</section>
</template>
