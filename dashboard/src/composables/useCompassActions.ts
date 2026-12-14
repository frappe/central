import { useCall } from 'frappe-ui'
import { computed, ref } from 'vue'
import { API, method } from '@/api/methods'
import { useSession } from '@/composables/useSession'
import { reportError, successToast } from '@/lib/feedback'
import { __ } from '@/lib/translate'

const saveCall = useCall<
	{ compass_actions: boolean },
	{ team: string; enabled: boolean }
>({
	url: method(API.setCompassActions),
	method: 'POST',
	immediate: false,
})

/** The active team's switch that lets Compass make approved changes. */
export function useCompassActions() {
	const { teams, activeTeam, isLoaded, reload } = useSession()

	// Show the value asked for while it saves. A failed save puts the stored value back.
	const requested = ref<boolean | null>(null)
	const enabled = computed(
		() =>
			requested.value ??
			Boolean(
				teams.value.find((t) => t.name === activeTeam.value)?.compass_actions,
			),
	)

	async function setEnabled(value: boolean): Promise<void> {
		requested.value = value
		try {
			await saveCall.submit({ team: activeTeam.value!, enabled: value })
			if (saveCall.error) throw saveCall.error
			successToast(
				value
					? __('Compass can make approved changes.')
					: __('Compass will not make changes.'),
			)
			await reload()
		} catch (e) {
			reportError(e, { title: __("Couldn't change Compass actions") })
		} finally {
			requested.value = null
		}
	}

	return {
		enabled,
		setEnabled,
		saving: computed(() => requested.value !== null),
		loaded: isLoaded,
	}
}
