import type { StripeElementStyle, StripeError } from '@stripe/stripe-js'

// Hand a started order to the gateway's hosted element, resolve when the customer
// finishes. Raw card/UPI data never touches our form — the gateway collects it.
// Ported from the legacy dashboard's utils/gateway.js.
//
// The backend's create_topup_order / setup_payment_method_order return an
// adapter_key plus gateway handles; this opens the matching sheet. Webhook-truth
// still applies: the caller confirms server-side after this resolves.

// A gateway order/handle bundle the backend returns from create_topup_order,
// setup_payment_method_order, initiate_card_setup, or pay_invoice_checkout. The
// `adapter_key` discriminates the rail, so a consumer that narrows on it sees only
// that rail's handles — never a Stripe field on a Razorpay order.

/** Fields every rail's order carries (amount/currency + setup/settlement bookkeeping). */
interface GatewayOrderBase {
	gateway?: string
	amount?: number
	currency?: string
	display_paypal?: boolean
	payment_method?: string
	attempt?: string
	created?: boolean
}

/** Razorpay hosted-sheet order (Checkout). */
export interface RazorpayOrder extends GatewayOrderBase {
	adapter_key: 'Razorpay'
	key_id?: string
	key?: string
	razorpay_key?: string
	order_id?: string
	razorpay_order_id?: string
	id?: string
	amount_in_subunits?: number
	customer_id?: string
	recurring?: number
	prefill?: { name?: string; email?: string; contact?: string }
}

/** Stripe in-app card order (PaymentIntent + Elements). */
export interface StripeOrder extends GatewayOrderBase {
	adapter_key: 'Stripe'
	publishable_key?: string | null
	client_secret?: string
}

/** PayPal directly-settled order (Buttons, ADR 0007). */
export interface PaypalOrder extends GatewayOrderBase {
	adapter_key: 'Paypal'
	client_id?: string
	order_id?: string
}

export type GatewayOrder = RazorpayOrder | StripeOrder | PaypalOrder

/** Payment handles a hosted sheet returns, verified server-side on confirm. */
export interface RazorpayHandles {
	razorpay_order_id?: string
	razorpay_payment_id?: string
	razorpay_signature?: string
}

/** The one payment method a Razorpay sheet shows. */
export type RazorpayMethod = 'card' | 'upi' | 'netbanking' | 'paypal'

const RAZORPAY_BLOCKS: Record<RazorpayMethod, string> = {
	card: 'Pay by card',
	upi: 'Pay by UPI',
	netbanking: 'Pay by netbanking',
	paypal: 'Pay with PayPal',
}

type RechargeInstrument = 'Card' | 'UPI' | 'Netbanking'

const RAZORPAY_METHOD_FOR_INSTRUMENT: Record<
	RechargeInstrument,
	RazorpayMethod
> = {
	Card: 'card',
	UPI: 'upi',
	Netbanking: 'netbanking',
}

function isRechargeInstrument(
	instrument: string,
): instrument is RechargeInstrument {
	return Object.prototype.hasOwnProperty.call(
		RAZORPAY_METHOD_FOR_INSTRUMENT,
		instrument,
	)
}

/** The sheet method for a recharge tile, so the sheet shows what the customer tapped. */
export function razorpayMethodFor(
	instrument?: string,
): RazorpayMethod | undefined {
	return instrument && isRechargeInstrument(instrument)
		? RAZORPAY_METHOD_FOR_INSTRUMENT[instrument]
		: undefined
}

interface RazorpayOptions {
	name?: string
	description?: string
	onlyMethod?: RazorpayMethod
}

interface PayPalCallbacks {
	onApprove?: (paypalOrderId: string) => void
	onError?: (error: unknown) => void
}

declare global {
	interface Window {
		Razorpay: new (
			options: Record<string, unknown>,
		) => {
			open: () => void
			on: (
				event: 'payment.failed',
				handler: (response: { error?: { description?: string } }) => void,
			) => void
		}
		paypal?: {
			Buttons: (config: Record<string, unknown>) => {
				render: (el: Element) => unknown
			}
		}
	}
}

function loadScript(src: string): Promise<void> {
	return new Promise((resolve, reject) => {
		if (document.querySelector(`script[src="${src}"]`)) return resolve()
		const s = document.createElement('script')
		s.src = src
		s.onload = () => resolve()
		s.onerror = () => reject(new Error(`Failed to load ${src}`))
		document.head.appendChild(s)
	})
}

// The customer closed the Checkout sheet. The message is the failure the sheet
// showed, or 'cancelled' for a plain close.
export class CheckoutClosedError extends Error {
	name = 'CheckoutClosedError'
}

