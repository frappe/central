import { computed } from 'vue'
import { type LocationQueryRaw, useRoute, useRouter } from 'vue-router'
import { useSession } from '@/composables/useSession'
import { queryString } from '@/lib/auth'
import { saveServerListQuery } from '@/lib/serverListFilters'
import { type ServerVisual, STATUS_FILTERS } from '@/lib/serverMap'

type StatusFilter = ServerVisual['key'] | ''

const isStatusFilter = (value: string): value is StatusFilter =>
	!value || STATUS_FILTERS.some((status) => status.key === value)

/** The Servers URL owns the status, search and region that the map and the list share. */
export function useServerListRoute() {
	const route = useRoute()
	const router = useRouter()
	const { activeTeam } = useSession()

	// Remember the last URL change, so two quick changes (like "Clear filters") do not overwrite each other.
	let pendingRouteQuery: LocationQueryRaw | null = null

	function replaceRouteQuery(patch: LocationQueryRaw): void {
		const query = { ...(pendingRouteQuery ?? route.query), ...patch }
		pendingRouteQuery = query
		saveServerListQuery(activeTeam.value, query)
		void router.replace({ query }).finally(() => {
			if (pendingRouteQuery === query) pendingRouteQuery = null
		})
	}

	const status = computed<StatusFilter>({
		get: () => {
			const value = queryString(route.query.status)
			return isStatusFilter(value) ? value : ''
		},
		set: (value) => replaceRouteQuery({ status: value || undefined }),
	})

	const search = computed<string>({
		get: () => queryString(route.query.search),
		set: (value) => replaceRouteQuery({ search: value || undefined }),
	})

	const region = computed<string>({
		get: () => queryString(route.query.region),
		set: (value) => replaceRouteQuery({ region: value || undefined }),
	})

	return { status, search, region, replaceRouteQuery }
}
