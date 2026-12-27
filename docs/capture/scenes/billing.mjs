const card = (title) => `section:has(> header h2:text-is("${title}"))`

async function scrollTo(page, selector) {
	await page.locator(selector).first().scrollIntoViewIfNeeded()
}

// The demo team pays, so it has no trial. These scenes add an ended CRM trial on the crm server.
async function answerWithEndedTrial(page, { servers }) {
	await page.route(
		(url) => url.pathname.endsWith('/method/central.billing.api.dashboard.get_billing_profile'),
		async (route) => {
			const body = await (await route.fetch()).json()
			const deletesOn = new Date(Date.now() + 5 * 86_400_000).toISOString().slice(0, 10)
			body.data.open_trial = { state: 'Ended', server: servers.crm, site: 'crm.bom.frappe.cloud', deletes_on: deletesOn, product: 'crm', product_title: 'CRM', plan: null }
			await route.fulfill({ json: body })
		},
	)
	await page.route(
		(url) => /central\.api\.sites\.(backup_trial_site|get_trial_site_backup)$/.test(url.pathname),
		(route) =>
			route.fulfill({
				json: {
					message: {
						failed: false,
						backup: {
							timestamp: '20261216_101500',
							created_at: new Date(Date.now() + 60_000).toISOString(),
							files: [
								{ file_id: 'database', kind: 'database', size_bytes: 48 * 1024 ** 2 },
								{ file_id: 'public', kind: 'public-file', size_bytes: 126 * 1024 ** 2 },
								{ file_id: 'private', kind: 'private-file', size_bytes: 38 * 1024 ** 2 },
								{ file_id: 'config', kind: 'site_config', size_bytes: null },
							],
						},
					},
				},
			}),
	)
	await page.reload({ waitUntil: 'networkidle' })
}

export default [
	{ name: 'billing/trial-ended', path: '/servers', setup: answerWithEndedTrial },
	{
		name: 'billing/trial-return',
		path: '/onboarding/site?product=crm',
		target: (page) => page.getByRole('heading', { name: 'Your CRM trial has ended' }).locator('..'),
		async setup(page, { servers }) {
			await page.route(
				(url) => url.pathname.endsWith('/method/central.api.sites.get_open_trial'),
				(route) =>
					route.fulfill({
						json: {
							message: {
								state: 'Ended',
								site: 'crm.bom.frappe.cloud',
								server: servers.crm,
								address: 'crm.bom.frappe.cloud',
								url: 'https://crm.bom.frappe.cloud',
								product: 'crm',
								product_title: 'CRM',
								product_logo: null,
								ends_on: new Date(Date.now() - 2 * 86_400_000).toISOString().slice(0, 10),
								deletes_on: new Date(Date.now() + 5 * 86_400_000).toISOString().slice(0, 10),
							},
						},
					}),
			)
			await page.reload({ waitUntil: 'networkidle' })
			await page.getByText('Your CRM trial has ended').waitFor()
		},
	},
	{
		name: 'billing/trial-download',
		path: '/servers',
		target: '[role=dialog]',
		async setup(page, data) {
			await answerWithEndedTrial(page, data)
			await page.getByRole('button', { name: 'Download my data' }).click()
			await page.getByRole('dialog').waitFor()
			await page.getByRole('button', { name: 'Take backup' }).click()
			await page.getByText('Your backup is ready').waitFor()
		},
	},
	{
		name: 'billing/summary',
		path: '/billing',
		target: String.raw`div.lg\:grid-cols-3:has(> .lg\:col-span-2)`,
	},
	{
		name: 'billing/spend',
		path: '/billing',
		target: card('Spend'),
		setup: (page) => scrollTo(page, card('Spend')),
	},
	{
		name: 'billing/limits',
		path: '/billing',
		target: 'section:has(h2:text-is("Limits"))',
		setup: (page) => scrollTo(page, 'section:has(h2:text-is("Limits"))'),
	},
	{
		name: 'billing/tiers',
		path: '/billing',
		async setup(page) {
			await page.getByRole('button', { name: 'Tiers', exact: true }).click()
			await page.getByRole('dialog').waitFor()
		},
	},
	{
		name: 'billing/payment-methods',
		path: '/billing/payments',
		target: card('Payment methods'),
		setup: (page) => scrollTo(page, card('Payment methods')),
	},
	{
		name: 'billing/add-method',
		path: '/billing/payments',
		target: '[role="dialog"]',
		async setup(page) {
			await scrollTo(page, card('Payment methods'))
			await page.getByRole('button', { name: /Add another card/ }).click()
			await page.getByRole('dialog').getByText('Card', { exact: true }).waitFor()
		},
	},
	{
		name: 'billing/topup',
		path: '/billing',
		target: '[role="dialog"]',
		async setup(page) {
			await page.getByRole('button', { name: 'Add credit' }).click()
			await page.getByRole('dialog').waitFor()
		},
	},
	{ name: 'billing/invoices', path: '/billing/invoices' },
	{
		name: 'billing/invoice',
		path: '/billing/invoices',
		async setup(page) {
			await page.getByText(/^INV-/).nth(1).click({ force: true })
			await page.getByRole('button', { name: 'Download PDF' }).waitFor()
		},
	},
]
