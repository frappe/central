import { dayjs, frappeRequest } from 'frappe-ui'
import { computed, onScopeDispose, type Ref, ref, watch } from 'vue'
import { API, methodV1 } from '@/api/methods'
import { useFrappeDocEventListener } from '@/composables/useFrappeRealtime'
import { useSession } from '@/composables/useSession'
import {
	backgroundErrorToast,
	getErrorMessage,
	reportError,
} from '@/lib/feedback'
import type { ActivityEvent, ActivityPage } from '@/types/activity'

export type ActivityScope = 'server' | 'team'

export function useActivityFeed(
	scope: Ref<ActivityScope>,
	resourceId: Ref<string | null>,
	fixedCategory = '',
) {
	const { activeTeam } = useSession()
	const category = ref(fixedCategory)
	// [fromISO, toISO]; empty means the whole retention window
	const period = ref<string[]>([])
	const search = ref('')
	const events = ref<ActivityEvent[]>([])
	const nextCursor = ref<string | null>(null)
	const loading = ref(false)
	const loadingMore = ref(false)
	const error = ref('')
	let generation = 0

	const endpoint = computed(() =>
		scope.value === 'server' ? API.serverActivity : API.teamActivity,
	)
	const hasTarget = computed(
		() =>
			Boolean(activeTeam.value) &&
			(scope.value === 'team' || Boolean(resourceId.value)),
	)

	function requestPage(cursor: string | null) {
		return frappeRequest<ActivityPage>({
			url: methodV1(endpoint.value),
			method: 'GET',
			params: {
				team: activeTeam.value,
				...(scope.value === 'server' && resourceId.value
					? { resource_id: resourceId.value }
					: {}),
				...(category.value ? { category: category.value } : {}),
				...(search.value.trim() ? { search: search.value.trim() } : {}),
				...periodParams(period.value),
				...(cursor ? { cursor } : {}),
			},
		})
	}

	async function fetchPage(cursor: string | null, replace: boolean) {
		const current = generation
		error.value = ''
		if (replace) loading.value = true
		else loadingMore.value = true

		try {
			const result = await requestPage(cursor)
			if (current !== generation) return

			events.value = replace
				? result.events
				: [...events.value, ...result.events]
			nextCursor.value = result.next_cursor
		} catch (failure) {
			if (current === generation)
				error.value = getErrorMessage(failure, "Activity couldn't be loaded.")
		} finally {
			if (current === generation) {
				loading.value = false
				loadingMore.value = false
			}
		}
	}

	function reset() {
		events.value = []
		nextCursor.value = null
	}

	// The events on screen stay until the new first page replaces them, so a filter change
	// does not blank the list.
	async function reload() {
		generation += 1
		loadingMore.value = false
		if (!hasTarget.value) {
			reset()
			loading.value = false
			return
		}
		await fetchPage(null, true)
	}

	async function loadMore() {
		if (!nextCursor.value || loading.value || loadingMore.value) return
		await fetchPage(nextCursor.value, false)
	}

	// New events land on top; keep the pages and open rows already on screen.
	async function prependNewEvents() {
		if (!events.value.length) return reload()

		const current = generation
		try {
			const result = await requestPage(null)
			if (current !== generation) return
			const seen = new Set(events.value.map((event) => event.id))
			const fresh = result.events.filter((event) => !seen.has(event.id))
			events.value = [...fresh, ...events.value]
		} catch (failure) {
			backgroundErrorToast(failure, "New activity couldn't be loaded.")
		}
	}

	let reloadTimer: number | undefined
	useFrappeDocEventListener('Team', activeTeam, 'activity_changed', () => {
		// The team room has no resource detail, so any append may belong to this page.
		window.clearTimeout(reloadTimer)
		reloadTimer = window.setTimeout(prependNewEvents, 300)
	})
	let searchTimer: number | undefined
	watch(search, () => {
		window.clearTimeout(searchTimer)
		searchTimer = window.setTimeout(reload, 300)
	})

	onScopeDispose(() => {
		window.clearTimeout(reloadTimer)
		window.clearTimeout(searchTimer)
	})

	// Another team or server must not show the previous one's events while its page loads.
	watch(
		[activeTeam, resourceId, scope],
		() => {
			reset()
			reload()
		},
		{ immediate: true },
	)
	watch([category, period], reload)

	return {
		category,
		period,
		search,
		events,
		nextCursor,
		loading,
		loadingMore,
		error,
		reload,
		loadMore,
	}
}

