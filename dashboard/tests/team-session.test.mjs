import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { createRequire } from 'node:module'
import test from 'node:test'
import { runInNewContext } from 'node:vm'
import typescript from 'typescript'

const require = createRequire(import.meta.url)
const source = readFileSync(
	new URL('../src/composables/useSession.ts', import.meta.url),
	'utf8',
)
const compiled = typescript.transpileModule(source, {
	compilerOptions: { module: typescript.ModuleKind.CommonJS },
}).outputText
const storageKey = 'central.console.activeTeam'

function startSession(
	pathname,
	storage,
	storageBlocked = false,
	{
		search = '',
		tabStorage = new Map(),
		extraTeams = [],
		teams,
		guest = false,
		request = async () => {},
	} = {},
) {
	const navigations = []
	const rosterReads = []
	const rosterParams = []
	const addresses = []
	const exports = {}
	const roster = teams ?? [
		{ name: 'team-a', label: 'Acme', status: 'Active' },
		{ name: 'team-b', label: 'Pied Piper', status: 'Active' },
		...extraTeams,
	]
	const localStorage = {
		getItem: (key) => storage.get(key) ?? null,
		setItem(key, value) {
			if (storageBlocked) throw new Error('Storage blocked')
			storage.set(key, value)
		},
		removeItem: (key) => storage.delete(key),
	}
	const dependencies = {
		vue: require('vue'),
		'@/api/methods': {
			API: {
				myTeams: 'my_teams',
				impersonateTeamOwner: 'impersonate_team_owner',
			},
			method: (value) => value,
			methodV1: (value) => value,
		},
		'@/composables/useAuth': {
			useAuth: () => ({ isGuest: { value: guest } }),
		},
		'frappe-ui': {
			frappeRequest: request,
			useCall(options) {
				rosterParams.push(options.params())
				options.onSuccess(roster)
				return {
					data: roster,
					promise: Promise.resolve(),
					reload: async () => rosterReads.push('my_teams'),
				}
			},
		},
	}
	runInNewContext(compiled, {
		exports,
		require: (name) => dependencies[name],
		localStorage,
		sessionStorage: {
			getItem: (key) => tabStorage.get(key) ?? null,
			setItem: (key, value) => tabStorage.set(key, value),
			removeItem: (key) => tabStorage.delete(key),
		},
		URL,
		window: {
			location: {
				pathname,
				href: `https://cloud.example${pathname}${search}`,
				reload: () => navigations.push('reload'),
				replace: (path) => navigations.push(path),
				assign: (path) => navigations.push(path),
			},
			history: {
				state: null,
				replaceState: (_state, _title, url) => addresses.push(String(url)),
			},
		},
	})
	return {
		session: exports.useSession(),
		navigations,
		rosterReads,
		rosterParams,
		addresses,
	}
}

test('switching preserves a section and boots with the new team before reads start', () => {
	for (const path of [
		'/dashboard/llm',
		'/dashboard/billing/invoices',
		'/dashboard/team/members',
		'/dashboard/servers/snapshots',
	]) {
		const storage = new Map([[storageKey, 'team-a']])
		const { session, navigations } = startSession(path, storage)
		session.setActiveTeam('team-b')
		assert.deepEqual(navigations, ['reload'])
		assert.equal(storage.get(storageKey), 'team-b')
		// The departing document never pairs team B's identity with team A's data.
		assert.equal(session.activeTeam.value, 'team-a')
		const nextDocument = startSession(path, storage)
		assert.equal(nextDocument.session.activeTeam.value, 'team-b')
		assert.equal(nextDocument.session.activeTeamLabel.value, 'Pied Piper')
	}
})

test('resource pages return to their section when the selected team changes', () => {
	for (const [path, destination] of [
		['/dashboard/servers', '/dashboard/servers'],
		['/dashboard/servers/vm-a/access', '/dashboard/servers'],
		['/dashboard/servers/new', '/dashboard/servers'],
		['/dashboard/object-storage/bucket-a', '/dashboard/object-storage'],
		['/dashboard/mail/bom/domains/acme.example', '/dashboard/mail'],
	]) {
		const storage = new Map([[storageKey, 'team-a']])
		const { session, navigations } = startSession(path, storage)
		session.setActiveTeam('team-b')
		assert.deepEqual(navigations, [destination])
	}
})

test('a storage failure keeps the existing team and prevents navigation', () => {
	const storage = new Map([[storageKey, 'team-a']])
	const { session, navigations } = startSession('/dashboard/llm', storage, true)
	assert.throws(
		() => session.setActiveTeam('team-b'),
		/Could not save the selected team/,
	)
	assert.equal(session.activeTeam.value, 'team-a')
	assert.equal(storage.get(storageKey), 'team-a')
	assert.deepEqual(navigations, [])
})

test('a team the caller just created is selected without leaving the page', async () => {
	const storage = new Map()
	const { session, navigations, rosterReads } = startSession(
		'/dashboard/onboarding/site',
		storage,
	)

	await session.adoptNewTeam('team-b')

	assert.equal(session.activeTeam.value, 'team-b')
	assert.equal(storage.get(storageKey), 'team-b')
	assert.deepEqual(rosterReads, ['my_teams'])
	assert.deepEqual(navigations, [])
})

