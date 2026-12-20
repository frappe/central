// ── Money ──────────────────────────────────────────────────────────────────
// Display-only. Billing stores integer minor units (ADR 0003), but the dashboard
// endpoints already serialize MAJOR-unit numbers plus a `currency`, so the UI
// only formats what the backend returns — it never does money math.

const CURRENCY_SYMBOL: Record<string, string> = { INR: '₹', USD: '$' }

export function currencySymbol(currency: string): string {
	return CURRENCY_SYMBOL[currency] ?? ''
}

/** "₹5,000.00" — symbol + two-decimal grouped major units.
 *  Pass `trimTrailingZeros` to drop the decimals for whole amounts, e.g. plan
 *  prices ("₹4,000" instead of "₹4,000.00"). */
export function money(
	amount: number | null | undefined,
	currency = 'INR',
	{ trimTrailingZeros = false }: { trimTrailingZeros?: boolean } = {},
): string {
	const value = Number(amount ?? 0)
	const decimals = trimTrailingZeros && Number.isInteger(value) ? 0 : 2
	const major = value.toLocaleString(undefined, {
		minimumFractionDigits: decimals,
		maximumFractionDigits: decimals,
	})
	return `${currencySymbol(currency)}${major}`
}

/** "$12.50" to the cent; a positive amount under half a cent reads "<$0.01", not "$0.00". */
export function usd(amount: number | null | undefined): string {
	const value = Number(amount ?? 0)
	if (value > 0 && value < 0.005) return '<$0.01'
	return value.toLocaleString(undefined, { style: 'currency', currency: 'USD' })
}

/** Signed amount for ledgers: "+ ₹5,000.00" / "− ₹5,003.20". */
export function signedMoney(
	amount: number | null | undefined,
	currency = 'INR',
	isCredit = true,
): string {
	const sign = isCredit ? '+' : '−'
	return `${sign} ${money(Math.abs(Number(amount ?? 0)), currency)}`
}

/** "1.3K", "112K", "2.4M" — a count that must fit a chip or a caption. */
export function compactNumber(value: number): string {
	return new Intl.NumberFormat(undefined, {
		notation: 'compact',
		maximumFractionDigits: 1,
	}).format(value)
}

export { formatDateTime as formatSyncedAt } from '@/lib/datetime'

export function capitalise(s: string | null | undefined): string {
	return s ? s.charAt(0).toUpperCase() + s.slice(1) : ''
}

export function plural(n: number, word: string, pluralWord?: string): string {
	return `${n} ${n === 1 ? word : (pluralWord ?? `${word}s`)}`
}

/** ISO date (no time) → short label, e.g. "Jul 7, 2026". Returns '' when unset. */
export function formatDate(value: string | null | undefined): string {
	if (!value) return ''
	const date = new Date(value.replace(' ', 'T'))
	if (Number.isNaN(date.getTime())) return ''
	return date.toLocaleDateString(undefined, {
		month: 'short',
		day: 'numeric',
		year: 'numeric',
	})
}

/** Unix seconds -> short date and time, e.g. "Sep 17, 10:42 PM". Returns '' when unset. */
export function formatUnixTime(seconds: number | null | undefined): string {
	if (!seconds) return ''
	const date = new Date(seconds * 1000)
	if (Number.isNaN(date.getTime())) return ''
	return date.toLocaleString(undefined, {
		month: 'short',
		day: 'numeric',
		hour: '2-digit',
		minute: '2-digit',
	})
}

const compactFormat = new Intl.NumberFormat('en', {
	notation: 'compact',
	maximumFractionDigits: 1,
})

export const compactMoney = (value: number, currency: string): string =>
	`${currencySymbol(currency)}${compactFormat.format(value).toLowerCase()}`