// Whole local days as UTC instants; `until` is the next midnight and is exclusive.
function periodParams([from, to]: string[]): {
	since?: string
	until?: string
} {
	if (!from || !to) return {}
	return {
		since: dayjs(from).startOf('day').toISOString(),
		until: dayjs(to).add(1, 'day').startOf('day').toISOString(),
	}
}

const WINDOW_SIDE = 5
const WINDOW_STEP = 10

export const useEventWindow = (event: Ref<ActivityEvent>) => {
	const { activeTeam } = useSession()
	const newer = ref<ActivityEvent[]>([])
	const older = ref<ActivityEvent[]>([])
	const newerCursor = ref<string | null>(null)
	const olderCursor = ref<string | null>(null)
	const anchor = ref<ActivityEvent | null>(null)
	const loading = ref(false)
	const loadingNewer = ref(false)
	const loadingOlder = ref(false)
	const error = ref('')
	let generation = 0

	const events = computed(() =>
		anchor.value ? [...newer.value, anchor.value, ...older.value] : [],
	)

	const requestSide = (cursor: string, isNewer: boolean, limit: number) =>
		frappeRequest<ActivityPage>({
			url: methodV1(API.serverActivity),
			method: 'GET',
			params: {
				team: activeTeam.value,
				resource_id: anchor.value?.server?.id,
				cursor,
				limit,
				...(isNewer ? { newer: 1 } : {}),
			},
		})

	const load = async (center: ActivityEvent) => {
		generation += 1
		const current = generation

		anchor.value = center
		newer.value = []
		older.value = []
		newerCursor.value = null
		olderCursor.value = null
		error.value = ''

		if (!center.server) return

		loading.value = true

		try {
			const [after, before] = await Promise.all([
				requestSide(center.cursor, true, WINDOW_SIDE),
				requestSide(center.cursor, false, WINDOW_SIDE),
			])
			if (current !== generation) return

			newer.value = after.events
			newerCursor.value = after.next_cursor
			older.value = before.events
			olderCursor.value = before.next_cursor
		} catch (failure) {
			if (current === generation)
				error.value = getErrorMessage(failure, "Activity couldn't be loaded.")
		} finally {
			if (current === generation) loading.value = false
		}
	}

	const loadNewer = async () => {
		if (!newerCursor.value || loadingNewer.value) return

		const current = generation
		loadingNewer.value = true

		try {
			const page = await requestSide(newerCursor.value, true, WINDOW_STEP)
			if (current !== generation) return

			newer.value = [...page.events, ...newer.value]
			newerCursor.value = page.next_cursor
		} catch (failure) {
			reportError(failure, { title: "Newer activity couldn't be loaded" })
		} finally {
			loadingNewer.value = false
		}
	}

	const loadOlder = async () => {
		if (!olderCursor.value || loadingOlder.value) return

		const current = generation
		loadingOlder.value = true

		try {
			const page = await requestSide(olderCursor.value, false, WINDOW_STEP)
			if (current !== generation) return

			older.value = [...older.value, ...page.events]
			olderCursor.value = page.next_cursor
		} catch (failure) {
			reportError(failure, { title: "Older activity couldn't be loaded" })
		} finally {
			loadingOlder.value = false
		}
	}

	watch(
		() => event.value.id,
		() => {
			const isInWindow = events.value.some((item) => item.id === event.value.id)
			if (!isInWindow) load(event.value)
		},
		{ immediate: true },
	)

	return {
		events,
		newerCursor,
		olderCursor,
		loading,
		loadingNewer,
		loadingOlder,
		error,
		reload: () => load(event.value),
		loadNewer,
		loadOlder,
	}
}
