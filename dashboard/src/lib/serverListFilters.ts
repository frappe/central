import type { LocationQuery, LocationQueryRaw } from 'vue-router'
import type { ListViewQuery, ListViewSort } from '@/components/common/list-view'
import { queryString } from '@/lib/auth'

// Filter keys are column names, such as "created". The URL uses clearer names, such as "creator".
const SERVER_FILTER_PARAMETERS = {
	status: 'status',
	created: 'creator',
	name: 'image',
	region: 'region',
} as const

const filterParameters = Object.entries(SERVER_FILTER_PARAMETERS)

const LIST_PARAMETERS = [
	'search',
	'sort',
	...Object.values(SERVER_FILTER_PARAMETERS),
]

export const DEFAULT_SERVER_SORT: ListViewSort = {
	key: 'created',
	direction: 'desc',
}

// The URL names a sort as "name-asc". It leaves out the default sort, and "none" means unsorted.
const NO_SORT = 'none'

type ServerListUrlQuery = Pick<ListViewQuery, 'search' | 'sort' | 'filters'>

export function getServerListQuery(query: LocationQuery): ServerListUrlQuery {
	const filters: Record<string, string> = {}
	for (const [key, parameter] of filterParameters) {
		const value = queryString(query[parameter])
		if (value) filters[key] = value
	}
	return {
		search: queryString(query.search),
		sort: getSort(queryString(query.sort)),
		filters,
	}
}

// An empty value becomes undefined, so the router removes it from the URL.
export function getServerListParameters(
	query: ServerListUrlQuery,
): LocationQueryRaw {
	const parameters: LocationQueryRaw = {
		search: query.search || undefined,
		sort: getSortParameter(query.sort),
	}
	for (const [key, parameter] of filterParameters)
		parameters[parameter] = query.filters[key] || undefined
	return parameters
}

export function hasServerListParameters(query: LocationQuery): boolean {
	return LIST_PARAMETERS.some((parameter) => queryString(query[parameter]))
}

// Each team has its own entry, so one team's filters never empty another team's list.
export function saveServerListQuery(
	team: string | null,
	query: LocationQueryRaw,
): void {
	if (!team) return
	const saved = getListParameters(query)
	try {
		if (Object.keys(saved).length)
			sessionStorage.setItem(getSavedQueryKey(team), JSON.stringify(saved))
		else sessionStorage.removeItem(getSavedQueryKey(team))
	} catch {
		/* storage unavailable: the list opens without filters */
	}
}

export function getSavedServerListQuery(
	team: string | null,
): Record<string, string> | null {
	if (!team) return null
	let saved: Record<string, unknown> | null = null
	try {
		saved = JSON.parse(sessionStorage.getItem(getSavedQueryKey(team)) ?? 'null')
	} catch {
		/* storage unavailable or a damaged entry */
	}

	// A damaged entry is removed, so it can never block the list from opening.
	const query = getListParameters(saved ?? {})
	if (Object.keys(query).length) return query
	saveServerListQuery(team, {})
	return null
}

function getListParameters(
	query: Record<string, unknown>,
): Record<string, string> {
	const parameters: Record<string, string> = {}
	for (const parameter of LIST_PARAMETERS) {
		const value = query[parameter]
		if (typeof value === 'string' && value) parameters[parameter] = value
	}
	return parameters
}

function getSort(parameter: string): ListViewSort | null {
	if (!parameter) return DEFAULT_SERVER_SORT
	if (parameter === NO_SORT) return null
	const [key, direction] = parameter.split('-')
	if (direction === 'asc' || direction === 'desc') return { key, direction }
	return DEFAULT_SERVER_SORT
}

function getSortParameter(sort: ListViewSort | null): string | undefined {
	if (!sort) return NO_SORT
	const isDefault =
		sort.key === DEFAULT_SERVER_SORT.key &&
		sort.direction === DEFAULT_SERVER_SORT.direction
	return isDefault ? undefined : `${sort.key}-${sort.direction}`
}

function getSavedQueryKey(team: string): string {
	return `server-list-query:${team}`
}
