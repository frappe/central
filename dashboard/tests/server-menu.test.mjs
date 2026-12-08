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

const supportContexts = []
const menu = load('../src/lib/serverMenu.ts', {
	'@/composables/useSupport': {
		useSupport: () => ({
			getContactSupportOption: (context) => {
				supportContexts.push(context)
				return { label: 'Contact support' }
			},
		}),
	},
	'@/lib/capabilities': { ACCESS_LOCKED_REASON: 'Not in the free trial.' },
	'@/lib/clipboard': { copyToClipboard: async () => true },
	'@/lib/feedback': { reportError: () => {}, successToast: () => {} },
	'@/lib/status': load('../src/lib/status.ts'),
})

const allowed = {
	open: false,
	power: false,
	resize: false,
	snapshot: false,
	terminate: false,
	console: true,
}

function getConsoleRow(status) {
	const verbs = []
	const server = { resource_id: 'vm-1', status, pending_action: null }
	const row = menu
		.getServerMenuGroups(server, allowed, (verb) => verbs.push(verb), {
			isOnServerPage: true,
		})
		.flat()
		.find((option) => option.label === 'Web console')
	return { row, verbs }
}

test('web console offers SSH and TTY in a submenu', () => {
	const { row, verbs } = getConsoleRow('Running')

	assert.equal(row.disabled, false)
	assert.deepEqual(
		[...row.submenu].map((item) => item.label),
		['SSH session', 'Serial console (TTY)'],
	)

	for (const item of row.submenu) item.onClick()
	assert.deepEqual(verbs, ['ssh-console', 'tty-console'])
})

test('a flat list names each console mode and keeps the parent disabled state', () => {
	const { row } = getConsoleRow('Stopped')
	const items = menu.withSubmenuItems(row)

	assert.deepEqual(
		[...items].map((item) => [item.label, item.disabled]),
		[
			['Web console: SSH session', true],
			['Web console: Serial console (TTY)', true],
		],
	)
})

test('Contact support sits beside Copy server ID and names the server and its site', () => {
	supportContexts.length = 0
	const server = { resource_id: 'vm-1', title: 'acme', status: 'Running' }

	const labels = menu
		.getServerMenuGroups(server, allowed, () => {}, { site: 'acme.test' })
		.at(-1)
		.map((option) => option.label)

	assert.deepEqual([...labels], ['Copy server ID', 'Contact support'])
	const [context] = supportContexts
	assert.equal(context.Server, undefined)
	assert.equal(context.Site, 'acme.test')
	assert.equal(context.server.resource_id, 'vm-1')
	assert.equal(context.server.title, 'acme')
})

test('a locked web console is one disabled row with the reason and no submenu', () => {
	const server = {
		resource_id: 'vm-1',
		status: 'Running',
		pending_action: null,
	}
	const locked = { ...allowed, isAccessLocked: true }

	const row = menu
		.getServerMenuGroups(server, locked, () => {}, { isOnServerPage: true })
		.flat()
		.find((option) => option.label === 'Web console')

	assert.equal(row.disabled, true)
	assert.equal('submenu' in row, false)
	assert.equal(row.description, 'Not in the free trial.')
})

test('the server page menu offers Visit site and Resize', () => {
	const server = {
		resource_id: 'vm-1',
		status: 'Running',
		pending_action: null,
		gateway_url: 'https://vm-1.example.test',
	}
	const labels = menu
		.getServerMenuGroups(
			server,
			{ ...allowed, open: true, resize: true },
			() => {},
			{ site: 'acme.example.test', isOnServerPage: true },
		)
		.flat()
		.map((option) => option.label)

	assert.ok(labels.includes('Visit site'))
	assert.ok(labels.includes('Open server'))
	assert.ok(labels.includes('Resize'))
	assert.equal(labels.includes('Overview'), false)
})

test('a sleeping server offers Wake, and a stopped one offers Start', () => {
	const powerLabels = (sleepState) =>
		menu
			.getServerMenuGroups(
				{
					resource_id: 'vm-1',
					status: 'Stopped',
					sleep_state: sleepState,
					pending_action: null,
				},
				{ ...allowed, power: true },
				() => {},
				{ isOnServerPage: true },
			)
			.flat()
			.map((option) => option.label)
			.filter((label) => label === 'Wake' || label === 'Start')

	assert.deepEqual([...powerLabels('Sleeping')], ['Wake'])
	assert.deepEqual([...powerLabels('')], ['Start'])
})

test('a sleeping server opens its bench and its site', () => {
	const disabledByLabel = (site) =>
		Object.fromEntries(
			menu
				.getServerMenuGroups(
					{
						resource_id: 'vm-1',
						status: 'Stopped',
						sleep_state: 'Sleeping',
						pending_action: null,
						gateway_url: 'https://vm-1.example.test',
					},
					{ ...allowed, open: true },
					() => {},
					{ site, isOnServerPage: true },
				)
				.flat()
				.map((option) => [option.label, option.disabled]),
		)

	assert.equal(disabledByLabel(undefined)['Open server'], false)
	assert.equal(disabledByLabel('acme.example.test')['Visit site'], false)
	assert.equal(disabledByLabel('acme.example.test')['Open server'], false)
})

test('a terminating server offers no open, power or terminate action', () => {
	const labels = menu
		.getServerMenuGroups(
			{
				resource_id: 'vm-1',
				status: 'Terminating',
				pending_action: null,
				gateway_url: 'https://vm-1.example.test',
			},
			{ ...allowed, open: true, power: true, terminate: true },
			() => {},
			{ isOnServerPage: false },
		)
		.flat()
		.map((option) => option.label)

	for (const label of ['Open server', 'Start', 'Stop', 'Terminate'])
		assert.equal(labels.includes(label), false, label)
})

test('a terminated server offers only its overview, its ID and support', () => {
	const { getServerActions } = load('../src/lib/capabilities.ts', {
		'@/lib/format': { capitalise: (text) => text },
	})
	const server = {
		resource_id: 'vm-1',
		status: 'Terminated',
		pending_action: null,
		gateway_url: 'https://vm-1.example.test',
		capabilities: [
			'server:console',
			'server:power',
			'server:network',
			'server:resize',
			'server:snapshot',
			'server:terminate',
		],
	}

	const labels = menu
		.getServerMenuGroups(server, getServerActions(server, allowed), () => {})
		.flat()
		.map((option) => option.label)

	assert.deepEqual(
		[...labels],
		['Overview', 'Copy server ID', 'Contact support'],
	)
})
