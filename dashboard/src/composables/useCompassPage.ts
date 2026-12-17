import { useCall } from 'frappe-ui'
import { watch } from 'vue'
import { useRoute } from 'vue-router'
import { API, method } from '@/api/methods'
import { useSession } from '@/composables/useSession'

/** Tells Compass the page and active team the user is on, so "this server" has a meaning. */
export function useCompassPage() {
	const route = useRoute()
	const { activeTeam } = useSession()
	const setPage = useCall<null, { path: string; team: string | null }>({
		url: method(API.setCompassPage),
		method: 'POST',
		immediate: false,
	})

	watch(
		() => [route.path, activeTeam.value] as const,
		([path, team]) => setPage.submit({ path, team: team ?? null }),
		{ immediate: true },
	)
}
