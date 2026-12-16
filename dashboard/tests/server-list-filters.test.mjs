import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import { runInNewContext } from 'node:vm'
import typescript from 'typescript'

function load(path, dependencies = {}, globals = {}) {
	const source = readFileSync(new URL(path, import.meta.url), 'utf8')
	const exports = {}
	runInNewContext(
		typescript.transpileModule(source, {
			compilerOptions: { module: typescript.ModuleKind.CommonJS },
		}).outputText,
		{ exports, require: (name) => dependencies[name], ...globals },
	)
	return exports
}

const storage = new Map()
const sessionStorage = {
	getItem: (key) => storage.get(key) ?? null,
	setItem: (key, value) => storage.set(key, value),
	removeItem: (key) => storage.delete(key),
}

const {
	getServerListQuery,
	getServerListParameters,
	saveServerListQuery,
	getSavedServerListQuery,
	hasServerListParameters,
} = load(
	'../src/lib/serverListFilters.ts',
	{ '@/lib/auth': load('../src/lib/auth.ts', { 'frappe-ui': {} }) },
	{ sessionStorage },
)

const plain = (value) => JSON.parse(JSON.stringify(value))

test('the URL restores search, sort and filters', () => {
	const query = getServerListQuery({
		status: 'stopped',
		search: 'web',
		sort: 'name-asc',
		creator: 'raghav@example.com',
		image: 'Frappe',
		region: 'Mumbai',
	})

	assert.deepEqual(plain(query), {
		search: 'web',
		sort: { key: 'name', direction: 'asc' },
		filters: {
			status: 'stopped',
			created: 'raghav@example.com',
			name: 'Frappe',
			region: 'Mumbai',
		},
	})
	assert.deepEqual(plain(getServerListQuery({}).sort), {
		key: 'created',
		direction: 'desc',
	})
	assert.equal(getServerListQuery({ sort: 'none' }).sort, null)
})

test('the list round-trips through the URL and drops empty and default values', () => {
	const parameters = getServerListParameters({
		search: '',
		sort: { key: 'created', direction: 'desc' },
		filters: { created: 'arya@example.com', name: '' },
	})

	assert.deepEqual(plain(parameters), { creator: 'arya@example.com' })
	assert.deepEqual(plain(getServerListQuery(parameters).filters), {
		created: 'arya@example.com',
	})
	assert.equal(
		getServerListParameters({ search: '', sort: null, filters: {} }).sort,
		'none',
	)
})

test('each team keeps its own saved list, and clearing it removes the entry', () => {
	saveServerListQuery('team-a', { status: 'stopped', pilot: 'x' })

	assert.deepEqual(plain(getSavedServerListQuery('team-a')), {
		status: 'stopped',
	})
	assert.equal(getSavedServerListQuery('team-b'), null)

	assert.equal(hasServerListParameters({ pilot: 'x' }), false)
	assert.equal(hasServerListParameters({ status: 'running' }), true)

	saveServerListQuery('team-a', { status: undefined })
	assert.equal(getSavedServerListQuery('team-a'), null)
})

test('a damaged saved list is removed and the list opens without filters', () => {
	for (const damaged of ['{}', '[]', 'null', '{"status":1}', 'not json']) {
		storage.set('server-list-query:team-a', damaged)

		assert.equal(getSavedServerListQuery('team-a'), null)
		assert.equal(storage.has('server-list-query:team-a'), false)
	}
})

test('no status hides terminated servers, and a picked status shows only its own', () => {
	const { isInStatusFilter } = load('../src/lib/serverMap.ts', {
		'@/lib/status': { displayStatus: () => '', isSleeping: () => false },
		'@/lib/translate': { __: (text) => text },
		'@/lib/units': {},
	})
	const row = (key) => ({ visual: { key } })

	assert.equal(isInStatusFilter(row('active'), ''), true)
	assert.equal(isInStatusFilter(row('terminated'), ''), false)
	assert.equal(isInStatusFilter(row('terminated'), 'terminated'), true)
	assert.equal(isInStatusFilter(row('active'), 'terminated'), false)
})
