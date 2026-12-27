<script setup lang="ts">
import { Button, Skeleton } from 'frappe-ui'
import { BarChart } from 'frappe-ui/charts'
import { computed } from 'vue'
import { useChartTheme } from '@/composables/useChartTheme'
import {
	ACTIVITY_DAYS,
	type MailActivityTotals,
} from '@/composables/useMailTenant'
import { formatBytes } from '@/lib/bytes'
import { getErrorMessage } from '@/lib/feedback'
import { __ } from '@/lib/translate'
import type {
	MailActivityDay,
	MailDomain,
	MailTenantProfile,
} from '@/types/mail'

interface Props {
	profile?: MailTenantProfile | null
	loading: boolean
	error?: unknown
	/** False when the counts did not load. The card then shows the rest without them. */
	hasActivity: boolean
	/** One row for each of the last days, oldest first. */
	days: MailActivityDay[]
	totals: MailActivityTotals
	domains: MailDomain[]
	canManage: boolean
}

const props = defineProps<Props>()

defineEmits<{
	retry: []
	addDomain: []
	openDomain: [domain: string]
	createAccount: []
}>()

// Mailroom sends 0 for a limit that is not set.
const of = (used: number, limit: number | null): string =>
	limit
		? __('{0} of {1}', [used.toLocaleString(), limit.toLocaleString()])
		: used.toLocaleString()

const facts = computed(() => {
	const usage = props.profile?.usage
	const limits = props.profile?.limits
	if (!usage || !limits) return []

	return [
		{
			icon: 'lucide-globe',
			label: __('{0} domains', [of(usage.domains, limits.max_domains)]),
		},
		...(usage.used_disk_bytes == null
			? []
			: [
					{
						icon: 'lucide-hard-drive',
						label: __('{0} stored', [formatBytes(usage.used_disk_bytes)]),
					},
				]),
	]
})

const accountCount = computed(() => props.profile?.usage.accounts ?? 0)
const accountLimit = computed(() => props.profile?.limits.max_accounts ?? 0)
const accountPercent = computed(() =>
	accountLimit.value
		? Math.min((accountCount.value / accountLimit.value) * 100, 100)
		: 0,
)
const accountBarClass = computed(() =>
	accountPercent.value >= 100
		? 'bg-surface-red-5'
		: accountPercent.value >= 80
			? 'bg-surface-amber-7'
			: 'bg-surface-gray-7',
)

const { themeColor } = useChartTheme()
const trendSeries = computed(() => ({
	sent: { label: __('Sent'), color: themeColor('ink-gray-8') },
	received: { label: __('Received'), color: themeColor('ink-gray-4') },
}))

const bareChart = {
	grid: { top: 4, right: 2, bottom: 2, left: 2, outerBoundsMode: 'none' },
	xAxis: { show: false },
	yAxis: { show: false },
}

const hasAccounts = computed(() => (props.profile?.usage.accounts ?? 0) > 0)
const hasActiveDomain = computed(() =>
	props.domains.some((domain) => domain.enabled && domain.is_verified),
)
const waitingDomain = computed(
	() => props.domains.find((domain) => !domain.is_verified)?.domain,
)
</script>

