import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { createRequire } from 'node:module'
import test from 'node:test'
import { runInNewContext } from 'node:vm'
import { compileScript, parse } from '@vue/compiler-sfc'
import typescript from 'typescript'
import {
	createRenderer,
	defineComponent,
	h,
	nextTick,
	reactive,
	ref,
} from 'vue'

const require = createRequire(import.meta.url)

const __ = (text, values = []) =>
	text.replace(/\{(\d+)\}/g, (match, index) => String(values[index] ?? match))

const money = (amount, currency = 'INR') =>
	`${currency === 'INR' ? '₹' : `${currency} `}${Number(amount).toLocaleString('en-IN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`

function loadComponent(path, dependencies = {}) {
	const source = readFileSync(new URL(path, import.meta.url), 'utf8')
	const code = compileScript(parse(source).descriptor, {
		id: path,
		inlineTemplate: true,
	}).content
	const exports = {}
	const compiled = typescript.transpileModule(code, {
		compilerOptions: { module: typescript.ModuleKind.CommonJS },
	}).outputText
	runInNewContext(compiled, {
		exports,
		require: (name) =>
			dependencies[name] ??
			(name === '@/lib/translate' ? { __ } : require(name)),
	})
	return exports.default
}

const renderer = createRenderer({
	createElement: (name) => ({ name, props: {}, children: [], parent: null }),
	createText: (text) => ({ name: '#text', text, children: [], parent: null }),
	createComment: (text) => ({
		name: '#comment',
		text,
		children: [],
		parent: null,
	}),
	patchProp: (node, key, _previous, value) => {
		node.props[key] = value
	},
	setText: (node, text) => {
		node.text = text
	},
	setElementText: (node, text) => {
		node.children = []
		node.text = text
	},
	insert(node, parent, anchor = null) {
		if (node.parent)
			node.parent.children.splice(node.parent.children.indexOf(node), 1)
		const index = anchor ? parent.children.indexOf(anchor) : -1
		parent.children.splice(index < 0 ? parent.children.length : index, 0, node)
		node.parent = parent
	},
	remove(node) {
		node.parent.children.splice(node.parent.children.indexOf(node), 1)
	},
	parentNode: (node) => node.parent,
	nextSibling: (node) =>
		node.parent?.children[node.parent.children.indexOf(node) + 1] ?? null,
})

function stub(name) {
	return defineComponent({
		inheritAttrs: false,
		setup:
			(_props, { attrs, slots }) =>
			() => {
				if (name === 'Dialog' && (attrs.open ?? attrs.modelValue) === false)
					return null
				return h(name, attrs, [
					...(slots.default?.() ?? []),
					...(slots.actions?.() ?? []),
				])
			},
	})
}

const ui = Object.fromEntries(
	[
		'Alert',
		'Badge',
		'Button',
		'Dialog',
		'LoadingText',
		'TextInput',
		'Tooltip',
	].map((name) => [name, stub(name)]),
)

const TranslatedText = defineComponent({
	props: { text: String },
	setup:
		(props, { slots }) =>
		() =>
			h('span', {}, [
				props.text,
				...(slots['0']?.() ?? []),
				...(slots['1']?.() ?? []),
			]),
})

function textOf(node) {
	if (!node) return ''
	if (node.name === '#text') return node.text ?? ''
	const parts = []
	if (node.props?.label) parts.push(String(node.props.label))
	if (node.text) parts.push(node.text)
	for (const child of node.children ?? []) parts.push(textOf(child))
	return parts.join(' ')
}

function findAll(node, predicate, out = []) {
	if (!node) return out
	if (predicate(node)) out.push(node)
	for (const child of node.children ?? []) findAll(child, predicate, out)
	return out
}

const NONZERO_FORECAST = {
	period_start: '2026-12-01',
	period_end: '2026-12-31',
	projected_total: 1180,
	subtotal: 1000,
	tax_amount: 180,
	tax_type: 'IGST',
	tax_label: 'IGST 18%',
	tax_note: 'incl. IGST 18%',
	limit_tax_note: 'incl. IGST 18%',
	credit_balance: 0,
	expected_collection: 1180,
	shortfall: 1180,
	days_remaining: 17,
	currency: 'INR',
	credit_alert: true,
	line_items: [],
	measured: 1000,
	estimated: 0,
	has_estimates: false,
	previous_total: null,
	previous_label: null,
}

