import { useCall } from 'frappe-ui'
import { onScopeDispose, watch } from 'vue'
import { useRoute } from 'vue-router'
import { API, method } from '@/api/methods'
import { useSession } from '@/composables/useSession'

// The server forgets the page after 30 minutes.
const RENEW_MILLISECONDS = 10 * 60 * 1000

/** Tells Compass the page and active team the user is on, so "this server" has a meaning. */
export function useCompassPage() {
	const route = useRoute()
	const { activeTeam } = useSession()
	const setPage = useCall<null, { path: string; team: string | null }>({
		url: method(API.setCompassPage),
		method: 'POST',
		immediate: false,
	})

	const sendPage = () =>
		setPage.submit({ path: route.path, team: activeTeam.value ?? null })
	watch(() => [route.path, activeTeam.value], sendPage, { immediate: true })

	// Only the focused tab renews the page, so a background tab does not replace it.
	const timer = window.setInterval(
		() => document.hasFocus() && sendPage(),
		RENEW_MILLISECONDS,
	)
	window.addEventListener('focus', sendPage)
	onScopeDispose(() => {
		window.clearInterval(timer)
		window.removeEventListener('focus', sendPage)
	})
}
