import { type Component, computed, defineAsyncComponent } from 'vue'
import { useAffiliate } from '@/composables/useAffiliate'
import { useCapabilities } from '@/composables/useCapabilities'
import { useIsMobile } from '@/composables/useIsMobile'
import { openSearch } from '@/composables/useSearch'
import { features } from '@/lib/features'
import { __ } from '@/lib/translate'

const NotificationsPanel = defineAsyncComponent(
	() => import('@/components/notifications/NotificationsPanel.vue'),
)

type SidebarItem = {
	label: string
	icon: string
	to?: string
	condition?: boolean
	class?: string
	onClick?: () => void
	component?: Component
	/** Display combo, e.g. `Mod+K`. */
	shortcut?: string
}

type SidebarSection = {
	label: string
	collapsible?: boolean
	items: SidebarItem[]
}

export const sidebarSections = computed<SidebarSection[]>(() => {
	const isMobile = useIsMobile()

	const {
		canViewServers,
		canViewBilling,
		canViewServices,
		canViewMail,
		isMember,
	} = useCapabilities()
	const { isJoined, isPausedByFrappe } = useAffiliate()

	return [
		{
			label: '',
			items: [
				{
					label: 'Search',
					icon: 'lucide-search',
					onClick: openSearch,
					condition: !isMobile.value,
					shortcut: 'Mod+K',
				},
				{
					label: 'Notifications',
					icon: 'lucide-bell',
					condition: isMember.value && !isMobile.value,
					component: NotificationsPanel,
				},
			],
		},

		{
			label: '',
			items: [
				{
					label: 'Servers',
					icon: 'lucide-server',
					to: '/servers',
					condition: canViewServers.value,
				},
				{
					label: 'Team',
					icon: 'lucide-users',
					to: '/team/members',
					condition: isMember.value,
				},
				{
					label: __('Affiliate'),
					icon: 'lucide-megaphone',
					to: '/affiliate',
					// A paused affiliate keeps its page, so it still sees its earlier numbers.
					condition:
						features.affiliates && (isJoined.value || isPausedByFrappe.value),
				},
			],
		},

		{
			label: 'Services',
			collapsible: true,
			items: [
				{
					label: 'Object Storage',
					icon: 'lucide-archive',
					to: '/object-storage',
					condition:
						features.addons && features.storage && canViewServices.value,
				},
				{
					label: 'LLM',
					icon: 'lucide-bot',
					to: '/llm',
					condition: features.addons && features.llm && canViewServices.value,
				},
				{
					label: __('Mail'),
					icon: 'lucide-mail',
					to: '/mail',
					condition: features.addons && features.mail && canViewMail.value,
				},
			],
		},

		{
			label: 'Billing',
			collapsible: true,
			items: [
				{
					label: 'Overview',
					icon: 'lucide-credit-card',
					to: '/billing',
					condition: canViewBilling.value,
				},
				{
					label: 'Subscriptions',
					icon: 'lucide-server',
					to: '/billing/subscriptions',
					condition: canViewBilling.value,
				},
				{
					label: 'Invoices',
					icon: 'lucide-receipt',
					to: '/billing/invoices',
					condition: canViewBilling.value,
				},
				{
					label: 'Payments',
					icon: 'lucide-wallet',
					to: '/billing/payments',
					condition: canViewBilling.value,
				},
			],
		},
	]
})
