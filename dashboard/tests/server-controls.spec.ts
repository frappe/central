import { expect, type Page, test } from '@playwright/test'

const plan = (
	name: string,
	title: string,
	cpu: number,
	memory: number,
	disk: number,
	rate: number,
) => ({
	plan: name,
	title,
	sub_category: 'General',
	billing_cycle: 'Monthly',
	currency: 'INR',
	cluster: 'test-region',
	rate,
	includes: [
		{ resource_type: 'Compute', quantity: cpu, unit: 'vCPU' },
		{ resource_type: 'Memory', quantity: memory, unit: 'GB' },
		{ resource_type: 'Disk', quantity: disk, unit: 'GB' },
	],
})

async function openControls(
	page: Page,
	available = 10000,
	missingDiskRate = false,
	spendLimitEnforced = true,
	extra: {
		lockedPlans?: unknown[]
		capabilities?: string[]
		spendingLimit?: number
		currentSpend?: number
		config?: Record<string, unknown>
	} = {},
): Promise<void> {
	await page.route('**/api/v2/method/**', async (route) => {
		const method = new URL(route.request().url()).pathname.split('.').pop()
		let data: unknown = null
		if (method === 'my_teams')
			data = [{ name: 'test-team', label: 'Test team' }]
		if (method === 'my_capabilities') data = extra.capabilities ?? []
		if (method === 'get_composed_config')
			data = {
				resizable: true,
				subscription: 'test-sub',
				composed: false,
				plan: 'current',
				sub_category: 'General',
				vcpus: 0.5,
				memory_gb: 2,
				disk_gb: 25,
				...extra.config,
			}
		if (method === 'get_trust_tier') {
			if (!extra.capabilities?.includes('billing:view'))
				return route.fulfill({ status: 403, json: { errors: [] } })
			data = {
				team: 'test-team',
				currency: 'INR',
				current: { tier: 'Beginner', sequence: 0, max_spend: 5000 },
				spending_limit: extra.spendingLimit ?? 5000,
				progress: { paid_months: 3, cumulative_paid: 1500 },
				all_levels: [
					{ tier: 'Beginner', sequence: 0, max_spend: 5000 },
					{
						tier: 'Emerging',
						sequence: 1,
						max_spend: 25000,
						min_paid_invoices: 3,
						min_cumulative_paid: 5000,
					},
					{ tier: 'Intermediate', sequence: 2, max_spend: 60000 },
				],
			}
		}
		if (method === 'get_eligible_plans')
			data = {
				team: 'test-team',
				cluster: 'test-region',
				currency: 'INR',
				available,
				max_spend: 5000,
				current_spend: extra.currentSpend ?? 3000,
				locked_plans: extra.lockedPlans ?? [],
				spend_limit_enforced: spendLimitEnforced,
				plans: {
					General: [
						plan('small', 'Hobby', 0.125, 0.5, 10, 240),
						plan('current', 'Starter', 0.5, 2, 25, 950),
						plan('large', 'Standard', 1, 4, 50, 1900),
					],
				},
				rate_card: {
					Compute: { rate: 500, unit: 'vCPU' },
					Memory: { rate: 250, unit: 'GB' },
					...(!missingDiskRate ? { Disk: { rate: 10, unit: 'GB' } } : {}),
				},
				profiles: [
					{
						sub_category: 'General',
						ram_ratio: 4,
						vcpu_steps: [0.125, 0.25, 0.5, 1, 2],
						disk_steps: [10, 20, 40, 80],
						disk_min: 10,
						disk_max: 80,
					},
				],
			}
		if (method === 'resize_server') data = { queued: true, resized: true }
		if (method === 'update_server_firewall') data = { 'test-vm': null }
		if (method === 'list_firewall_rulesets') data = []
		await route.fulfill({ json: { data } })
	})
	await page.goto('/tests/server-controls.html')
}

async function openResize(page: Page): Promise<void> {
	await page.getByRole('button', { name: 'Resize server', exact: true }).click()
	await expect(
		page.getByRole('radio', { name: 'Keep current 25 GB disk size' }),
	).toBeVisible()
}

async function refuseResize(
	page: Page,
	type: string,
	message: string,
): Promise<void> {
	// The frappe v2 error body. frappe-ui reads the exception type from `type`.
	await page.route('**/central.api.servers.resize_server', (route) =>
		route.fulfill({
			status: 417,
			json: { errors: [{ type, message, title: 'Error', indicator: 'red' }] },
		}),
	)
}

