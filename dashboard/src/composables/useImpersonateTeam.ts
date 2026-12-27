import { useCall } from 'frappe-ui'
import { computed } from 'vue'
import { API, method } from '@/api/methods'
import { useLatestFailure } from '@/composables/useLatestFailure'
import { rememberSupportReason } from '@/composables/useSession'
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
	const { message, clear, run } = useLatestFailure(
		__("Couldn't open the team."),
	)

	async function openAsTeam(
		team: string,
		resourceId: string,
		reason: string,
		notifyOwner: boolean,
	): Promise<void> {
		// The dialog shows a failure from `error`.
		const opened = await run(() =>
			impersonateCall.submit({
				team,
				reason,
				notify_owner: notifyOwner ? 1 : 0,
			}),
		)
		if (!opened) return

		rememberSupportReason(reason)

		const params = new URLSearchParams({ view_as: team })
		window.location.assign(
			`/dashboard/servers/${encodeURIComponent(resourceId)}?${params}`,
		)
	}

	return {
		openAsTeam,
		opening: computed(() => impersonateCall.loading),
		error: message,
		clearError: clear,
	}
}
