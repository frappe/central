import type { LocationQuery, LocationQueryRaw } from 'vue-router'
import { queryString } from '@/lib/auth'

// Filter keys are column names, such as "created". The URL uses clearer names, such as "creator".
const SERVER_FILTER_PARAMETERS = {
	created: 'creator',
	name: 'image',
	region: 'region',
} as const

const filterParameters = Object.entries(SERVER_FILTER_PARAMETERS)

export function getServerFilters(query: LocationQuery): Record<string, string> {
	const filters: Record<string, string> = {}
	for (const [key, parameter] of filterParameters) {
		const value = queryString(query[parameter])
		if (value) filters[key] = value
	}
	return filters
}

// An empty filter becomes undefined, so the router removes it from the URL.
export function getServerFilterParameters(
	filters: Record<string, string>,
): LocationQueryRaw {
	const parameters: LocationQueryRaw = {}
	for (const [key, parameter] of filterParameters)
		parameters[parameter] = filters[key] || undefined
	return parameters
}