async function removeSSH(page: Page): Promise<void> {
	await page
		.getByRole('button', { name: 'Remove SSH rule', exact: true })
		.click()
}

async function discardChanges(page: Page): Promise<void> {
	await page.getByRole('button', { name: 'Discard', exact: true }).click()
	await page
		.getByRole('button', { name: 'Discard changes', exact: true })
		.click()
}

test('retained storage has the same price on the card, summary and submitted target', async ({
	page,
}, testInfo) => {
	await openControls(page)
	await openResize(page)
	const small = page.getByRole('button', { name: /^Hobby/ })
	await expect(small).toContainText('0.125 vCPU · 512 MB RAM')
	await expect(small).toContainText('₹390')
	await expect(small).toContainText('25 GB disk')
	await small.click()
	await expect(page.getByText('After resizing')).toBeVisible()
	await expect(page.getByText('₹390/mo', { exact: true })).toBeVisible()
	await page.screenshot({ path: testInfo.outputPath('resize.png') })
	const request = page.waitForRequest('**/central.api.servers.resize_server')
	await page.getByRole('button', { name: 'Resize', exact: true }).click()
	expect((await request).postDataJSON()).toMatchObject({
		plan: 'small',
		disk_gigabytes: 25,
	})
})

test('switching to plan storage clears an incompatible selection', async ({
	page,
}) => {
	await openControls(page)
	await openResize(page)
	await page.getByRole('button', { name: /0.125 vCPU/ }).click()
	await page.getByRole('radio', { name: 'Increase storage' }).click()
	const small = page.getByRole('button', { name: /0.125 vCPU/ })
	await expect(small).toBeDisabled()
	await expect(small).toHaveAttribute('aria-pressed', 'false')
	await expect(
		page.getByRole('button', { name: 'Resize', exact: true }),
	).toBeDisabled()
})

test('custom disk cannot shrink and the designer submits the displayed disk', async ({
	page,
}) => {
	await openControls(page)
	await openResize(page)
	await page.getByRole('button', { name: /Custom/ }).click()
	await expect(
		page.getByText('No restart needed.', { exact: false }),
	).toBeVisible()
	await page.getByRole('radio', { name: 'Increase storage' }).click()
	const storage = page.getByRole('button', { name: '25 GB', exact: true })
	await storage.click()
	await expect(
		page.getByRole('menuitem', { name: '10 GB', exact: true }),
	).toHaveCount(0)
	await expect(
		page.getByRole('menuitem', { name: '20 GB', exact: true }),
	).toHaveCount(0)
	await page.getByRole('menuitem', { name: '40 GB', exact: true }).click()
	await expect(page.getByText('After resizing').locator('..')).toContainText(
		'40 GB',
	)
	const request = page.waitForRequest('**/central.api.servers.resize_server')
	await page.getByRole('button', { name: 'Resize', exact: true }).click()
	expect((await request).postDataJSON()).toMatchObject({
		disk_gigabytes: 40,
		includes: expect.arrayContaining([
			{ resource_type: 'Disk', quantity: 40, unit: 'GB' },
		]),
	})
})

test('a billing refusal stays in the resize dialog and opens Billing', async ({
	page,
}) => {
	const pageErrors: Error[] = []
	page.on('pageerror', (error) => pageErrors.push(error))
	await openControls(page)
	await refuseResize(page, 'BillingActionRequired', 'Your invoice is overdue.')
	await openResize(page)
	// The custom designer remounts after the submit, and the alert must survive it.
	await page.getByRole('button', { name: /Custom/ }).click()
	await page.getByRole('radio', { name: 'Increase storage' }).click()
	await page.getByRole('button', { name: '25 GB', exact: true }).click()
	await page.getByRole('menuitem', { name: '40 GB', exact: true }).click()
	await page.getByRole('button', { name: 'Resize', exact: true }).click()
	const reason = page.getByText('Your invoice is overdue.', { exact: true })
	await expect(reason).toBeVisible()
	await expect(page.getByText('After resizing').locator('..')).toContainText(
		'40 GB',
	)
	await page.getByRole('button', { name: /^Standard/ }).click()
	await expect(reason).toHaveCount(0)
	await page.getByRole('button', { name: 'Resize', exact: true }).click()
	await page.getByRole('button', { name: 'Open Billing', exact: true }).click()
	await expect(page.getByRole('dialog')).toHaveCount(0)
	await expect(page).toHaveURL(/\/billing$/)
	expect(pageErrors).toEqual([])
})

