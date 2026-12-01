import { call, frappeRequest } from 'frappe-ui'
import { onScopeDispose, type Ref, ref, watch } from 'vue'
import { API, methodV1 } from '@/api/methods'
import { useSession } from '@/composables/useSession'
import { getErrorMessage } from '@/lib/feedback'
import type { KernelState } from '@/types/servers'

export function useServerKernel(resourceId: Ref<string>) {
	const { activeTeam } = useSession()
	const state = ref<KernelState | null>(null)
	const loading = ref(false)
	const error = ref('')
	const saving = ref(false)
	const saveError = ref('')
	let generation = 0

	async function refresh() {
		const current = ++generation
		state.value = null
		error.value = ''
		loading.value = false
		if (!activeTeam.value) return
		loading.value = true
		try {
			const result = await frappeRequest<KernelState>({
				url: methodV1(API.getKernelState),
				method: 'GET',
				params: { team: activeTeam.value, resource_id: resourceId.value },
			})
			if (current === generation) state.value = result
		} catch (failure) {
			if (current === generation)
				error.value = getErrorMessage(failure, "The kernel couldn't be loaded.")
		} finally {
			if (current === generation) loading.value = false
		}
	}

	async function change(kernelId: string): Promise<boolean> {
		if (saving.value || !activeTeam.value) return false
		saving.value = true
		saveError.value = ''
		try {
			await call(API.changeKernel, {
				team: activeTeam.value,
				resource_id: resourceId.value,
				kernel_id: kernelId,
			})
			await refresh()
			return true
		} catch (failure) {
			saveError.value = getErrorMessage(
				failure,
				"The kernel couldn't be changed. Try again.",
			)
			return false
		} finally {
			saving.value = false
		}
	}

	watch([activeTeam, resourceId], refresh, { immediate: true })
	onScopeDispose(() => {
		generation++
	})
	return { state, loading, error, saving, saveError, refresh, change }
}
