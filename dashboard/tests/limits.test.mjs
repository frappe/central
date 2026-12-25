import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import { runInNewContext } from 'node:vm'
import typescript from 'typescript'

const source = readFileSync(
	new URL('../src/lib/limits.ts', import.meta.url),
	'utf8',
)
const exports = {}
runInNewContext(
	typescript.transpileModule(source, {
		compilerOptions: { module: typescript.ModuleKind.CommonJS },
	}).outputText,
	{ exports, require: () => ({ compactNumber: (value) => String(value) }) },
)
const { limitChips } = exports

const row = (metric, window, value) => ({
	model_key: '',
	metric,
	window,
	value,
})

test('a limit on what is open at once reads as concurrent requests, after the rates', () => {
	// Grove sends the rows sorted by metric name, so this one arrives first.
	const chips = limitChips(
		[
			row('concurrent_sessions', '', 5),
			row('requests', '1m', 20),
			row('total_tokens', '1m', 100000),
		],
		'per key, across every model',
	)
	assert.equal(
		chips.map((chip) => chip.label).join(' · '),
		'20 RPM · 100000 TPM · 5 Concurrent Requests',
	)
	assert.equal(
		chips[2].text,
		'5 requests or realtime sessions open at once per key, across every model',
	)
})

test('a concurrent limit of 0 is no limit', () => {
	const [chip] = limitChips(
		[row('concurrent_sessions', '', 0)],
		'for the whole team',
	)
	assert.equal(chip.label, '∞ Concurrent Requests')
	assert.equal(
		chip.text,
		'No limit on requests or realtime sessions open at once for the whole team',
	)
})