test('another refusal has no Billing link and clears when the dialog reopens', async ({
	page,
}) => {
	await openControls(page)
	await refuseResize(page, 'ResourceActionError', 'The server is busy.')
	await openResize(page)
	await page.getByRole('button', { name: /^Hobby/ }).click()
	await page.getByRole('button', { name: 'Resize', exact: true }).click()
	const reason = page.getByText('The server is busy.', { exact: true })
	await expect(reason).toBeVisible()
	await expect(
		page.getByRole('button', { name: 'Open Billing', exact: true }),
	).toHaveCount(0)
	await page.keyboard.press('Escape')
	await openResize(page)
	await expect(reason).toHaveCount(0)
})

test('a failed rename clears when the dialog reopens or the name changes', async ({
	page,
}) => {
	await openControls(page)
	const refusal = {
		status: 417,
		json: {
			errors: [
				{
					type: 'ValidationError',
					message: 'The name is taken.',
					title: 'Error',
					indicator: 'red',
				},
			],
		},
	}
	await page.route('**/central.api.servers.rename_server', (route) =>
		route.fulfill(refusal),
	)
	const rename = async (): Promise<void> => {
		await page.getByRole('textbox').fill('New name')
		await page.getByRole('button', { name: 'Save', exact: true }).click()
	}
	const reason = page.getByText('The name is taken.', { exact: true })
	await page.getByRole('button', { name: 'Rename server', exact: true }).click()
	await rename()
	await expect(reason).toBeVisible()
	await page.keyboard.press('Escape')
	await page.getByRole('button', { name: 'Rename server', exact: true }).click()
	await expect(page.getByRole('textbox')).toHaveValue('Test server')
	await expect(reason).toHaveCount(0)
	await rename()
	await expect(reason).toBeVisible()
	await page.getByRole('textbox').fill('Another name')
	await expect(reason).toHaveCount(0)

	// A refusal of a save that started before an edit is about the old name, so it is dropped.
	let release = (): void => {}
	const held = new Promise<void>((resolve) => {
		release = resolve
	})
	await page.unroute('**/central.api.servers.rename_server')
	await page.route('**/central.api.servers.rename_server', async (route) => {
		await held
		await route.fulfill(refusal)
	})
	const save = page.getByRole('button', { name: 'Save', exact: true })
	await save.click()
	await page.getByRole('textbox').fill('Third name')
	const replied = page.waitForResponse('**/central.api.servers.rename_server')
	release()
	await replied
	await expect(save).toBeEnabled()
	await expect(reason).toHaveCount(0)
})

test('a backup reply that arrives after the dialog closes is dropped', async ({
	page,
}) => {
	await openControls(page)
	let reply = (): void => {}
	const replied = new Promise<void>((resolve) => {
		reply = resolve
	})
	await page.route(
		'**/api/method/central.api.sites.backup_trial_site',
		async (route) => {
			await replied
			await route.fulfill({
				status: 417,
				json: { exc_type: 'ValidationError', exception: 'The server is busy.' },
			})
		},
	)
	const openBackup = () =>
		page.getByRole('button', { name: 'Back up trial', exact: true }).click()
	await openBackup()
	const request = page.waitForRequest('**/central.api.sites.backup_trial_site')
	await page.getByRole('button', { name: 'Take backup', exact: true }).click()
	await request
	await page.keyboard.press('Escape')
	await openBackup()
	const response = page.waitForResponse(
		'**/central.api.sites.backup_trial_site',
	)
	reply()
	await (await response).finished()
	// Let the rejected request reach the composable and the dialog render.
	await page.evaluate(
		() =>
			new Promise((resolve) =>
				requestAnimationFrame(() => setTimeout(resolve, 100)),
			),
	)
	await expect(page.getByText("Couldn't take the backup")).toHaveCount(0)
	await expect(
		page.getByRole('button', { name: 'Take backup', exact: true }),
	).toBeVisible()
})

test('a usage alert refusal clears when the customer edits a value', async ({
	page,
}) => {
	await page.route(
		'**/api/method/central.api.servers.get_usage_alert_limits**',
		(route) =>
			route.fulfill({
				json: {
					message: {
						cpu_usage_limit: 80,
						memory_usage_limit: 80,
						disk_space_limit: 80,
					},
				},
			}),
	)
	await page.route(
		'**/api/method/central.api.servers.set_usage_alert_limits',
		(route) =>
			route.fulfill({
				status: 417,
				json: {
					exc_type: 'ValidationError',
					_error_message: 'Alerts are paused.',
				},
			}),
	)
	await openControls(page)
	await page.goto('/tests/server-controls.html?usageAlerts')
	await page.getByRole('button', { name: 'Edit', exact: true }).click()
	const dialog = page.getByRole('dialog')
	await dialog.getByLabel('CPU').fill('70')
	await dialog.getByRole('button', { name: 'Save', exact: true }).click()
	const reason = dialog.getByText('Alerts are paused.')
	await expect(reason).toBeVisible()
	// The page owns the save error, so only the dialog's edit event clears it.
	await dialog.getByLabel('CPU').fill('60')
	await expect(reason).toHaveCount(0)
})

