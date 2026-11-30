import { useCall } from 'frappe-ui'
import { computed } from 'vue'
import { API, method } from '@/api/methods'
import { features } from '@/lib/features'
import { submitOrThrow } from '@/lib/frappeCall'
import { __ } from '@/lib/translate'
import type { AffiliateProgram, AffiliateSource } from '@/types/affiliates'

// One shared read, so the settings tab, its badge and the sidebar item change together.
// immediate:false keeps the request out of module import; the first consumer loads it.
const programCall = useCall<AffiliateProgram>({
	url: method(API.getAffiliate),
	immediate: false,
})

const membershipCall = useCall<AffiliateProgram, { joined: boolean }>({
	url: method(API.setAffiliateProgram),
	method: 'POST',
	immediate: false,
})

async function setJoined(joined: boolean): Promise<void> {
	await submitOrThrow(membershipCall, { joined })
	await programCall.reload()
}

/** The product filter value for teams without a product. The backend reads it as FRAPPE_CLOUD. */
export const NO_PRODUCT = 'frappe-cloud'

/** The sources Make a link offers. Old signups keep the ID, so never change one. */
function getSources(): AffiliateSource[] {
	return [
		{ name: 'frappe-blog', title: __('Frappe Blog') },
		{ name: 'frappe-docs', title: __('Frappe Docs') },
		{ name: 'frappe-forum', title: __('Frappe Forum') },
		{ name: 'frappe-school', title: __('Frappe School') },
		{ name: 'instagram', title: __('Instagram') },
		{ name: 'linkedin', title: __('LinkedIn') },
		{ name: 'newsletter', title: __('Newsletter') },
		{ name: 'reddit', title: __('Reddit') },
		{ name: 'x', title: __('X') },
		{ name: 'youtube', title: __('YouTube') },
	]
}

/** The name of a source. No source reads as Direct; one typed by hand reads as typed. */
function sourceLabel(value: string | null): string {
	if (!value) return __('Direct')
	return getSources().find((item) => item.name === value)?.title ?? value
}

/** The name of a product. No product reads as Frappe Cloud. */
function productLabel(value: string | null): string {
	if (!value) return __('Frappe Cloud')
	const product = programCall.data?.products.find((item) => item.name === value)
	return product?.title ?? value
}

export function useAffiliate() {
	// Guarded so consumers that mount together fetch once. A failed read waits for Retry,
	// since the sidebar reads this inside a computed and must not refetch on every change.
	// The backend refuses the read while the flag is off.
	if (
		features.affiliates &&
		!programCall.data &&
		!programCall.loading &&
		!programCall.error
	)
		programCall.reload()

	const affiliate = computed(() => programCall.data?.affiliate ?? null)

	return {
		affiliate,
		cookieDays: computed(() => programCall.data?.cookie_days ?? null),
		/** Loaded, and the user never joined. Unknown while loading or after a failed read. */
		isNew: computed(() =>
			Boolean(programCall.data && !programCall.data.affiliate),
		),
		products: computed(() =>
			(programCall.data?.products ?? []).filter((product) => product.enabled),
		),
		sources: getSources(),
		sourceLabel,
		productLabel,
		isJoined: computed(() => affiliate.value?.status === 'Active'),
		isPausedByFrappe: computed(() =>
			Boolean(affiliate.value && !affiliate.value.enabled),
		),
		loading: computed(() => programCall.loading),
		error: computed(() => programCall.error),
		saving: computed(() => membershipCall.loading),
		reload: () => programCall.reload(),
		setJoined,
	}
}
