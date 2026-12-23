import { nextTick } from 'vue'
import {
	createRouter,
	createWebHistory,
	type RouteLocationNormalized,
} from 'vue-router'
import { useAuth } from '@/composables/useAuth'
import { useSession } from '@/composables/useSession'
import { fetchBillingSetup } from '@/data/billingSetup'
import { rememberFirstTouch } from '@/lib/attribution'
import {
	carriedQuery,
	productOnboarding,
	signInDestination,
} from '@/lib/authRedirect'
import { features } from '@/lib/features'
import {
	getSavedServerListQuery,
	hasServerListParameters,
	saveServerListQuery,
} from '@/lib/serverListFilters'
import { __ } from '@/lib/translate'

const routes = [
	{
		path: '/login',
		name: 'Login',
		component: () => import('@/pages/auth/LoginPage.vue'),
		meta: { public: true },
	},
	{
		path: '/signup',
		name: 'Signup',
		component: () => import('@/pages/auth/SignupPage.vue'),
		meta: { public: true },
	},
	{
		path: '/verify',
		name: 'VerifyEmail',
		component: () => import('@/pages/auth/VerifyEmailPage.vue'),
		meta: { public: true },
	},
	{
		// Emailed invitation link, open to guests and signed-in users.
		path: '/join/:token',
		name: 'JoinTeam',
		component: () => import('@/pages/team/JoinTeamPage.vue'),
		meta: { public: true, allowSignedIn: true },
	},
	{
		path: '/onboarding/site',
		name: 'OnboardingSite',
		component: () => import('@/pages/onboarding/SiteNamePage.vue'),
	},
	{
		// No name in the path: the site's address follows from a machine that does not
		// exist yet, so the wait asks about the team instead.
		path: '/onboarding/provisioning',
		name: 'OnboardingProvisioning',
		component: () => import('@/pages/onboarding/SiteReadyPage.vue'),
	},
	{
		// A closed trial's site and its emails send the team here, to upgrade or download.
		path: '/trial-ended',
		name: 'TrialEnded',
		component: () => import('@/pages/servers/TrialEndedPage.vue'),
	},
	{
		path: '/github/connect/:attempt?',
		name: 'ConnectGitHub',
		component: () => import('@/pages/github/ConnectGitHubPage.vue'),
	},
	// authenticated routes -> AppShell
	{
		path: '/',
		component: () => import('@/layouts/AppShell.vue'),
		children: [
			{ path: '', redirect: '/servers' },
			{
				path: 'home',
				name: 'Home',
				component: () => import('@/pages/home/HomePage.vue'),
				meta: { title: 'Home' },
			},
			{
				path: 'servers',
				name: 'Servers',
				component: () => import('@/pages/servers/ServersPage.vue'),
				meta: { title: 'Servers' },
				// A link's list params are saved, so a later plain /servers link gets them back.
				// Params in the URL win over saved ones.
				beforeEnter: (to: RouteLocationNormalized) => {
					const team = useSession().activeTeam.value
					if (hasServerListParameters(to.query))
						saveServerListQuery(team, to.query)
					if (Object.keys(to.query).length) return true
					const saved = getSavedServerListQuery(team)
					return saved ? { name: 'Servers', query: saved, hash: to.hash } : true
				},
			},
			// Team-wide snapshots, including those of terminated servers. Reached only
			// from the archive-team checks, which list the snapshots still billing.
			{
				path: 'servers/snapshots',
				name: 'Snapshots',
				component: () => import('@/pages/servers/SnapshotsPage.vue'),
				meta: { title: 'Team snapshots' },
			},
			{
				path: 'servers/new',
				name: 'NewServer',
				component: () => import('@/pages/servers/NewServerPage.vue'),
				meta: { title: 'New server' },
			},
			{
				path: 'servers/:id/:tab(networking|access|snapshots|settings|activity|backups)?',
				name: 'Server',
				component: () => import('@/pages/servers/ServerPage.vue'),
				meta: { title: 'Servers' },
			},
			{
				path: 'llm',
				name: 'LLM',
				component: () => import('@/pages/services/AIInference.vue'),
				meta: { title: 'LLM', feature: ['addons', 'llm'] },
			},
			{
				path: 'object-storage',
				name: 'ObjectStorage',
				component: () => import('@/pages/addons/ObjectStorage.vue'),
				meta: { title: 'Object Storage', feature: ['addons', 'storage'] },
			},
			{
				path: 'object-storage/:name',
				name: 'Bucket',
				component: () => import('@/pages/addons/BucketPage.vue'),
				meta: { title: 'Object Storage', feature: ['addons', 'storage'] },
			},
			{
				path: 'mail',
				name: 'Mail',
				component: () => import('@/pages/services/Mail.vue'),
				meta: { title: __('Mail'), feature: ['addons', 'mail'] },
			},
			{
				path: 'mail/:region/domains/:domain',
				name: 'MailDomain',
				component: () => import('@/pages/services/MailDomainPage.vue'),
				meta: { title: __('Mail'), feature: ['addons', 'mail'] },
			},
			{
				path: 'mail/:region/accounts/:email',
				name: 'MailAccount',
				component: () => import('@/pages/services/MailAccountPage.vue'),
				meta: { title: __('Mail'), feature: ['addons', 'mail'] },
			},
			{
				path: 'billing',
				name: 'Billing',
				component: () => import('@/pages/billing/BillingOverviewPage.vue'),
				meta: { title: 'Billing' },
			},
			{
				path: 'billing/subscriptions',
				name: 'BillingSubscriptions',
				component: () => import('@/pages/billing/BillingSubscriptionsPage.vue'),
				meta: { title: 'Subscriptions' },
			},
			{
				path: 'billing/invoices',
				name: 'BillingInvoices',
				component: () => import('@/pages/billing/BillingInvoicesPage.vue'),
				meta: { title: 'Invoices' },
			},
			{
				path: 'billing/payments',
				name: 'BillingPayments',
				component: () => import('@/pages/billing/BillingPaymentsPage.vue'),
				meta: { title: 'Payments' },
			},
			{
				path: 'affiliate',
				name: 'Affiliate',
				component: () => import('@/pages/affiliate/AffiliatePage.vue'),
				meta: { title: __('Affiliate'), feature: 'affiliates' },
			},
			{
				path: 'settings',
				name: 'Settings',
				component: () => import('@/pages/settings/SettingsPage.vue'),
				meta: { title: 'Settings' },
			},
			// Mobile opens each settings tab as its own page — no dialog on a
			// phone. On desktop a link to a tab, such as one from the assistant,
			// opens the settings dialog over the page you are on instead.
			{
				path: 'settings/:tab',
				name: 'SettingsTab',
				component: () => import('@/pages/settings/SettingsDetailPage.vue'),
				meta: { title: 'Settings' },
				beforeEnter: async (
					to: RouteLocationNormalized,
					from: RouteLocationNormalized,
				) => {
					const { SETTINGS_TABS, isMobileViewport, openSettings } =
						await import('@/composables/useSettings')
					const tab = SETTINGS_TABS.find((t) => t.value === to.params.tab)
					if (!tab || isMobileViewport()) return true

					openSettings(tab.value)
					return from.matched.length ? false : '/'
				},
			},
			{
				path: 'support',
				name: 'Support',
				component: () => import('@/pages/servers/ServersPage.vue'),
				beforeEnter: async (
					_to: RouteLocationNormalized,
					from: RouteLocationNormalized,
				) => {
					const { openSupportDialog } = await import('@/composables/useSupport')
					openSupportDialog()
					return from.matched.length ? false : '/'
				},
			},
			{ path: 'team', redirect: '/team/members' },
			// Members + roles share one tabbed page. Settings fold into this surface
			// (rename beside the title, transfer on member rows, delete in team menu).
			// /team/roles and /team/settings stay as aliases.
			{
				path: 'team/members',
				name: 'Members',
				component: () => import('@/pages/team/AccessPage.vue'),
				meta: { title: 'Team' },
			},
			{ path: 'team/roles', redirect: '/team/members' },
			{ path: 'team/settings', redirect: '/team/members' },
		],
	},
]