test('retained storage cannot bypass the spending limit or a missing rate', async ({
	page,
}) => {
	await openControls(page, 300)
	await openResize(page)
	await expect(page.getByRole('button', { name: /0.125 vCPU/ })).toBeDisabled()
	await page.unrouteAll()
	await openControls(page, 10000, true)
	await openResize(page)
	await expect(page.getByRole('button', { name: /0.125 vCPU/ })).toContainText(
		'Price unavailable',
	)
	await expect(page.getByRole('button', { name: /0.125 vCPU/ })).toBeDisabled()
})

test('removal hides the rule until Undo, Mod+Z or Discard, and a refresh keeps the draft', async ({
	page,
}, testInfo) => {
	await openControls(page)
	const sshRule = page.getByRole('button', { name: 'Remove SSH rule' })
	await removeSSH(page)
	await expect(sshRule).toHaveCount(0)
	await expect(page.getByText('1 unsaved change')).toBeVisible()
	await page.screenshot({ path: testInfo.outputPath('firewall-removal.png') })
	await page.getByRole('button', { name: 'Refresh observed rules' }).click()
	await expect(sshRule).toHaveCount(0)
	await page.getByRole('button', { name: 'Undo', exact: true }).click()
	await expect(sshRule).toBeVisible()
	await expect(
		page.getByRole('button', { name: 'Apply changes', exact: true }),
	).toBeDisabled()
	await removeSSH(page)
	await page.keyboard.press('ControlOrMeta+z')
	await expect(sshRule).toBeVisible()
	await removeSSH(page)
	await discardChanges(page)
	await expect(sshRule).toBeVisible()
})

test('Mod+Z leaves text undo to the field being typed in', async ({ page }) => {
	await openControls(page)
	await page.goto('/tests/server-controls.html?specificFirewall=1')
	const httpsRule = page.getByRole('button', { name: 'Remove HTTPS rule' })
	await httpsRule.click()
	const address = page.getByRole('combobox', {
		name: 'Allowed from, rule 1',
		exact: true,
	})
	await address.fill('203.0.113.9')
	await address.press('ControlOrMeta+z')
	await expect(httpsRule).toHaveCount(0)
})

test('removal reaches the API only after review and Apply', async ({
	page,
}) => {
	await openControls(page)
	await removeSSH(page)
	await page.getByRole('button', { name: 'Apply changes', exact: true }).click()
	await expect(
		page.getByText('No rule allows SSH', { exact: false }),
	).toBeVisible()
	const request = page.waitForRequest(
		'**/central.api.servers.update_server_firewall',
	)
	await page
		.getByRole('button', { name: 'Apply changes', exact: true })
		.last()
		.click()
	const payload = (await request).postDataJSON()
	expect(
		payload.firewall.inbound.map((rule: { ports: string }) => rule.ports),
	).toEqual(['443'])
})

test('resize controls fit a narrow screen', async ({ page }, testInfo) => {
	await page.setViewportSize({ width: 390, height: 844 })
	await openControls(page)
	await openResize(page)
	await expect(
		page.getByRole('radio', { name: 'Keep current 25 GB disk size' }),
	).toBeVisible()
	await page.getByRole('button', { name: /0.125 vCPU/ }).click()
	await page
		.getByRole('button', { name: 'Resize', exact: true })
		.scrollIntoViewIfNeeded()
	await expect(
		page.getByRole('button', { name: 'Resize', exact: true }),
	).toBeInViewport()
	expect(
		await page.evaluate(
			() => document.documentElement.scrollWidth <= window.innerWidth,
		),
	).toBe(true)
	await page.screenshot({ path: testInfo.outputPath('resize-mobile.png') })
})