<template>
	<Skeleton v-if="loading" class="h-56 rounded-6" />

	<div
		v-else-if="error && !profile"
		class="flex items-center justify-between gap-3 rounded-6 border border-outline-gray-2 px-4 py-3"
	>
		<p class="text-p-sm text-ink-gray-6">
			{{ getErrorMessage(error, __("Mail usage couldn't load.")) }}
		</p>
		<Button :label="__('Retry')" @click="$emit('retry')" />
	</div>

	<section
		v-else-if="profile"
		class="overflow-hidden rounded-8 border border-outline-gray-2 bg-surface-base"
	>
		<div v-if="hasAccounts" class="flex flex-col gap-3 px-4 py-4 md:px-6">
			<div class="flex min-w-0 flex-wrap items-center gap-x-5 gap-y-1">
				<h2
					v-if="hasActivity"
					class="flex items-center gap-1.5 text-sm-medium text-ink-gray-6"
				>
					<span
						class="lucide-calendar-days size-4 text-ink-gray-4"
						aria-hidden="true"
					/>
					{{ __('Last {0} days', [ACTIVITY_DAYS]) }}
				</h2>
				<p
					v-for="fact in facts"
					:key="fact.icon"
					class="flex items-center gap-1.5 text-sm text-ink-gray-5"
				>
					<span
						:class="fact.icon"
						class="size-3.5 shrink-0 text-ink-gray-4"
						aria-hidden="true"
					/>
					{{ fact.label }}
				</p>
			</div>

			<div class="grid gap-4 lg:grid-cols-7 lg:gap-6">
				<div
					class="flex min-w-0 flex-col"
					:class="hasActivity ? 'lg:col-span-4' : 'lg:col-span-7'"
				>
					<template v-if="hasActivity">
						<p class="truncate text-8xl-semibold tabular-nums text-ink-gray-9">
							{{ totals.sent.toLocaleString() }}
						</p>
						<p class="mt-1 flex items-start gap-2 text-p-base text-ink-gray-5">
							<span
								class="lucide-send mt-0.5 size-4 shrink-0 text-ink-gray-6"
								aria-hidden="true"
							/>
							{{ __('Messages sent, and {0} received.', [totals.received.toLocaleString()]) }}
						</p>
					</template>

					<dl
						class="flex flex-col gap-2 text-base"
						:class="hasActivity && 'mt-3 border-t border-outline-gray-1 pt-3'"
					>
						<div class="flex items-center justify-between gap-3">
							<dt class="text-ink-gray-7">{{ __('Accounts') }}</dt>
							<dd class="tabular-nums text-ink-gray-5">
								<span class="text-base-medium text-ink-gray-9">
									{{ accountCount.toLocaleString() }}
								</span>
								<template v-if="accountLimit">
									/ {{ accountLimit.toLocaleString() }}
								</template>
							</dd>
						</div>
						<div
							v-if="accountLimit"
							class="h-1.5 overflow-hidden rounded-full bg-surface-gray-3"
							role="meter"
							:aria-valuenow="accountCount"
							aria-valuemin="0"
							:aria-valuemax="accountLimit"
							:aria-label="__('Accounts of the most this region can hold')"
						>
							<div
								class="h-full rounded-full transition-[width] duration-300 ease-out"
								:class="accountBarClass"
								:style="{ width: `${accountPercent}%` }"
							/>
						</div>
					</dl>
				</div>

				<figure
					v-if="hasActivity"
					class="trend-chart flex min-w-0 flex-col gap-2 rounded-7 border border-outline-gray-1 bg-surface-gray-1 px-3.5 pb-3 pt-2.5 lg:col-span-3"
				>
					<div
						class="min-h-12 flex-1"
						role="img"
						:aria-label="__('Messages sent and received on each of the last {0} days', [ACTIVITY_DAYS])"
					>
						<BarChart
							:data="days"
							x="date"
							:y="['sent', 'received']"
							stacked
							:series-config="trendSeries"
							:y-axis="{ min: 0 }"
							:echart-options="bareChart"
						/>
					</div>
					<figcaption class="text-xs text-ink-gray-5">
						{{ __('{0} failed to send and {1} received as spam', [totals.failed.toLocaleString(), totals.spam.toLocaleString()]) }}
					</figcaption>
				</figure>
			</div>
		</div>

		<div v-else class="flex flex-col gap-5 px-4 py-3.5 md:px-5 md:py-4.5">
			<div>
				<h2 class="text-lg-semibold text-ink-gray-9">
					{{ __('Create your first account') }}
				</h2>
				<p class="mt-1 text-p-base text-ink-gray-6">
					{{ __('An account has no password. You sign in to a mail client with an app password, and an app uses an API key.') }}
				</p>
			</div>

			<ol class="flex flex-col">
				<li class="flex items-center gap-3 border-b border-outline-gray-1 pb-3">
					<span
						v-if="domains.length"
						class="lucide-circle-check size-6 shrink-0 text-ink-green-6"
						:aria-label="__('Done')"
					/>
					<span
						v-else
						class="grid size-6 shrink-0 place-items-center rounded-full border border-outline-gray-3 text-xs-medium text-ink-gray-6"
					>
						1
					</span>
					<span
						class="flex-1 text-base"
						:class="domains.length ? 'text-ink-gray-5' : 'text-ink-gray-8'"
					>
						{{ __('Add a domain you own') }}
					</span>
					<Button
						v-if="!domains.length && canManage"
						variant="solid"
						:label="__('Add domain')"
						@click="$emit('addDomain')"
					/>
				</li>

				<li class="flex items-center gap-3 border-b border-outline-gray-1 py-3">
					<span
						v-if="hasActiveDomain"
						class="lucide-circle-check size-6 shrink-0 text-ink-green-6"
						:aria-label="__('Done')"
					/>
					<span
						v-else
						class="grid size-6 shrink-0 place-items-center rounded-full border border-outline-gray-3 text-xs-medium text-ink-gray-6"
					>
						2
					</span>
					<span
						class="flex-1 text-base"
						:class="hasActiveDomain ? 'text-ink-gray-5' : 'text-ink-gray-8'"
					>
						{{ __('Publish its DNS records') }}
					</span>
					<Button
						v-if="!hasActiveDomain && waitingDomain"
						:variant="canManage ? 'solid' : 'subtle'"
						:label="__('See the records')"
						icon-right="lucide-arrow-right"
						@click="$emit('openDomain', waitingDomain)"
					/>
				</li>

				<li class="flex items-center gap-3 pt-3">
					<span
						class="grid size-6 shrink-0 place-items-center rounded-full border border-outline-gray-3 text-xs-medium text-ink-gray-6"
					>
						3
					</span>
					<span class="flex-1 text-base text-ink-gray-8">
						{{ __('Create an account and its app password') }}
					</span>
					<Button
						v-if="hasActiveDomain && canManage"
						variant="solid"
						:label="__('Create account')"
						@click="$emit('createAccount')"
					/>
				</li>
			</ol>
		</div>
	</section>
</template>

<style scoped>
.trend-chart :deep([data-slot="chart-legend"]) {
	display: none;
}
</style>
