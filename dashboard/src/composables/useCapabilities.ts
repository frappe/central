import { useCall } from 'frappe-ui'
import { computed } from 'vue'
import { API, method } from '@/api/methods'
import { teamParams, whenTeamReady } from '@/composables/useTeamScope'

// Mirrors Central's capability IAM (central/iam.my_capabilities). Computed once
// and bound to every screen: the UI just avoids offering buttons the API would
// 403 — the server re-checks every call. Re-fetches whenever the active team
// changes. The lifecycle gates map one-to-one to the server-side checks in
// central/api/servers.py: power drives start/stop, terminate destroys, open mints the
// bench SSO link. Viewing and opening a server use the same authority. A server flag is
// true when the user holds it on any server; each server row carries its own
// `capabilities`, which `getServerActions` reads for that row's buttons.

const capsCall = useCall<string[], { team: string }>({
	url: method(API.myCapabilities),
	params: teamParams,
	refetch: true,
	immediate: false,
})

whenTeamReady(() => capsCall.reload())

function has(cap: string): boolean {
	return capsCall.data?.includes(cap) ?? false
}

export function useCapabilities() {
	return {
		loading: computed(() => capsCall.loading),
		canViewServers: computed(() => has('server:view')),
		canCreateServer: computed(() => has('server:create')),
		canPowerServer: computed(() => has('server:power')),
		canManageNetwork: computed(() => has('server:network')),
		canResizeServer: computed(() => has('server:resize')),
		canTerminateServer: computed(() => has('server:terminate')),
		canSnapshotServer: computed(() => has('server:snapshot')),
		canDownloadTrialData: computed(() => has('trial:download')),
		canManageSSHKeys: computed(() => has('server:ssh-key')),
		canManageWireGuard: computed(() => has('server:wireguard')),
		canOpenConsole: computed(() => has('server:console')),
		canViewClusters: computed(() => has('cluster:view')),
		canViewBilling: computed(() => has('billing:view')),
		canManageBilling: computed(() => has('billing:manage')),
		// Object storage: view lists buckets and usage; manage creates, rotates and deletes them.
		canViewServices: computed(() => has('service:view')),
		canManageServices: computed(() => has('service:manage')),
		// Mail: view reads domains and accounts; manage changes them and mints credentials.
		canViewMail: computed(() => has('mail:view')),
		canManageMail: computed(() => has('mail:manage')),
		// Team & identity — every active member can view the roster (membership is
		// "any capability on the team"); managing members/roles and editing or
		// deleting the team are the gated mutations.
		isMember: computed(() => (capsCall.data?.length ?? 0) > 0),
		canManageMembers: computed(() => has('team:manage_members')),
		canEditTeam: computed(() => has('team:edit')),
		canDeleteTeam: computed(() => has('team:delete')),
		canSetCompassActions: computed(() => has('team:compass-actions')),
		reload: () => capsCall.reload(),
	}
}