// Razorpay Checkout — resolves with the payment handles to verify server-side.
// `onlyMethod` limits the sheet to one method: the recharge tile the customer
// tapped, or PayPal for a Via-Razorpay PayPal top-up (ADR 0005).
export async function openRazorpayCheckout(
	order: RazorpayOrder,
	{ name = 'Frappe Cloud', description = '', onlyMethod }: RazorpayOptions = {},
): Promise<RazorpayHandles> {
	await loadScript('https://checkout.razorpay.com/v1/checkout.js')
	return new Promise<RazorpayHandles>((resolve, reject) => {
		// The sheet shows a failure itself and offers a retry. When the customer then
		// closes it, the failure reason is the error; a plain close stays 'cancelled'.
		let failure = ''
		const options: Record<string, unknown> = {
			// Backend returns the publishable key id as `key_id`; keep older aliases.
			key: order.key_id || order.key || order.razorpay_key,
			order_id: order.order_id || order.razorpay_order_id || order.id,
			amount: order.amount_in_subunits || undefined,
			currency: order.currency,
			name,
			description,
			handler: (resp: RazorpayHandles) => {
				releaseRazorpayCheckout()
				resolve({
					razorpay_order_id: resp.razorpay_order_id,
					razorpay_payment_id: resp.razorpay_payment_id,
					razorpay_signature: resp.razorpay_signature,
				})
			},
			modal: {
				ondismiss: () => {
					releaseRazorpayCheckout()
					reject(new CheckoutClosedError(failure || 'cancelled'))
				},
			},
		}
		// Reuse the team's customer (also prefills top-ups); a mandate setup runs
		// Checkout in recurring mode — the only way Razorpay issues the token confirm
		// authorises.
		if (order.customer_id) options.customer_id = order.customer_id
		if (order.recurring) options.recurring = 1
		// Pre-populate name/email/contact: Razorpay does not fill these from
		// customer_id in recurring mode, so without this the sheet re-asks for the
		// contact details we already hold on the billing profile.
		if (order.prefill) options.prefill = order.prefill
		if (onlyMethod) {
			options.config = {
				display: {
					blocks: {
						only: {
							name: RAZORPAY_BLOCKS[onlyMethod],
							instruments: [{ method: onlyMethod }],
						},
					},
					sequence: ['block.only'],
					preferences: { show_default_blocks: false },
				},
			}
		}
		const sheet = new window.Razorpay(options)
		sheet.on('payment.failed', (response) => {
			failure =
				response.error?.description ||
				"The payment didn't go through. Try again, or choose another payment method."
		})
		holdRazorpayCheckout()
		try {
			sheet.open()
		} catch (error) {
			releaseRazorpayCheckout()
			throw error
		}
	})
}

const RAZORPAY_STYLE_ID = 'razorpay-checkout-clicks'
const RAZORPAY_CHECKOUT_SELECTOR = '.razorpay-container'

let stopRazorpayGuard: (() => void) | undefined

// Checkout is appended to body. An open dialog sets pointer-events:none on body,
// which the checkout inherits, and a pointerdown outside the dialog closes it.
function holdRazorpayCheckout() {
	releaseRazorpayCheckout()

	const style = document.createElement('style')
	style.id = RAZORPAY_STYLE_ID
	style.textContent = `${RAZORPAY_CHECKOUT_SELECTOR}{pointer-events:auto !important}`
	document.head.append(style)

	const guard = (event: Event) => {
		const node = event.target
		if (node instanceof Element && node.closest(RAZORPAY_CHECKOUT_SELECTOR))
			event.stopPropagation()
	}

	document.body.addEventListener('pointerdown', guard)
	stopRazorpayGuard = () => {
		style.remove()
		document.body.removeEventListener('pointerdown', guard)
		stopRazorpayGuard = undefined
	}
}

function releaseRazorpayCheckout() {
	stopRazorpayGuard?.()
}

// PayPal Buttons — PayPal is a directly-settled gateway (ADR 0007), so it runs its
// own approval flow (Buttons + a PayPal-hosted popup), not the Razorpay sheet. We
// render the buttons against the order create_topup_order already created; on
// approval the caller captures it server-side (confirm_topup) for webhook-truth.
export async function mountPayPalButtons(
	el: Element,
	order: PaypalOrder,
	{ onApprove, onError }: PayPalCallbacks = {},
): Promise<unknown> {
	if (!order?.client_id)
		throw new Error(
			'The PayPal client ID is missing, so PayPal payments cannot start. Choose another payment method, or contact support.',
		)
	// PayPal's SDK is keyed by client id + currency; load it once per pair.
	await loadScript(
		`https://www.paypal.com/sdk/js?client-id=${encodeURIComponent(order.client_id)}` +
			`&currency=${encodeURIComponent(order.currency ?? '')}&intent=capture`,
	)
	if (!window.paypal)
		throw new Error(
			'The PayPal payment library could not load. Check your connection and reload the page before starting a payment.',
		)
	return window.paypal
		.Buttons({
			createOrder: () => order.order_id,
			onApprove: (data: { orderID?: string }) =>
				onApprove?.(data.orderID || order.order_id || ''),
			onError: (e: unknown) => onError?.(e),
		})
		.render(el)
}

// Stripe draws the card field in its own iframe, so a class on our mount node
// never reaches the typed number or the placeholder. Pass the same tokens a
// text input uses, resolved to rgb() for the current theme.
export function stripeCardElementStyle(): StripeElementStyle {
	const text = tokenColor('--ink-gray-8')
	const placeholder = tokenColor('--ink-gray-4')
	const invalid = tokenColor('--ink-red-5')
	return {
		base: {
			color: text,
			iconColor: text,
			fontFamily: getComputedStyle(document.body).fontFamily,
			fontSize: '14px',
			'::placeholder': { color: placeholder },
		},
		invalid: {
			color: invalid,
			iconColor: invalid,
		},
	}
}

function tokenColor(variable: string): string {
	const probe = document.createElement('span')
	probe.style.color = `var(${variable})`
	document.body.appendChild(probe)
	const color = getComputedStyle(probe).color
	probe.remove()
	return color
}

// Central cancels an open intent once too many attempts failed. Stripe then refuses to
// confirm it; only the server can say how long the wait is.
export function isCancelledIntent(error: StripeError): boolean {
	const intent = error.setup_intent ?? error.payment_intent
	return (
		(error.code === 'setup_intent_unexpected_state' ||
			error.code === 'payment_intent_unexpected_state') &&
		intent?.status === 'canceled'
	)
}