function mountEstimatedCard({ runningMonthly = 0, spendingLimit = 0 } = {}) {
	let reloadCalls = 0
	const forecast = reactive({
		data: null,
		error: null,
		loading: false,
		reload: () => {
			reloadCalls += 1
		},
	})
	const currency = ref('INR')
	const EstimatedCard = loadComponent(
		'../src/components/billing/EstimatedCard.vue',
		{
			'frappe-ui': {
				...ui,
				dayjs: () => ({ format: () => 'December' }),
				useCall: () =>
					reactive({
						data: null,
						error: null,
						loading: false,
						reload() {},
						submit: async () => {},
					}),
			},
			'@/api/methods': { API: {}, method: (name) => name },
			'@/components/common/TranslatedText.vue': TranslatedText,
			'@/composables/useBillingOverview': {
				useBillingOverview: () => ({ forecast, currency }),
			},
			'@/composables/useCapabilities': {
				useCapabilities: () => ({ canManageBilling: ref(true) }),
			},
			'@/composables/useSession': {
				useSession: () => ({ activeTeam: ref('team-1') }),
			},
			'@/composables/useSpendingLimits': {
				useSpendingLimits: () => ({
					current: ref(spendingLimit > 0 ? { tier: 'Starter' } : null),
					spendingLimit: ref(spendingLimit),
					runningMonthly: ref(runningMonthly),
					limitKnown: ref(true),
					limitFailed: ref(false),
				}),
			},
			'@/composables/useTeamScope': { whenTeamReady() {} },
			'@/lib/feedback': { getErrorMessage: () => 'Error', successToast() {} },
			'@/lib/format': { currencySymbol: () => '₹', money },
		},
	)
	const root = { name: 'root', props: {}, children: [], parent: null }
	const app = renderer.createApp(EstimatedCard)
	app.mount(root)
	return {
		root,
		forecast,
		getReloadCalls: () => reloadCalls,
		unmount: () => app.unmount(),
	}
}

test('EstimatedCard shows error and Retry on initial forecast failure while keeping running cost visible', async () => {
	const mounted = mountEstimatedCard({ runningMonthly: 0, spendingLimit: 0 })
	try {
		mounted.forecast.error = new Error('HTTP 500')
		await nextTick()

		const cardRoot = mounted.root.children[0]
		const forecastSection = cardRoot.children[1]
		const forecastText = textOf(forecastSection)
		const cardText = textOf(cardRoot)

		assert.match(forecastText, /Couldn't load your estimated charges\./)
		assert.doesNotMatch(forecastText, /₹0\.00/)
		assert.doesNotMatch(forecastText, /nothing billed yet this cycle/)
		assert.doesNotMatch(forecastText, /See breakdown/)
		assert.match(cardText, /Running now:/)

		const retryButton = findAll(
			forecastSection,
			(node) => node.name === 'Button' && node.props.label === 'Retry',
		)[0]
		assert.ok(retryButton, 'Expected Retry button in forecast section')
		retryButton.props.onClick()
		assert.equal(mounted.getReloadCalls(), 1)

		// Simulated retry in flight keeps running costs visible.
		mounted.forecast.loading = true
		mounted.forecast.error = null
		await nextTick()
		assert.match(textOf(cardRoot), /Running now:/)

		// Simulated retry success restores ₹1,180.00 and clears error.
		mounted.forecast.loading = false
		mounted.forecast.data = NONZERO_FORECAST
		await nextTick()
		const recoveredText = textOf(cardRoot.children[1])
		assert.match(recoveredText, /₹1,180\.00/)
		assert.match(recoveredText, /See breakdown/)
		assert.doesNotMatch(recoveredText, /Couldn't load your estimated charges\./)
	} finally {
		mounted.unmount()
	}
})

test('EstimatedCard keeps the empty state for a genuine zero forecast', async () => {
	const mounted = mountEstimatedCard({ runningMonthly: 0, spendingLimit: 0 })
	try {
		mounted.forecast.data = {
			...NONZERO_FORECAST,
			projected_total: 0,
			subtotal: 0,
			measured: 0,
			tax_amount: 0,
			tax_label: null,
			tax_note: null,
			expected_collection: 0,
			shortfall: 0,
			credit_alert: false,
		}
		await nextTick()

		const forecastText = textOf(mounted.root.children[0].children[1])
		assert.match(forecastText, /₹0\.00/)
		assert.match(forecastText, /nothing billed yet this cycle/)
		assert.doesNotMatch(forecastText, /Couldn't load your estimated charges\./)
	} finally {
		mounted.unmount()
	}
})

test('EstimatedCard preserves previously loaded forecast on failed refresh', async () => {
	const mounted = mountEstimatedCard({
		runningMonthly: 1000,
		spendingLimit: 50000,
	})
	try {
		mounted.forecast.data = NONZERO_FORECAST
		await nextTick()

		mounted.forecast.error = new Error('Refresh failed')
		await nextTick()

		const forecastText = textOf(mounted.root.children[0].children[1])
		assert.match(forecastText, /₹1,180\.00/)
		assert.doesNotMatch(forecastText, /Couldn't load your estimated charges\./)
	} finally {
		mounted.unmount()
	}
})
