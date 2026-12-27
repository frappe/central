import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import { runInNewContext } from 'node:vm'
import typescript from 'typescript'

const source = readFileSync(
	new URL('../src/lib/authRedirect.ts', import.meta.url),
	'utf8',
)
const exports = {}
runInNewContext(
	typescript.transpileModule(source, {
		compilerOptions: { module: typescript.ModuleKind.CommonJS },
	}).outputText,
	{
		exports,
		URL,
		URLSearchParams,
		window: { location: { origin: 'https://central.example.com' } },
		require: () => ({
			queryString: (value) => (typeof value === 'string' ? value : ''),
		}),
	},
)
const { signInDestination } = exports

test('sign-in returns to the mailbox callback with its query', () => {
	const callback =
		'/api/method/central.api.email_oauth.callback?state=s1&code=c1'
	assert.equal(signInDestination({ 'redirect-to': callback }), callback)
	assert.equal(
		signInDestination({
			'redirect-to': `https://central.example.com${callback}`,
		}),
		callback,
	)
})

test('sign-in returns to the support access page with its signed query', () => {
	const page =
		'/support-access?access=SUP-ACC-00001&email=a%40b.test&_signature=s1'
	assert.equal(signInDestination({ 'redirect-to': page }), page)
	for (const value of [
		'https://evil.example.com/support-access?access=SUP-ACC-00001',
		'/support-access-evil?access=SUP-ACC-00001',
	]) {
		assert.equal(
			signInDestination({ 'redirect-to': value }),
			'/dashboard/servers',
			value,
		)
	}
})

test('sign-in refuses a foreign origin or a lookalike callback path', () => {
	for (const value of [
		'https://evil.example.com/api/method/central.api.email_oauth.callback?state=s1',
		'//evil.example.com/api/method/central.api.email_oauth.callback?state=s1',
		'/api/method/central.api.email_oauth.callback_evil?state=s1',
		'/api/method/central.api.email_oauth.callback',
		'/api/method/central.api.other?next=/api/method/central.api.email_oauth.callback?',
	]) {
		assert.equal(
			signInDestination({ 'redirect-to': value }),
			'/dashboard/servers',
			value,
		)
	}
})

test('sign-in carries a connector return and the AI app that sent it to the onboarding', () => {
	assert.equal(
		signInDestination({
			product: 'crm',
			return_to: 'https://mcp.example.com/connect/return?flow=f1',
			utm_source: 'chatgpt',
		}),
		'/dashboard/onboarding/site?product=crm&return_to=https%3A%2F%2Fmcp.example.com%2Fconnect%2Freturn%3Fflow%3Df1&utm_source=chatgpt',
	)
	assert.equal(
		signInDestination({ product: 'crm' }),
		'/dashboard/onboarding/site?product=crm',
	)
})
