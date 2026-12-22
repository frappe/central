import { useCall } from 'frappe-ui'
import { computed } from 'vue'
import { API, method } from '@/api/methods'
import { useSession } from '@/composables/useSession'
import { teamParams, whenTeamReady } from '@/composables/useTeamScope'
import { reportError } from '@/lib/feedback'
import { money } from '@/lib/format'
import { __ } from '@/lib/translate'
import type { CollectionStatus, InvoiceDetail } from '@/types/billing'

export function useInvoiceDetail() {
	const { activeTeam } = useSession()
	const collection = useCall<CollectionStatus, { team: string }>({
		url: method(API.collectionStatus),
		params: teamParams,
		immediate: false,
		refetch: true,
	})
	const detail = useCall<InvoiceDetail, { name: string }>({
		url: method(API.invoice),
		immediate: false,
	})
	whenTeamReady(() => collection.reload())

	// An Outstanding invoice is paid only once it is issued.
	const isPreparing = computed(
		() => detail.data?.status === 'Outstanding' && !detail.data.is_issued,
	)
	const isPayable = computed(
		() =>
			Boolean(detail.data?.is_issued) &&
			['Outstanding', 'Overdue'].includes(String(detail.data?.status)),
	)
	const isOverdue = computed(() => detail.data?.status === 'Overdue')
	const settling = computed(
		() => isPayable.value && Boolean(detail.data?.payment_in_progress),
	)
	const hasDue = computed(() => Number(detail.data?.expected_collection) > 0)
	const manualMode = computed(
		() => collection.data?.collection_mode === 'Manual Checkout',
	)
	const paidWithIcon = computed(() =>
		/upi/i.test(detail.data?.paid_with?.method_type ?? '')
			? 'lucide-smartphone'
			: 'lucide-credit-card',
	)

	async function load(name: string): Promise<InvoiceDetail | null> {
		try {
			return await detail.submit({ name })
		} catch (error) {
			reportError(error, { title: __("Couldn't open the invoice") })
			return null
		}
	}
	// A background refresh after a payment; the panel keeps the invoice it shows.
	function reload(name?: string): void {
		if (name) detail.submit({ name }).catch(() => {})
	}
	function eventDetail(event: {
		detail: string | null
		amount: number
		currency?: string
	}): string {
		const parts: string[] = []
		if (event.amount)
			parts.push(money(event.amount, event.currency || detail.data?.currency))
		if (event.detail) parts.push(event.detail)
		return parts.join(' · ')
	}

	return {
		activeTeam,
		collection,
		detail,
		isPreparing,
		isPayable,
		isOverdue,
		settling,
		hasDue,
		manualMode,
		paidWithIcon,
		load,
		reload,
		eventDetail,
	}
}
