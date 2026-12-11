import { call, frappeRequest } from 'frappe-ui'
import { ref, watch } from 'vue'
import { API, methodV1 } from '@/api/methods'
import { useSession } from '@/composables/useSession'
import { getErrorMessage } from '@/lib/feedback'

export interface SupportAccess {
	name: string
	site: string
	server: string
	ticket: string
	access_allowed_till: string
	can_revoke: boolean
}

// Shared so a revoke in one view (ticket list) also clears the row in another (server Access tab).
const rows = ref<SupportAccess[]>([])
const loading = ref(false)
const error = ref('')
let generation = 0

export function useSupportAccess() {
	const { activeTeam } = useSession()

	async function reload() {
		const current = ++generation
		rows.value = []
		error.value = ''
		if (!activeTeam.value) {
			loading.value = false
			return
		}
		loading.value = true
		try {
			const result = await frappeRequest<SupportAccess[]>({
				url: methodV1(API.listSupportAccess),
				method: 'GET',
				params: { team: activeTeam.value },
			})
			if (current === generation) rows.value = result
		} catch (failure) {
			if (current === generation)
				error.value = getErrorMessage(
					failure,
					"Support access couldn't be loaded.",
				)
		} finally {
			if (current === generation) loading.value = false
		}
	}

	watch(activeTeam, reload, { immediate: true })

	async function revoke(name: string) {
		await call(API.revokeSupportAccess, { name })
		await reload()
	}

	return { rows, loading, error, reload, revoke }
}