test('an operator opened from Desk sees the impersonated team for this tab only', () => {
	const storage = new Map([[storageKey, 'team-a']])
	const tabStorage = new Map()
	const { session, rosterParams, addresses } = startSession(
		'/dashboard/servers',
		storage,
		false,
		{
			search: '?view_as=team-c',
			tabStorage,
			extraTeams: [
				{
					name: 'team-c',
					label: 'Customer',
					status: 'Active',
					is_impersonated: true,
				},
			],
		},
	)

	assert.equal(rosterParams[0].view_as, 'team-c')
	assert.equal(session.activeTeam.value, 'team-c')
	assert.equal(session.impersonatedTeam.value?.label, 'Customer')
	// The address loses view_as, and the operator's own stored team stays as it was.
	assert.deepEqual(addresses, ['https://cloud.example/dashboard/servers'])
	assert.equal(storage.get(storageKey), 'team-a')
	assert.equal(tabStorage.get('central.console.viewAs'), 'team-c')
})

test('a support link opens a support session for a team that is not listed yet', async () => {
	for (const [search, isRefused, reason] of [
		['?view_as=team-c&ticket=84692', false, 'Investigating ticket 84692'],
		[
			'?view_as=team-c&ticket=84692%3Cb%3E',
			false,
			'Opened from a support link',
		],
		['?view_as=team-c', true, 'Opened from a support link'],
	]) {
		const requests = []
		const tabStorage = new Map()
		const { navigations } = startSession(
			'/dashboard/servers',
			new Map(),
			false,
			{
				search,
				tabStorage,
				request: async (options) => {
					requests.push(options)
					if (isRefused) throw new Error('Not permitted')
				},
			},
		)
		await new Promise(setImmediate)

		assert.equal(requests[0].url, 'impersonate_team_owner')
		assert.deepEqual(
			{ ...requests[0].params },
			{
				team: 'team-c',
				reason,
				notify_owner: 0,
			},
		)
		assert.deepEqual(navigations, ['reload'])
		assert.equal(
			tabStorage.get('central.console.viewAs'),
			isRefused ? undefined : 'team-c',
		)
		// Opening a server suggests the ticket again after the reload.
		assert.equal(
			tabStorage.get('central.console.supportReason'),
			reason.startsWith('Investigating') ? reason : undefined,
		)
	}

	// After the reload the address has no view_as, so a team still missing is dropped, not retried.
	const requests = []
	const tabStorage = new Map([['central.console.viewAs', 'team-c']])
	startSession('/dashboard/servers', new Map(), false, {
		tabStorage,
		request: async (options) => requests.push(options),
	})
	assert.deepEqual(requests, [])
	assert.equal(tabStorage.get('central.console.viewAs'), undefined)
})

test('switching to another team ends the impersonation', () => {
	const tabStorage = new Map([['central.console.viewAs', 'team-c']])
	const { session } = startSession('/dashboard/llm', new Map(), false, {
		tabStorage,
		extraTeams: [
			{
				name: 'team-c',
				label: 'Customer',
				status: 'Active',
				is_impersonated: true,
			},
		],
	})

	session.setActiveTeam('team-a')

	assert.equal(tabStorage.has('central.console.viewAs'), false)
})

test('a suspended team is listed but an active team is selected first', () => {
	const storage = new Map()
	const { session } = startSession('/dashboard/servers', storage, false, {
		teams: [
			{ name: 'team-a', label: 'Acme', status: 'Suspended' },
			{ name: 'team-b', label: 'Pied Piper', status: 'Active' },
		],
	})

	assert.equal(session.activeTeam.value, 'team-b')
	assert.equal(session.isActiveTeamSuspended.value, false)
	assert.equal(session.teams.value.length, 2)
})

test('an email link opens on its team and saves it when the user is a member', () => {
	const storage = new Map([[storageKey, 'team-a']])
	const { session, addresses } = startSession(
		'/dashboard/servers/vm-b',
		storage,
		false,
		{
			search: '?team=team-b',
		},
	)

	assert.equal(session.activeTeam.value, 'team-b')
	assert.equal(storage.get(storageKey), 'team-b')
	assert.deepEqual(addresses, ['https://cloud.example/dashboard/servers/vm-b'])
})

test('an email link to a team the user is not in keeps the stored team', () => {
	const storage = new Map([[storageKey, 'team-a']])
	const { session } = startSession('/dashboard/servers/vm-x', storage, false, {
		search: '?team=team-x',
	})

	assert.equal(session.activeTeam.value, 'team-a')
	assert.equal(storage.get(storageKey), 'team-a')
})

test('a guest keeps the email link team in the address for the sign-in redirect', () => {
	const { addresses } = startSession(
		'/dashboard/servers/vm-b',
		new Map(),
		false,
		{
			search: '?team=team-b',
			guest: true,
		},
	)

	assert.deepEqual(addresses, [])
})
