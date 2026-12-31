// What central.services.api.ai answers with. Grove owns the keys and each key's policy:
// Central lists them masked, and a key's secret is shown once, in the answer that mints it.

export type AIDialect = 'openai' | 'anthropic'

export interface AIModel {
	// The key a caller sends: `provider/model_id`.
	name: string
	provider: string
	// What the provider is called; Grove sends the slug when no name is set.
	provider_display_name: string
	model_id: string
	// What the model is called; Grove sends the id when no name is set.
	display_name: string
	// Whether the provider keeps nothing of a request once it is answered.
	zero_data_retention: boolean
	// What the model takes and what it gives: text, image, embeddings, ...
	input_modalities: string[]
	output_modalities: string[]
	// The API surfaces this model answers on.
	dialects: AIDialect[]
	// Each path it answers on, under the API's base: `/openai` + `/v1/chat/completions`.
	endpoints: { dialect: AIDialect; path: string }[]
	// The models a request sending `"server_fallbacks": true` moves to when this one fails,
	// nearest first, only those the team may call. The gateway tries up to 3.
	fallbacks: string[]
}

// One rate limit: a metric over a window, on every model (blank `model_key`, each model counted
// on its own) or on one model alone, which then stands in for the blank row there. A `value` of
// 0 is no limit. `concurrent_sessions` is the requests and realtime sessions open at once: it has
// no window, so `window` is blank.
export interface AIRateLimit {
	model_key: string
	// Where a row naming a vendor's model holds; blank holds everywhere.
	geography?: string
	metric: 'requests' | 'total_tokens' | 'concurrent_sessions' | string
	window: '' | '1m' | '1h' | '1d' | '1M' | string
	value: number
}

// An IPv4 or IPv6 address or range the team's keys may be used from.
export interface AIAllowedIp {
	ip_range: string
	note: string
}

// USD, as of Grove's last pull. `capped` is Σ the live keys' monthly caps; `committed` is what
// this month has spoken for of the tier's `spend_limit`: each live key's cap or its month's spend,
// whichever is more, plus what revoked keys spent. Grove checks a raise against `committed`.
// Credit and invoices are Central's wallet and invoicing, not Grove's.
export interface AISpend {
	month_spent: number
	capped: number
	committed: number
	spend_limit: number
	// The team's rate limits; none: uncapped. `limit_scope` says who they are counted for: the
	// team as a whole on each model (shown on the Models tab), or each key on its own with every
	// model together (shown on the API keys tab).
	limits: AIRateLimit[]
	limit_scope: 'Model' | 'Key'
	suspended: boolean
	// Whether the gateways keep the team's prompts and outputs for a short time, for support.
	log_payloads: boolean
	// None: the keys work from any address.
	allowed_ips: AIAllowedIp[]
}

// Where a key may be minted, and the gateway its keys call.
export interface AIGeography {
	name: string
	label: string
	// null while the geography has no gateway yet: a key cannot be minted there
	endpoint: string | null
	is_default: boolean
}

// This month so far, with the window, when Grove last counted, and one total per day
// so far for the overview's sparklines.
export interface AIMonthUsage {
	requests: number
	tokens: number
	cost: number
	from_date: string
	to_date: string
	as_of: string | null
	daily: Omit<AIUsageDay, 'model'>[]
}

export interface AIState {
	enabled: boolean
	// Grove is down or in maintenance: nothing else is filled in.
	unavailable?: boolean
	// A converted trial's key is on its way to the team: no key is created until it lands.
	key_handover_pending?: boolean
	// The share of a key's monthly cap at which the team is told; 0 is off.
	key_cap_alert_percent?: number
	spend?: AISpend
	usage?: AIMonthUsage
	// No usage of the team has landed at Grove yet. Never true again once one has.
	awaiting_first_request?: boolean
	geographies?: AIGeography[]
	// The rate this month's usage is billed at in the team's currency; null for a USD team.
	billing_rate?: AIBillingRate | null
}

export interface AIBillingRate {
	currency: string
	// One US dollar in `currency`, fixed for the month.
	rate: number
	// The accounting system's date for the rate; before the 1st when it had none that day.
	rate_date: string
	month: string
}

export interface AIUsageModel {
	model: string
	requests: number
	tokens: number
	cost: number
}

// One day of one model. Every day of the period is present, zeros included.
export interface AIUsageDay {
	day: string
	model: string
	requests: number
	tokens: number
	cost: number
}

// What the team used over a period: requests and cost (USD), in total, per model and
// per day. Grove does the sums.
export interface AIUsage {
	period: string
	from_date: string
	to_date: string
	as_of: string | null
	totals: { requests: number; tokens: number; cost: number }
	models: AIUsageModel[]
	daily: AIUsageDay[]
}

// A named period, and one API key by name, or every key when absent.
export interface UsageFilters {
	period: string
	key?: string
}

// A key as listed: never its secret. Its geography never changes; its cap, whole USD, may.
export interface AIApiKey {
	name: string
	title: string
	status: 'active' | 'revoked'
	creation: string
	masked: string
	geography: string
	// The base URL for both API surfaces, of the key's own geography.
	gateway_url: string
	// USD: what the key may spend a month and what it spent this month.
	cap: number
	month_spent: number
	// When Grove revokes the key on its own, UTC. Null: the key does not expire.
	expires_at: string | null
	// The last UTC day the key served a request, as Grove counted it. Null: no use on record.
	last_used: string | null
}

// What a new key is minted with.
export interface NewKey {
	label: string
	geography: string
	cap: number
	// One of Grove's rules ('1 Day', '7 Days', '14 Days', '30 Days'), counted from the mint.
	// Left out: the key does not expire.
	expiry?: string
}

// A key just minted: the only answer that carries its secret, with what it may call.
export interface MintedKey {
	name: string
	label: string
	geography: string
	gateway_url: string
	api_key: string
	models: AIModel[]
}
