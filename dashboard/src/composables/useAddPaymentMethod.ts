// Add a recurring payment method on the Razorpay rail: a UPI Autopay mandate or a
// card mandate (ADR 0029).
// Ported from the legacy dashboard.
//
// setup_payment_method_order creates the Razorpay order; the customer authorises
// it in the hosted Checkout sheet; confirm_payment_method_order verifies the
// signature server-side and activates the mandate (#08). The mandate ceiling is
// the team's trust-tier cap — the backend owns that. The customer can choose a lower
// UPI Autopay limit, which the backend checks against the ceiling.
//
// Stripe card capture (SetupIntent + Stripe Elements) is a separate flow
// (useAddStripeCard); this covers the Razorpay/INR recurring path.

import { useCall } from 'frappe-ui'
import { computed, ref } from 'vue'
import { API, method } from '@/api/methods'
import { useSession } from '@/composables/useSession'
import { getErrorMessage, successToast } from '@/lib/feedback'
import {
	CheckoutClosedError,
	openRazorpayCheckout,
	type RazorpayOrder,
} from '@/lib/gateway'
import { __ } from '@/lib/translate'

interface MethodResult {
	payment_method: string
	status: string
	// Why the method could not be added, when status is Failed.
	message?: string
}

export function useAddPaymentMethod({
	onDone,
}: {
	onDone?: (res?: MethodResult) => void
} = {}) {
	const { activeTeam } = useSession()
	const setup = useCall<RazorpayOrder, Record<string, unknown>>({
		url: method(API.setupPaymentMethodOrder),
		method: 'POST',
		immediate: false,
	})
	const confirm = useCall<MethodResult, Record<string, unknown>>({
		url: method(API.confirmPaymentMethodOrder),
		method: 'POST',
		immediate: false,
	})
	// Tells the server the customer closed a UPI checkout, so its setup ends now.
	const settle = useCall<MethodResult, Record<string, unknown>>({
		url: method(API.confirmPaymentMethodOrder),
		method: 'POST',
		immediate: false,
	})
	const error = ref('')

	async function run(
		methodType: string,
		contact?: string,
		instrument?: string,
		afterDecline = false,
		maxAmount?: number,
		gateway?: string,
	): Promise<MethodResult | undefined> {
		error.value = ''
		try {
			const params: Record<string, unknown> = {
				team: activeTeam.value,
				method_type: methodType,
				// What the customer tapped. The backend resolves the rail from it, so an
				// INR card goes to Razorpay without anyone reading the card number.
				instrument: instrument || methodType,
				// Provenance: the customer arrived here from a card the other rail
				// refused. The server checks it against a real decline before recording
				// it, because the field feeds the gateway comparison.
				after_decline: afterDecline,
			}
			// A Razorpay card mandate needs a customer contact; the dialog collects it
			// inline when the billing profile has no phone.
			if (contact) params.contact = contact
			// The UPI Autopay limit the customer chose below the most the mandate can have.
			if (methodType === 'UPI Autopay' && maxAmount !== undefined)
				params.max_amount = maxAmount
			// The gateway of the tile the customer tapped. A network paused on one
			// gateway goes to another, so the tile, not the currency, names it.
			if (gateway) params.gateway = gateway
			await setup.submit(params)
			// useCall stores the failure rather than throwing it, so rethrow it here.
			// Otherwise a generic message replaces the server's, and the customer is
			// told "something went wrong" when the server said exactly what was wrong.
			if (setup.error) throw setup.error
			const order = setup.data
			if (!order) throw new Error('Could not start the payment method setup.')
			const handles = await openRazorpayCheckout(order, {
				name: 'Frappe Cloud',
				description: methodType === 'Card' ? 'Save card' : 'Set up UPI Autopay',
			}).catch((closed: unknown) => {
				const isClosedUpi =
					closed instanceof CheckoutClosedError && methodType === 'UPI Autopay'
				if (isClosedUpi && order.payment_method)
					settleClosedCheckout(order.payment_method)
				throw closed
			})
			await confirm.submit({ payment_method: order.payment_method, ...handles })
			if (confirm.error) throw confirm.error
			const res = confirm.data ?? undefined
			// A setup that expired while the checkout was open is not saved either.
			if (res?.status === 'Failed' || res?.status === 'Expired') {
				error.value = res.message ?? `Could not add ${methodType}`
				return
			}
			// Razorpay charges a recurring token only after the bank confirms it, which can take a while.
			successToast(
				res?.status === 'Pending Validation'
					? __('{0} saved. We will use it once your bank confirms it.', [
							methodType,
						])
					: __('{0} added', [methodType]),
			)
			onDone?.(res)
			return res
		} catch (e) {
			if ((e as Error)?.message === 'cancelled') return
			error.value = getErrorMessage(e, `Could not add ${methodType}`)
		}
	}

	// Best effort: the hourly job settles the setup if this call is lost, so a
	// failure here is not shown to the customer.
	function settleClosedCheckout(paymentMethod: string) {
		void settle.submit({
			payment_method: paymentMethod,
			is_checkout_closed: true,
		})
	}

	return {
		run,
		loading: computed(() => setup.loading || confirm.loading),
		error,
		clearError: () => (error.value = ''),
	}
}
