import { computed } from 'vue'
import { useBillingOverview } from '@/composables/useBillingOverview'
import { money } from '@/lib/format'
import { spendLimitRatio } from '@/lib/spendShare'
import type { TierLevel } from '@/types/billing'

interface Requirement {
	text: string
	met: boolean
}

type RungState = 'reached' | 'current' | 'locked'

export function useSpendingLimits() {
	const { credit, methods, tier } = useBillingOverview()

	const currency = computed(() => tier.data?.currency || 'INR')
	const current = computed(() => tier.data?.current)
	const progress = computed(() => tier.data?.progress)
	// The figures the server-create check compares, both before tax.
	const spendingLimit = computed(() => Number(tier.data?.spending_limit ?? 0))
	const runningMonthly = computed(() => Number(tier.data?.running_monthly ?? 0))
	// The two figures above read 0 until the tier loads; show them only once known.
	const limitKnown = computed(() => Boolean(tier.data))
	const limitFailed = computed(() => Boolean(tier.error) && !tier.data)
	const nextLevel = computed(() => tier.data?.next ?? null)
	const hasActiveMethod = computed(() =>
		(methods.data ?? []).some((method) => method.status === 'Active'),
	)

	const payingSince = computed(() => {
		const firstPaidAt = progress.value?.first_paid_at
		if (!firstPaidAt) return null
		const months = Math.max(
			0,
			Math.floor(
				(Date.now() - new Date(firstPaidAt).getTime()) /
					(1000 * 60 * 60 * 24 * 30),
			),
		)
		return months < 1
			? '< 1 month'
			: `${months} month${months === 1 ? '' : 's'}`
	})

	const limitRatio = computed(() =>
		spendLimitRatio(runningMonthly.value, spendingLimit.value),
	)
	const resourcesUsed = computed(() =>
		Number(progress.value?.resources_used ?? 0),
	)
	const resourceRatio = computed(() => {
		const cap = Number(current.value?.max_resource_count ?? 0)
		return cap ? Math.min(1, resourcesUsed.value / cap) : 0
	})
	const record = computed(() =>
		[
			payingSince.value ? `Customer for ${payingSince.value}` : null,
			Number(progress.value?.last_paid_invoice_amount) > 0
				? `Last paid invoice ${money(progress.value!.last_paid_invoice_amount, currency.value, { trimTrailingZeros: true })}`
				: null,
		]
			.filter(Boolean)
			.join(' · '),
	)

	function requirementsFor(level: TierLevel): Requirement[] {
		const paid = Number(progress.value?.paid_invoices ?? 0)
		const cumulative = Number(progress.value?.cumulative_paid ?? 0)
		if (level.sequence <= 0) {
			return [
				{
					text: 'Card or prepaid credits',
					met: hasActiveMethod.value || Number(credit.data?.balance ?? 0) > 0,
				},
			]
		}

		const requirements: Requirement[] = []
		if (level.min_paid_invoices) {
			const count = level.min_paid_invoices
			requirements.push({
				text: `${count} paid invoice${count === 1 ? '' : 's'}`,
				met: paid >= count,
			})
		}
		if (level.min_cumulative_paid)
			requirements.push({
				text: `${money(level.min_cumulative_paid, currency.value, { trimTrailingZeros: true })} paid`,
				met: cumulative >= Number(level.min_cumulative_paid),
			})
		return requirements.length
			? requirements
			: [{ text: 'No additional requirements', met: true }]
	}

	const levels = computed(() => {
		const all = (tier.data?.all_levels ?? []).filter(
			(level): level is TierLevel => Boolean(level),
		)
		const currentIndex = all.findIndex(
			(level) => level.tier === current.value?.tier,
		)
		return all.map((level, index) => ({
			...level,
			state: (index < currentIndex
				? 'reached'
				: index === currentIndex
					? 'current'
					: 'locked') as RungState,
		}))
	})

	function tierLabel(level: TierLevel | null | undefined): string {
		return level?.tier || '—'
	}
	function reloadAfterMethodAdded(): void {
		tier.reload()
		methods.reload()
	}

	return {
		tier,
		currency,
		current,
		progress,
		spendingLimit,
		runningMonthly,
		limitKnown,
		limitFailed,
		nextLevel,
		hasActiveMethod,
		limitRatio,
		resourcesUsed,
		resourceRatio,
		record,
		levels,
		requirementsFor,
		tierLabel,
		reloadAfterMethodAdded,
		reload: () => tier.reload(),
	}
}