export const router = createRouter({
	history: createWebHistory('/dashboard/'),
	routes,
})

// Route pairs that animate, keyed by the name their CSS selects on (see style.css).
const ROUTE_TRANSITIONS: Record<string, string> = {
	'Servers>Server': 'server-open',
	'Server>Servers': 'server-open-back',
	'Servers>NewServer': 'server-create',
	'NewServer>Servers': 'server-create-back',
	// A finished creation opens its server the same way the list does.
	'NewServer>Server': 'server-open',
	'Login>VerifyEmail': 'auth-step',
	'Signup>VerifyEmail': 'auth-step',
	'VerifyEmail>OnboardingSite': 'auth-step',
	'OnboardingSite>OnboardingProvisioning': 'auth-step',
	'VerifyEmail>Login': 'auth-step-back',
}

// The list layout of Servers has no map card to morph, so New server slides in as a
// page instead. Its names must not start with "server-create", or the map rules match.
const LIST_LAYOUT_TRANSITIONS: Record<string, string> = {
	'server-create': 'server-list-create',
	'server-create-back': 'server-list-create-back',
}

// Set when leaving Servers, so Cancel on New server reverses the way it came.
let isFleetMapLayout = true

function getRouteTransition(key: string): string | undefined {
	if (key === 'Servers>NewServer')
		isFleetMapLayout = Boolean(document.querySelector('.vt-server-map'))

	const transition = ROUTE_TRANSITIONS[key]
	if (!transition || isFleetMapLayout) return transition
	return LIST_LAYOUT_TRANSITIONS[transition] ?? transition
}

