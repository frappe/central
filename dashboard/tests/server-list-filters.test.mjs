import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import { runInNewContext } from 'node:vm'
import typescript from 'typescript'

function load(path, dependencies = {}) {
	const source = readFileSync(new URL(path, import.meta.url), 'utf8')
	const exports = {}
	runInNewContext(
		typescript.transpileModule(source, {
			compilerOptions: { module: typescript.ModuleKind.CommonJS },
		}).outputText,
		{ exports, require: (name) => dependencies[name] },
	)
	return exports
}

const { getServerFilters, getServerFilterParameters } = load(
	'../src/lib/serverListFilters.ts',
	{ '@/lib/auth': load('../src/lib/auth.ts', { 'frappe-ui': {} }) },
)

test('the URL restores the creator, image and region filters', () => {
	const filters = getServerFilters({
		status: 'stopped',
		creator: 'raghav@example.com',
		image: 'Frappe',
		region: 'Mumbai',
	})

	assert.deepEqual(
		{ ...filters },
		{
			created: 'raghav@example.com',
			name: 'Frappe',
			region: 'Mumbai',
		},
	)
})

test('filters round-trip through the URL and a cleared filter drops its parameter', () => {
	const parameters = getServerFilterParameters({
		created: 'arya@example.com',
		name: '',
	})

	assert.deepEqual(
		{ ...parameters },
		{
			creator: 'arya@example.com',
			image: undefined,
			region: undefined,
		},
	)
	assert.deepEqual(
		{ ...getServerFilters(parameters) },
		{ created: 'arya@example.com' },
	)
})
