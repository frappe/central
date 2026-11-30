import { expect } from '@playwright/test'
import { test } from './fixtures'

const openPanel = async (page) => {
	await page.goto('/dashboard/servers')
	await page.getByRole('button', { name: 'Notifications' }).click()
}

test('Nothing to read yet', async ({ page, users }) => {
	await users.signIn()

	await openPanel(page)

	await expect(page.getByText('Nothing here yet')).toBeVisible()
})

test('A new member shows up as unread until it is read', async ({ page, users, teams }) => {
	const owner = await users.signIn()
	await teams.addMember({ owner })

	await openPanel(page)
	await page.getByRole('radio', { name: 'Unread' }).click()
	const joined = page.getByRole('button', { name: /joined/ })
	await expect(joined).toBeVisible()

	// The notification opens the members page and closes the panel.
	await joined.click()
	await expect(page).toHaveURL(/\/dashboard\/team\/members/)

	await page.getByRole('button', { name: 'Notifications' }).click()
	await page.getByRole('radio', { name: 'Unread' }).click()
	await expect(page.getByText("You're all caught up")).toBeVisible()
})

test('Mark all as read empties Unread', async ({ page, users, teams }) => {
	const owner = await users.signIn()
	await teams.addMember({ owner })

	await openPanel(page)
	await page.getByRole('button', { name: 'Mark all as read' }).click()
	await page.getByRole('radio', { name: 'Unread' }).click()

	await expect(page.getByText("You're all caught up")).toBeVisible()
})