test('specific addresses replace unrestricted access and invalid ranges stay in the row', async ({
	page,
}, testInfo) => {
	await openControls(page)
	// Rule 1 and rule 2 both allow anyone, so the second match is the chip of rule 2.
	for (const name of ['Remove Any IPv4', 'Remove Any IPv6'])
		await page.getByRole('button', { name, exact: true }).nth(1).click()
	const input = page.getByRole('combobox', {
		name: 'Allowed from, rule 2',
		exact: true,
	})
	await input.fill('999.1.1.1')
	await input.press('Enter')
	await expect(page.getByText('Enter a valid IPv4 address.')).toBeVisible()
	await input.fill('203.0.113.7')
	await input.press('Enter')
	await expect(
		page.getByRole('button', { name: 'Remove 203.0.113.7/32', exact: true }),
	).toBeVisible()
	await page.screenshot({ path: testInfo.outputPath('firewall-addresses.png') })
	const request = page.waitForRequest(
		'**/central.api.servers.update_server_firewall',
	)
	await page.getByRole('button', { name: 'Apply changes', exact: true }).click()
	expect(
		(await request)
			.postDataJSON()
			.firewall.inbound.find((rule: { ports: string }) => rule.ports === '443')
			.cidrs,
	).toEqual(['203.0.113.7/32'])
})

test('address validation accepts IPv4 and IPv6 and rejects malformed or non-network ranges', async ({
	page,
}) => {
	await openControls(page)
	const errors = await page.evaluate(async () => {
		const modulePath = '/src/lib/firewall.ts'
		const { getCidrError } = await import(modulePath)
		return [
			'203.0.113.7',
			'203.0.113.0/24',
			'2001:db8::1',
			'2001:db8::/64',
			'999.1.1.1',
			'203.0.113.7/24',
			'2001:db8::1/64',
			'2001:db8::/129',
			'hello',
		].map((value) => !!getCidrError(value))
	})
	expect(errors).toEqual([
		false,
		false,
		false,
		false,
		true,
		true,
		true,
		true,
		true,
	])
})

test('a rule is covered only by a rule that allows everything it allows', async ({
	page,
}) => {
	await openControls(page)
	const covered = await page.evaluate(async () => {
		const modulePath = '/src/lib/firewall.ts'
		const { isCoveredBy } = await import(modulePath)
		const anyone = ['0.0.0.0/0', '::/0']
		const office = { protocol: 'tcp', ports: '22', cidrs: ['198.51.100.0/24'] }
		return [
			{ protocol: 'tcp', ports: '22', cidrs: anyone },
			{ protocol: 'tcp', ports: '20-25', cidrs: ['198.51.0.0/16'] },
			{ protocol: 'any', ports: '', cidrs: ['0.0.0.0/0'] },
			office,
			{ protocol: 'tcp', ports: '443', cidrs: anyone },
			{ protocol: 'udp', ports: '22', cidrs: anyone },
			{ protocol: 'tcp', ports: '22', cidrs: ['198.51.100.0/25'] },
			{ protocol: 'tcp', ports: '22', cidrs: ['::/0'] },
		].map((wider) => isCoveredBy(office, wider))
	})
	expect(covered).toEqual([true, true, true, false, false, false, false, false])
})

test('trial resizing preserves the catalog spending exemption', async ({
	page,
}) => {
	await openControls(page, 0, false, false)
	await openResize(page)
	const small = page.getByRole('button', { name: /0.125 vCPU/ })
	await expect(small).toBeEnabled()
	await small.click()
	await expect(
		page.getByRole('button', { name: 'Resize', exact: true }),
	).toBeEnabled()
})

test('enabling an empty firewall applies the complete web defaults together', async ({
	page,
}) => {
	await openControls(page)
	await page.goto('/tests/server-controls.html?emptyFirewall=1')
	await expect(
		page.getByRole('button', { name: 'Add incoming rule', exact: true }),
	).toHaveCount(0)
	const request = page.waitForRequest(
		'**/central.api.servers.update_server_firewall',
	)
	await page.getByRole('switch', { name: 'Firewall', exact: true }).click()
	const { firewall } = (await request).postDataJSON()
	expect(firewall).toEqual({
		enabled: true,
		inbound: [
			{ protocol: 'any', ports: '', cidrs: ['fdaa::/16'] },
			{ protocol: 'icmp', ports: '', cidrs: ['0.0.0.0/0', '::/0'] },
			...['22', '80', '443'].map((ports) => ({
				protocol: 'tcp',
				ports,
				cidrs: ['0.0.0.0/0', '::/0'],
			})),
		],
		outbound: [{ protocol: 'any', ports: '', cidrs: ['0.0.0.0/0', '::/0'] }],
	})
})

