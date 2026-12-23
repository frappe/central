import { useCall } from 'frappe-ui'
import { computed, ref } from 'vue'
import { API, method } from '@/api/methods'
import { rememberSupportReason } from '@/composables/useSession'
import { getErrorMessage } from '@/lib/feedback'
import { __ } from '@/lib/translate'

/** Open a team as its owner and land on one of its servers. */
export function useImpersonateTeam() {
	const impersonateCall = useCall<
		{ url: string },
		{ team: string; reason: string; notify_owner: 0 | 1 }
	>({
		url: method(API.impersonateTeamOwner),
		method: 'POST',
		immediate: false,
	})
	// useCall keeps its error until the next request, so the failure of the latest
	// attempt is held here and `clearError` clears it.
	const failure = ref<unknown>(null)

	async function openAsTeam(
		team: string,
		resourceId: string,
		reason: string,
		notifyOwner: boolean,
	): Promise<void> {
		// The dialog shows a failure from `error`.
		failure.value = null
		try {
			await impersonateCall.submit({
				team,
				reason,
				notify_owner: notifyOwner ? 1 : 0,
			})
		} catch (exception) {
			failure.value = exception
			return
		}

		rememberSupportReason(reason)

		const params = new URLSearchParams({ view_as: team })
		window.location.assign(
			`/dashboard/servers/${encodeURIComponent(resourceId)}?${params}`,
		)
	}

	return {
		openAsTeam,
		opening: computed(() => impersonateCall.loading),
		error: computed(() =>
			failure.value
				? getErrorMessage(failure.value, __("Couldn't open the team."))
				: '',
		),
		clearError: () => {
			failure.value = null
		},
	}
}
