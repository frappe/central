<script setup lang="ts">
import { Alert, Badge, Button, Dialog, LoadingText, Textarea } from 'frappe-ui'
import { computed } from 'vue'
import BillingCard from '@/components/billing/BillingCard.vue'
import { useCapabilities } from '@/composables/useCapabilities'
import { useCreditTransferHold } from '@/composables/useCreditTransferHold'
import { useCreditTransfers } from '@/composables/useCreditTransfers'
import { formatDate, money } from '@/lib/format'
import { __ } from '@/lib/translate'

const { canManageBilling } = useCapabilities()
const { transfers, statusTheme, direction, note } = useCreditTransfers()

const loading = computed(() => transfers.loading && !transfers.data)
const rows = computed(() => transfers.data?.transfers ?? [])

const { holding, reason, holdError, isOpen, saving, start, submit } =
	useCreditTransferHold()
</script>

<template>
	<BillingCard
		v-if="loading || rows.length"
		:title="__('Credit transfers')"
		:description="__('Paid credit sent to or received from other teams.')"
	>
		<LoadingText v-if="loading" :lines="2" />

		<ul v-else class="divide-y divide-outline-gray-1">
			<li v-for="row in rows" :key="row.name" class="py-3 first:pt-0">
				<div
					class="grid grid-cols-[1fr_auto] items-center gap-3 sm:grid-cols-[1fr_auto_7rem]"
				>
					<span class="flex min-w-0 items-baseline gap-1 text-base-medium">
						<span class="shrink-0 tabular-nums text-ink-gray-9">
							{{ money(row.amount, row.currency) }}
						</span>
						<span class="min-w-0 truncate text-ink-gray-5"
							>· {{ direction(row) }}</span
						>
					</span>
					<Badge :theme="statusTheme(row)" :label="__(row.status)" />
					<span class="hidden text-right text-p-sm text-ink-gray-5 sm:block">
						{{ formatDate(row.creation) }}
					</span>
				</div>
				<div class="mt-1 flex items-center justify-between gap-3">
					<p class="min-w-0 text-p-sm text-ink-gray-7">{{ note(row) }}</p>
					<Button
						v-if="canManageBilling && row.status === 'Pending'"
						variant="ghost"
						theme="red"
						:label="__('Object')"
						@click="start(row)"
					/>
				</div>
			</li>
		</ul>

		<Dialog v-model="isOpen" :title="__('Put transfer on hold')">
			<template #default>
				<div class="space-y-4">
					<Alert
						v-if="holdError"
						theme="red"
						:title="__('Couldn\'t put the transfer on hold')"
						:description="holdError"
					/>
					<div v-if="holding" class="flex items-center gap-3">
						<span
							class="grid size-10 shrink-0 place-items-center rounded-5 bg-surface-gray-2"
						>
							<span
								class="lucide-arrow-right-left size-5 text-ink-gray-6"
								aria-hidden="true"
							/>
						</span>
						<div class="min-w-0">
							<p class="text-base-medium tabular-nums text-ink-gray-9">
								{{ money(holding.amount, holding.currency) }}
							</p>
							<p class="truncate text-p-sm text-ink-gray-5">
								{{ direction(holding) }}
							</p>
						</div>
					</div>
					<p class="text-p-sm text-ink-gray-6">
						{{ __('No credit moves until support reviews it and contacts both teams') }}
					</p>
					<Textarea
						v-model="reason"
						:label="__('Reason')"
						:placeholder="__('We did not agree to this transfer')"
						:rows="2"
						autofocus
					/>
				</div>
			</template>
			<template #actions>
				<div class="flex justify-end gap-2">
					<Button :label="__('Cancel')" @click="isOpen = false" />
					<Button
						variant="solid"
						theme="red"
						:label="__('Put on hold')"
						:loading="saving"
						:disabled="!reason.trim()"
						@click="submit"
					/>
				</div>
			</template>
		</Dialog>
	</BillingCard>
</template>
