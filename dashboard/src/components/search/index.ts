import { useColorScheme } from 'frappe-ui'
import { computed } from 'vue'
import { useRouter } from 'vue-router'
import { sidebarSections } from '@/components/navigation/list'
import { useAppMenu } from '@/composables/useAppMenu'
import { useCapabilities } from '@/composables/useCapabilities'
import { useInvoices } from '@/composables/useInvoices'
import { useServerMapData } from '@/composables/useServerMapData'
import { useServers } from '@/composables/useServers'
import { openSettings, useSettingsTabs } from '@/composables/useSettings'
import { useTeamMembers } from '@/composables/useTeamMembers'
import { openTeamSwitcher } from '@/composables/useTeamSwitcher'
import { getServerActions } from '@/lib/capabilities'
import { billingPeriod } from '@/lib/date'
import { money } from '@/lib/format'
import { invoiceToOpen } from '@/lib/invoiceToOpen'
import {
	getServerMenuGroups,
	type ServerMenuVerb,
	withSubmenuItems,
} from '@/lib/serverMenu'
import { __ } from '@/lib/translate'

export interface SearchItem {
	name: string
	description?: string
	icon: string
	route?: string
	onSelect?: () => void | Promise<void>
}

export type SearchGroups = Record<
	string,
	{ items: SearchItem[]; searchOnly?: boolean }
>

export function useSearchIndex() {
	const {
		canCreateServer,
		canViewServers,
		canViewBilling,
		canManageMembers,
		isMember,
		canPowerServer,
		canResizeServer,
		canSnapshotServer,
		canTerminateServer,
		canOpenConsole,
	} = useCapabilities()

	const router = useRouter()
	const { open: openServer, openBench, openConsole, openSite } = useServers()
	const { servers, sites } = useServerMapData()
	const { availableTabs } = useSettingsTabs()
	const { members } = useTeamMembers()
	const { invoices } = useInvoices()
	const { themeOptions } = useAppMenu()
	const { colorScheme, setColorScheme } = useColorScheme()

	return computed((): SearchGroups => {
		// Insertion order is the display order: verbs first, then destinations.
		const groups: SearchGroups = {}

		const actions: SearchItem[] = []

		// The owed invoice the billing alert opens too: overdue first, then the oldest issued one.
		const owingName = invoiceToOpen(invoices.value)
		const owing = invoices.value.find((inv) => inv.name === owingName)
		if (canViewBilling.value && owing) {
			actions.push({
				name: __('Invoice to pay'),
				description: `${billingPeriod(owing.period_start, owing.period_end)} · ${money(owing.expected_collection, owing.currency)}`,
				icon: 'lucide-receipt',
				route: `/billing/invoices?invoice=${owing.name}`,
			})
		}
		if (canCreateServer.value) {
			actions.push({
				name: 'New server',
				description: 'Provision a server',
				icon: 'lucide-plus',
				route: '/servers/new',
			})
		}
		if (canManageMembers.value) {
			actions.push({
				name: 'Invite team member',
				description: 'Send an invite',
				icon: 'lucide-user-plus',
				route: '/team/members',
			})
		}
		actions.push({
			name: 'Switch team',
			icon: 'lucide-repeat',
			onSelect: openTeamSwitcher,
		})

		if (actions.length) groups.Actions = { items: actions }

		const pages: SearchItem[] = sidebarSections.value
			.flatMap((section) => section.items)
			.filter((item) => item.condition !== false && item.to)
			.map((item) => ({
				name: item.label,
				route: item.to as string,
				icon: item.icon,
			}))

		if (pages.length) groups.Pages = { items: pages }

		groups.Settings = {
			items: availableTabs.value.map((tab) => ({
				name: tab.label,
				description: tab.description,
				icon: tab.icon,
				onSelect: () => openSettings(tab.value),
			})),
		}

		groups.Theme = {
			items: themeOptions.map((theme) => ({
				name: theme.label,
				description: colorScheme.value === theme.value ? 'Current' : undefined,
				icon: theme.icon,
				onSelect: () => setColorScheme(theme.value),
			})),
		}

		// Records, not menu entries: searchable, but they'd bury the verbs above
		// if the whole fleet/roster/ledger listed on every open.
		if (canViewServers.value && servers.value.length) {
			groups.Servers = {
				searchOnly: true,
				items: servers.value.map((server) => ({
					name: server.title || server.resource_id,
					description: server.region,
					icon: 'lucide-server',
					onSelect:
						canOpenConsole.value && !server.is_access_locked
							? () => openServer(server)
							: () => void router.push(`/servers/${server.resource_id}`),
				})),
			}
		}

		// Type a server's name to act on it. The menu applies the same status and
		// capability rules as the server's own Actions menu.
		const serverActions = servers.value.flatMap((server) => {
			const site = sites.value.find((row) => row.server === server.name)
			const allowed = getServerActions(server, {
				open: canOpenConsole.value,
				power: canPowerServer.value,
				resize: canResizeServer.value,
				snapshot: canSnapshotServer.value,
				terminate: canTerminateServer.value,
				console: canOpenConsole.value,
			})
			const run = (verb: ServerMenuVerb): void => {
				if (verb === 'ssh-console') void openConsole(server, 'ssh')
				else if (verb === 'tty-console') void openConsole(server, 'tty')
				else if (verb === 'pilot') void openBench(server)
				else if (verb === 'open')
					void (site ? openSite(site.name) : openBench(server))
				// The server page opens the dialog or confirmation for this action.
				else
					void router.push({
						path: `/servers/${server.resource_id}`,
						query: verb === 'overview' ? {} : { action: verb },
					})
			}
			const title = server.title || server.resource_id

			// Locked actions are disabled, and the filter below leaves disabled ones out.
			return getServerMenuGroups(server, allowed, run, { site: site?.name })
				.flat()
				.flatMap(withSubmenuItems)
				.filter((option) => !option.disabled)
				.map((option) => ({
					name: `${option.label} ${title}`,
					icon: String(option.icon),
					onSelect: option.onClick,
				}))
		})
		if (canViewServers.value && serverActions.length)
			groups['Server actions'] = { searchOnly: true, items: serverActions }

		if (isMember.value && members.value.length) {
			groups['Team members'] = {
				searchOnly: true,
				items: members.value.map((member) => ({
					name: member.full_name || member.email || member.user,
					description: member.email ?? member.user,
					icon: 'lucide-user',
					route: '/team/members',
				})),
			}
		}

		if (canViewBilling.value && invoices.value.length) {
			groups.Invoices = {
				searchOnly: true,
				items: invoices.value.map((invoice) => ({
					name: invoice.name,
					description: `${billingPeriod(invoice.period_start, invoice.period_end)} · ${money(invoice.total, invoice.currency)}`,
					icon: 'lucide-receipt',
					route: `/billing/invoices?invoice=${invoice.name}`,
				})),
			}
		}

		return groups
	})
}