router.beforeResolve((to, from) => {
	const transition = getRouteTransition(
		`${String(from.name)}>${String(to.name)}`,
	)
	if (!document.startViewTransition || !transition) return

	const root = document.documentElement
	root.dataset.routeTransition = transition
	return new Promise<void>((resolve) => {
		const viewTransition = document.startViewTransition(
			() =>
				new Promise<void>((rendered) => {
					const stop = router.afterEach(() => {
						stop()
						nextTick(rendered)
					})

					resolve()
				}),
		)
		viewTransition.finished.finally(() => delete root.dataset.routeTransition)
	})
})

// Session state is seeded synchronously from boot data (window.user), so the
// guard can decide without awaiting. Sign-in and logout reload the page, except a
// product signup, which enters its new session in place (useAuth.enterSession).
router.beforeEach((to) => {
	const { isGuest } = useAuth()
	// Only a product signup has an onboarding funnel, which ends in its free trial site.
	// A direct Central signup buys its servers from the console.
	const productSignup = Boolean(carriedQuery(to.query).product)

	if (to.meta.public) {
		if (isGuest.value) rememberFirstTouch(to.query)
		if (isGuest.value || to.meta.allowSignedIn) return true
		// Logged in but on an auth page, such as browser-Back after verifying: go where sign-in would.
		const onboarding = productOnboarding(to.query)
		if (onboarding) return onboarding

		const destination = signInDestination(to.query)
		if (destination.startsWith('/dashboard/'))
			return destination.slice('/dashboard'.length)
		// Central's mailbox sign-in callback is a server route, not a console page.
		window.location.replace(destination)
		return false
	}

	if (isGuest.value) {
		return {
			path: '/login',
			query: { 'redirect-to': `/dashboard${to.fullPath}` },
		}
	}

	// A route behind a disabled feature flag doesn't exist for this session.
	// `feature` may name one flag or several; any one off redirects away.
	if (to.meta.feature) {
		const required = Array.isArray(to.meta.feature)
			? to.meta.feature
			: [to.meta.feature]
		if (required.some((flag) => !features[flag as keyof typeof features]))
			return '/servers'
	}

	if (to.path.startsWith('/onboarding') && !productSignup) return '/servers'

	// Warm the billing-profile completeness cache for the active team, non-blocking
	// (mirrors the legacy guard): money-moving actions gate on it via
	// useBillingSetup.requireSetup, but navigation stays open. Never redirects.
	const { activeTeam } = useSession()
	if (activeTeam.value) void fetchBillingSetup(activeTeam.value)

	return true
})
