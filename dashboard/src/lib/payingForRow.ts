import { siteVisual } from '@/lib/serverMap'
import { subscriptionTitle } from '@/lib/subscriptions'
import { __ } from '@/lib/translate'
import type {
	PayingForItem,
	ServiceRow,
	SubscriptionRow,
} from '@/types/billing'

type BadgeTheme = 'gray' | 'red' | 'blue' | 'green' | 'amber' | 'violet'

export const serverPlan = (
	sub: SubscriptionRow,
): { name: string; details: string } => {
	const [name = '', ...specs] = (sub.plan_title ?? '').split(/\s+[—–]\s+/)

	if (name === subscriptionTitle(sub))
		return { name: '', details: sub.region || sub.billing_cycle }

	return {
		name,
		details:
			[...specs, sub.region].filter(Boolean).join(' · ') || sub.billing_cycle,
	}
}

const statusInfo = (
	sub: SubscriptionRow,
): { label: string; theme: BadgeTheme } | null => {
	if (sub.status === 'Terminated')
		return { label: __('Terminated'), theme: 'gray' }

	if (sub.account_standing === 'Suspended')
		return { label: __('Suspended'), theme: 'amber' }

	if (!sub.enabled) return { label: __('Paused'), theme: 'gray' }

	if (sub.status === 'Stopped') return { label: __('Stopped'), theme: 'gray' }

	return null
}

export const serviceIcon = (s: ServiceRow): string => {
	const key = `${s.resource_type || ''} ${s.title || ''}`.toLowerCase()

	if (/token|ai/.test(key)) return 'lucide-sparkles'

	if (/pdf|print/.test(key)) return 'lucide-file-text'

	if (/mail/.test(key)) return 'lucide-mail'

	if (/storage|object/.test(key)) return 'lucide-archive'

	return 'lucide-gauge'
}

export const usageLabel = (s: ServiceRow): string => {
	const unit = s.unit || 'units'

	if (s.settlement_mode === 'Prepaid Pack' && s.allowance) {
		const remaining = Math.max(0, s.allowance - s.period_usage)

		return __('{0} / {1} {2} left', [
			remaining.toLocaleString(),
			s.allowance.toLocaleString(),
			unit,
		])
	}

	const included = s.allowance
		? ` of ${s.allowance.toLocaleString()} incl.`
		: ''

	return `${s.period_usage.toLocaleString()} ${unit}${included}`
}

const exhausted = (s: ServiceRow): boolean =>
	s.settlement_mode === 'Prepaid Pack' &&
	s.allowance > 0 &&
	s.period_usage >= s.allowance

const overAllowance = (s: ServiceRow): boolean =>
	s.allowance > 0 && s.period_usage > s.allowance

interface RowStatus {
	label: string
	theme: BadgeTheme
	dot: string
}

const STATUS_DOTS: Partial<Record<BadgeTheme, string>> = {
	green: siteVisual('Running').dot,
	gray: siteVisual('Stopped').dot,
	amber: siteVisual('Pending').dot,
	red: siteVisual('Failed').dot,
}

const withDot = (label: string, theme: BadgeTheme): RowStatus => ({
	label,
	theme,
	dot: STATUS_DOTS[theme] ?? '',
})

const serviceStatus = (service: ServiceRow): RowStatus => {
	if (exhausted(service)) return withDot(__('Exhausted'), 'amber')

	if (overAllowance(service)) return withDot(__('Over'), 'amber')

	return withDot(__('Active'), 'green')
}

export const rowStatus = (row: PayingForItem): RowStatus | null => {
	if (row.kind === 'service') return serviceStatus(row.service)

	const flagged = statusInfo(row.sub)

	if (flagged) return withDot(flagged.label, flagged.theme)

	if (!row.sub.status) return null

	const { label, badgeTheme, dot } = siteVisual(row.sub.status)

	return { label, theme: badgeTheme, dot }
}

export const showRate = (row: {
	cost: number | null
	sub: SubscriptionRow
}): boolean => {
	if (row.sub.monthly_rate == null || row.sub.status === 'Terminated')
		return false

	if (row.cost == null) return true

	return Math.abs(row.sub.monthly_rate - row.cost) >= 0.005
}
