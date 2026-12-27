import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { createRequire } from 'node:module'
import test from 'node:test'
import { runInNewContext } from 'node:vm'
import typescript from 'typescript'

const require = createRequire(import.meta.url)
const vue = require('vue')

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

const route = vue.reactive({ query: {} })
const router = {
	replace: async ({ query }) => {
		route.query = Object.fromEntries(
			Object.entries(query).filter(([, value]) => value !== undefined),
		)
	},
}
const saved = []

const { useServerListRoute } = load(
	'../src/composables/useServerListRoute.ts',
	{
		vue,
		'vue-router': { useRoute: () => route, useRouter: () => router },
		'@/composables/useSession': {
			useSession: () => ({ activeTeam: vue.ref('team-a') }),
		},
		'@/lib/auth': load('../src/lib/auth.ts', { 'frappe-ui': {} }),
		'@/lib/serverListFilters': {
			saveServerListQuery: (team, query) => saved.push([team, { ...query }]),
		},
		'@/lib/serverMap': {
			STATUS_FILTERS: [{ key: 'active' }, { key: 'paused' }],
		},
	},
)

test('the map and the list read the same status, search and region from the URL', async () => {
	const map = useServerListRoute()
	const list = useServerListRoute()

	map.status.value = 'paused'
	map.search.value = 'arya'
	map.region.value = 'Mumbai'
	await Promise.resolve()

	assert.equal(list.status.value, 'paused')
	assert.equal(list.search.value, 'arya')
	assert.equal(list.region.value, 'Mumbai')
	assert.deepEqual(saved.at(-1), [
		'team-a',
		{ status: 'paused', search: 'arya', region: 'Mumbai' },
	])
})

test('an unknown status reads as all statuses', () => {
	route.query = { status: 'running' }
	assert.equal(useServerListRoute().status.value, '')
})
