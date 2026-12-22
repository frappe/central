import { useCall } from 'frappe-ui'
import { computed } from 'vue'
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

	async function openAsTeam(
		team: string,
		resourceId: string,
		reason: string,
		notifyOwner: boolean,
	): Promise<void> {
		// submit() rejects on a server error. The dialog shows it from `error`.
		try {
			await impersonateCall.submit({
				team,
				reason,
				notify_owner: notifyOwner ? 1 : 0,
			})
		} catch {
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
			impersonateCall.error
				? getErrorMessage(impersonateCall.error, __("Couldn't open the team."))
				: '',
		),
		reset: () => impersonateCall.reset(),
	}
}