test('new rules show guidance without an empty error or empty address picker', async ({
	page,
}) => {
	await openControls(page)
	await page
		.getByRole('button', { name: 'Add incoming rule', exact: true })
		.click()
	await page
		.getByRole('combobox', { name: 'Service, rule 3', exact: true })
		.click()
	await page.getByRole('option', { name: 'Custom TCP', exact: true }).click()
	await expect(
		page.getByRole('combobox', {
			name: 'Allowed from, rule 3',
			exact: true,
		}),
	).toBeVisible()
	await expect(page.getByRole('alert')).toHaveCount(0)
	await expect(
		page.getByText('Use a port from 1 to 65535, or a range such as 8000-8100.'),
	).toHaveCount(0)
	await expect(
		page.getByRole('button', { name: 'Apply changes', exact: true }),
	).toBeDisabled()
})

test('an address typed before clicking away is kept through a background observation', async ({
	page,
}) => {
	await openControls(page)
	await page.goto('/tests/server-controls.html?specificFirewall=1')
	await page
		.getByRole('combobox', { name: 'Allowed from, rule 1', exact: true })
		.fill('203.0.113.8')
	await page
		.getByRole('button', { name: 'Refresh observed rules', exact: true })
		.click()
	await expect(
		page.getByRole('button', { name: 'Remove 203.0.113.8/32', exact: true }),
	).toBeVisible()
})

test('resize option failure shows a retry and cannot submit', async ({
	page,
}) => {
	await openControls(page)
	await page.route(
		'**/central.billing.api.dashboard.catalog.get_composed_config**',
		(route) =>
			route.fulfill({
				status: 500,
				json: { errors: [{ message: 'Resize options unavailable' }] },
			}),
	)
	await page.getByRole('button', { name: 'Resize server', exact: true }).click()
	await expect(
		page.getByText("Couldn't load resize options", { exact: true }),
	).toBeVisible()
	await expect(
		page.getByRole('button', { name: 'Retry', exact: true }),
	).toBeVisible()
	await expect(
		page.getByRole('button', { name: 'Resize', exact: true }),
	).toHaveCount(0)
	await page.unroute(
		'**/central.billing.api.dashboard.catalog.get_composed_config**',
	)
	await page.getByRole('button', { name: 'Retry', exact: true }).click()
	await expect(
		page.getByRole('button', { name: 'Resize', exact: true }),
	).toBeVisible()
	await expect(
		page.getByText("Couldn't load resize options", { exact: true }),
	).toHaveCount(0)
})

test('changed observations block an older draft until reset', async ({
	page,
}) => {
	await openControls(page)
	await page
		.getByRole('button', { name: 'Remove HTTPS rule', exact: true })
		.click()
	await page
		.getByRole('button', { name: 'Remove observed SSH', exact: true })
		.click()
	await expect(
		page.getByText(/The saved firewall rules changed while you were editing/),
	).toBeVisible()
	await expect(
		page.getByRole('button', { name: 'Apply changes', exact: true }),
	).toBeDisabled()
	await discardChanges(page)
	await expect(
		page.getByRole('button', { name: 'Remove SSH rule', exact: true }),
	).toHaveCount(0)
	await expect(
		page.getByRole('button', { name: 'Remove HTTPS rule', exact: true }),
	).toBeVisible()
})

test('empty saved TCP ports do not block unrelated edits', async ({ page }) => {
	await openControls(page)
	await page.goto('/tests/server-controls.html?allTcpPorts=1')
	await page
		.getByRole('button', { name: 'Remove HTTPS rule', exact: true })
		.click()
	await expect(
		page.getByRole('button', { name: 'Apply changes', exact: true }),
	).toBeEnabled()
})

test('custom ports stay editable through preset port prefixes', async ({
	page,
}) => {
	await openControls(page)
	await page
		.getByRole('combobox', { name: 'Service, rule 1', exact: true })
		.first()
		.click()
	await page.getByRole('option', { name: 'Custom TCP', exact: true }).click()
	const port = page
		.getByRole('textbox', { name: 'Port, rule 1', exact: true })
		.first()
	await port.pressSequentially('2200-2205')
	await expect(port).toBeEnabled()
	await expect(port).toHaveValue('2200-2205')
	await expect(
		page
			.getByRole('combobox', { name: 'Service, rule 1', exact: true })
			.first(),
	).toHaveValue('Custom TCP')
})

