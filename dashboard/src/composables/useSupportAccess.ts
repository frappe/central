import { call, frappeRequest } from 'frappe-ui'
import { ref, watch } from 'vue'
import { API, methodV1 } from '@/api/methods'
import { useSession } from '@/composables/useSession'
import { getErrorMessage } from '@/lib/feedback'

export interface SupportAccess {
	name: string
	site: string | null
	server: string
	ticket: string
	status: 'Pending' | 'Accepted'
	access_allowed_till: string | null
	can_answer: boolean
}

export type SupportAccessAnswer = 'accept' | 'reject' | 'revoke'

// Shared so an answer on the server Access tab also updates the ticket list.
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

	async function answer(name: string, answer: SupportAccessAnswer) {
		await call(API.answerSupportAccess, { name, answer })
		await reload()
	}

	return { rows, loading, error, reload, answer }
}
