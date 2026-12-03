<script setup lang="ts">
import { Button, dayjs, Skeleton } from 'frappe-ui'
import { BarChart } from 'frappe-ui/charts'
import { computed } from 'vue'
import { ACTIVITY_DAYS } from '@/composables/useMailTenant'
import { formatBytes } from '@/lib/bytes'
import { getErrorMessage } from '@/lib/feedback'
import { __ } from '@/lib/translate'
import type {
	MailActivity,
	MailActivityDay,
	MailDomain,
	MailTenantProfile,
} from '@/types/mail'

interface Props {
	profile?: MailTenantProfile | null
	loading: boolean
	error?: unknown
	activity?: MailActivity | null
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

const DATE = 'YYYY-MM-DD'

// Mailroom leaves out a day with no mail. Its day is a day of its own timezone, so
// the chart ends at its newest day when that is ahead of the browser's today.
const days = computed<MailActivityDay[]>(() => {
	const counted = new Map(
		(props.activity?.days ?? []).map((day) => [day.date, day]),
	)
	const today = dayjs().format(DATE)
	const newest = props.activity?.days[0]?.date ?? today
	const end = dayjs(newest > today ? newest : today)

	return Array.from({ length: ACTIVITY_DAYS }, (_, index) => {
		const date = end.subtract(ACTIVITY_DAYS - 1 - index, 'day').format(DATE)
		return (
			counted.get(date) ?? { date, sent: 0, failed: 0, received: 0, spam: 0 }
		)
	})
})

const total = (key: 'sent' | 'failed' | 'received' | 'spam'): number =>
	days.value.reduce((sum, day) => sum + day[key], 0)

const stats = computed(() => [
	{ label: __('Sent'), value: total('sent') },
	{ label: __('Received'), value: total('received') },
	{ label: __('Failed to send'), value: total('failed') },
	{ label: __('Received as spam'), value: total('spam') },
])

const seriesConfig = {
	sent: { label: __('Sent') },
	received: { label: __('Received') },
}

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
		{
			icon: 'lucide-users',
			label: __('{0} accounts', [of(usage.accounts, limits.max_accounts)]),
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
		<div v-if="hasAccounts" class="flex flex-col gap-4 px-4 py-4 md:px-6">
			<template v-if="activity?.tracked">
				<h2 class="flex items-center gap-1.5 text-sm-medium text-ink-gray-6">
					<span
						class="lucide-calendar-days size-4 text-ink-gray-4"
						aria-hidden="true"
					/>
					{{ __('Last {0} days', [ACTIVITY_DAYS]) }}
				</h2>

				<div class="grid gap-4 lg:grid-cols-7 lg:gap-6">
					<dl
						class="grid grid-cols-2 content-start gap-x-6 gap-y-4 lg:col-span-3"
					>
						<div v-for="stat in stats" :key="stat.label">
							<dt class="text-sm text-ink-gray-5">{{ stat.label }}</dt>
							<dd class="mt-1 text-2xl-semibold tabular-nums text-ink-gray-9">
								{{ stat.value.toLocaleString() }}
							</dd>
						</div>
					</dl>

					<figure
						class="h-44 min-w-0 lg:col-span-4"
						role="img"
						:aria-label="__('Messages sent and received on each of the last {0} days', [ACTIVITY_DAYS])"
					>
						<BarChart
							:data="days"
							x="date"
							:y="['sent', 'received']"
							:series-config="seriesConfig"
							:y-axis="{ min: 0 }"
						/>
					</figure>
				</div>
			</template>

			<p v-else-if="activity" class="text-p-sm text-ink-gray-6">
				{{ __('Counts of sent and received mail are not available in this region yet.') }}
			</p>

			<ul
				class="flex flex-wrap items-center gap-x-5 gap-y-1"
				:class="activity && 'border-t border-outline-gray-1 pt-3'"
			>
				<li
					v-for="fact in facts"
					:key="fact.icon"
					class="flex items-center gap-1.5 text-sm text-ink-gray-6"
				>
					<span :class="fact.icon" class="size-3.5 shrink-0 text-ink-gray-5" />
					{{ fact.label }}
				</li>
			</ul>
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