test('changed observations also block an open Apply confirmation', async ({
	page,
}) => {
	await openControls(page)
	await removeSSH(page)
	await page.getByRole('button', { name: 'Apply changes', exact: true }).click()
	await page
		.getByRole('button', {
			name: 'Remove observed SSH',
			exact: true,
			includeHidden: true,
		})
		.dispatchEvent('click')
	const writes: string[] = []
	page.on('request', (request) => {
		if (request.url().includes('update_server_firewall'))
			writes.push(request.url())
	})
	await page
		.getByRole('dialog')
		.getByRole('button', { name: 'Apply changes', exact: true })
		.click()
	await expect(
		page
			.getByRole('dialog')
			.getByText(/The saved firewall rules changed while you were editing/),
	).toBeVisible()
	expect(writes).toEqual([])
})

test('plan labels show custom sizes and retain named plans and prices', async ({
	page,
}) => {
	await openControls(page)
	const labels = await page.evaluate(async () => {
		const modulePath = '/src/lib/planLabel.ts'
		const { formatPlanLabel } = await import(modulePath)
		return [
			formatPlanLabel({
				vcpus: 2,
				memoryMegabytes: 4096,
				rate: 950,
				currency: 'INR',
			}),
			formatPlanLabel({ vcpus: 0.5, memoryMegabytes: 512 }),
			formatPlanLabel({
				title: 'Starter · 2 vCPU',
				rate: 120,
				currency: 'USD',
				billingCycle: 'Annual',
			}),
			formatPlanLabel({}),
		]
	})
	expect(labels).toEqual([
		'2 vCPU × 4 GB RAM · ₹950/mo',
		'0.5 vCPU × 512 MB RAM',
		'Starter · $120/yr',
		'Custom configuration',
	])
})

const lockedPlans = [
	plan('roomy', 'Growth', 2, 8, 100, 4000),
	plan('big', 'Pro', 4, 16, 200, 20000),
	plan('huge', 'Elite', 16, 64, 800, 80000),
]
const card = (page: Page, name: string) =>
	page.getByRole('button', { name: new RegExp(`^${name}`) })
const locked = (page: Page, name: string, reason: string) =>
	page
		.getByRole('group', { name: new RegExp(`^${name}\\. ${reason}\\.`) })
		.getByRole('button')

test('locked plans stay in the plan list, disabled, with one way to raise the limit', async ({
	page,
}) => {
	await openControls(page, 2000, false, true, {
		lockedPlans,
		capabilities: ['server:resize', 'billing:view'],
	})
	await openResize(page)

	await expect(page.getByRole('button', { name: /\/mo/ })).toHaveText([
		/^Hobby/,
		/^Starter/,
		/^Standard/,
		/^Growth/,
		/^Pro/,
		/^Elite/,
	])
	await expect(locked(page, 'Growth', 'Remove a server to fit')).toBeDisabled()
	await expect(locked(page, 'Pro', 'Needs Emerging tier')).toBeDisabled()
	await expect(locked(page, 'Elite', 'Over your spending limit')).toBeDisabled()
	await expect(card(page, 'Standard')).toBeEnabled()
	await expect(page.getByText('Raise your limit to ₹25,000/mo')).toBeVisible()
	await expect(
		page.getByText('Emerging tier · ₹1,500 of ₹5,000 paid'),
	).toBeVisible()
	await expect(page.getByRole('button', { name: 'See tiers' })).toHaveCount(1)
	await page.getByRole('button', { name: 'See tiers' }).click()
	const tiers = page.getByRole('dialog', { name: 'Limit tiers' })
	await expect(tiers).toBeVisible()
	await page.keyboard.press('Escape')
	await expect(tiers).toHaveCount(0)
	await expect(
		page.getByRole('dialog', { name: 'Resize server' }),
	).toBeVisible()
})

test('a kept disk raises the price and the tier a plan needs', async ({
	page,
}) => {
	// Pro is 20000 + 300 GB extra at 10 each.
	await openControls(page, 2000, false, true, {
		lockedPlans,
		capabilities: ['billing:view'],
		config: { disk_gb: 500 },
	})
	await page.getByRole('button', { name: 'Resize server', exact: true }).click()
	await expect(locked(page, 'Pro', 'Needs Intermediate tier')).toHaveText(
		/₹23,000/,
	)
	for (const name of ['Hobby', 'Standard', 'Growth'])
		await expect(locked(page, name, 'Needs Emerging tier')).toBeDisabled()

	await page.getByRole('radio', { name: 'Increase storage' }).click()
	for (const name of ['Growth', 'Pro'])
		await expect(card(page, name)).toHaveText(/Needs at least 500 GB storage/)
	await expect(locked(page, 'Elite', 'Over your spending limit')).toBeDisabled()
})

