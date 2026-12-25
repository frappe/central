import { call } from 'frappe-ui'
import { type Ref, ref, watch } from 'vue'
import { API } from '@/api/methods'
import { useSession } from '@/composables/useSession'
import { getErrorMessage } from '@/lib/feedback'
import { __ } from '@/lib/translate'

/** Whether a server's sites can change the team's billing. `saved` is null until the server loads. */
export function useInAppBilling(
	resourceId: Ref<string>,
	saved: Ref<boolean | null>,
) {
	const { activeTeam } = useSession()
	const isAllowed = ref<boolean | null>(null)
	const saving = ref(false)
	const saveError = ref('')

	async function save(enabled: boolean): Promise<boolean> {
		if (saving.value || !activeTeam.value) return false

		const target = resourceId.value
		saving.value = true
		saveError.value = ''
		try {
			await call(API.setInAppBilling, {
				team: activeTeam.value,
				resource_id: target,
				enabled,
			})
			if (target !== resourceId.value) return false
			isAllowed.value = enabled
			return true
		} catch (failure) {
			if (target === resourceId.value)
				saveError.value = getErrorMessage(
					failure,
					__("In-app cloud billing wasn't changed. Try again."),
				)
			return false
		} finally {
			saving.value = false
		}
	}

	watch(
		[resourceId, saved],
		() => {
			isAllowed.value = saved.value
			saveError.value = ''
		},
		{ immediate: true },
	)

	return { isAllowed, saving, saveError, save }
}