test('the running plan carries no lock reason when it is over the limit', async ({
	page,
}) => {
	await openControls(page, 0, false, true, {
		lockedPlans,
		config: { plan: 'roomy', disk_gb: 100 },
	})
	await page.getByRole('button', { name: 'Resize server', exact: true }).click()
	await expect(card(page, 'Growth')).toContainText('Current')
	await expect(page.getByText("Can't use this size")).toHaveCount(0)
	await expect(page.getByRole('group', { name: /^Growth/ })).toHaveCount(0)
	await expect(card(page, 'Growth')).toBeDisabled()
	await expect(card(page, 'Growth')).toHaveCount(1)
	await expect(
		page.getByRole('button', { name: 'Resize', exact: true }),
	).toBeDisabled()
})

test('a member without billing access and a manual limit are sent to support', async ({
	page,
}) => {
	await openControls(page, 2000, false, true, {
		lockedPlans,
		capabilities: ['server:resize'],
	})
	await openResize(page)
	await expect(page.getByRole('button', { name: 'See tiers' })).toHaveCount(0)
	await page
		.getByRole('group', { name: /^Pro\. Over your spending limit/ })
		.hover()
	await expect(page.getByText('Contact support')).toBeVisible()

	await page.unrouteAll()
	await openControls(page, 2000, false, true, {
		lockedPlans,
		capabilities: ['server:resize', 'billing:view'],
		spendingLimit: 4000,
	})
	await openResize(page)
	await expect(page.getByRole('button', { name: 'See tiers' })).toHaveCount(0)
	await page
		.getByRole('group', { name: /^Pro\. Over your spending limit/ })
		.hover()
	await expect(page.getByText('Contact support')).toBeVisible()
})

test('no higher tier is offered when removing a server is enough', async ({
	page,
}) => {
	await openControls(page, 2000, false, true, {
		lockedPlans: lockedPlans.slice(0, 1),
		capabilities: ['billing:view'],
	})
	await openResize(page)
	await expect(locked(page, 'Growth', 'Remove a server to fit')).toBeDisabled()
	await expect(page.getByText(/Raise your limit/)).toHaveCount(0)
})

test('a custom size says what the next step needs when the limit stops it', async ({
	page,
}) => {
	await openControls(page, 1000)
	await openResize(page)
	await page.getByRole('button', { name: /Custom/ }).click()
	await expect(page.getByText('1 vCPU · Remove a server to fit')).toBeVisible()
	await expect(page.getByText(/^40 GB/)).toHaveCount(0)

	await page.getByRole('radio', { name: 'Increase storage' }).click()
	await expect(page.getByText('40 GB · Remove a server to fit')).toBeVisible()
	await expect(
		page.getByRole('button', { name: 'More storage' }),
	).toBeDisabled()

	await page.unrouteAll()
	await openControls(page, 500, false, true, {
		currentSpend: 0,
	})
	await openResize(page)
	await page.getByRole('button', { name: /Custom/ }).click()
	await expect(page.getByText(/This size · /)).toBeVisible()
})

test('a locked plan says on hover what it needs', async ({ page }) => {
	await openControls(page, 2000, false, true, {
		lockedPlans,
		capabilities: ['server:resize', 'billing:view'],
	})
	await openResize(page)
	const group = (name: string) =>
		page.getByRole('group', { name: new RegExp(`^${name}`) })
	const hint = page.locator('[data-slot="content"]', {
		hasText: 'tier raises your limit',
	})

	await group('Pro').hover()
	await expect(hint).toContainText('from ₹5,000 to ₹25,000/mo')
	await expect(hint.getByRole('listitem')).toHaveText([
		/3 paid months\s*Done/,
		/₹5,000 paid\s*₹1,500 so far/,
	])
	await expect(
		hint.getByRole('link', { name: 'How tiers work' }),
	).toHaveAttribute('href', /billing\/limits#move-to-a-higher-tier$/)

	await group('Growth').focus()
	await expect(page.getByText('but only ₹2,000 is free')).toBeVisible()
	await group('Elite').hover()
	await expect(
		page.getByText('costs more than your ₹5,000/mo limit'),
	).toBeVisible()
})

test.describe('on a touch screen', () => {
	test.use({ hasTouch: true })

	test('a tap on a locked plan says what it needs', async ({ page }) => {
		await openControls(page, 2000, false, true, {
			lockedPlans,
			capabilities: ['billing:view'],
		})
		await openResize(page)
		await page.getByRole('group', { name: /^Pro/ }).tap()
		await expect(
			page.getByText('Emerging tier raises your limit'),
		).toBeVisible()
	})
})
