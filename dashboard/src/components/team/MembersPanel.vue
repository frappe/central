<script setup lang="ts">
import { Avatar, Button, useCall } from 'frappe-ui'
import { computed, ref, watch } from 'vue'
import { API, method } from '@/api/methods'
import {
	createListViewQuery,
	ListView,
	type ListViewColumn,
	type ListViewFilter,
} from '@/components/common/list-view'
import InvitationRowActions from '@/components/team/InvitationRowActions.vue'
import InviteMemberDialog from '@/components/team/InviteMemberDialog.vue'
import ManageRolesDialog from '@/components/team/ManageRolesDialog.vue'
import RemoveMemberDialog from '@/components/team/RemoveMemberDialog.vue'
import TeamMemberRowActions from '@/components/team/TeamMemberRowActions.vue'
import TransferOwnershipDialog from '@/components/team/TransferOwnershipDialog.vue'

import { useCapabilities } from '@/composables/useCapabilities'
import { useTeamInvitations } from '@/composables/useTeamInvitations'
import { useTeamMembers } from '@/composables/useTeamMembers'
import { useTeamRoles } from '@/composables/useTeamRoles'
import { teamParams } from '@/composables/useTeamScope'
import { useTeamSettings } from '@/composables/useTeamSettings'
import { getAvatarTheme } from '@/lib/avatar'
import { formatDate } from '@/lib/format'
import { resourceScopeLabel, roleOnResourceLabel } from '@/lib/resourceScope'
import { __ } from '@/lib/translate'
import type {
	InvitationRow,
	TeamMemberRoleAssignment,
	TeamMemberRow,
	TeamRegistry,
} from '@/types/api'

const inviteDialog = ref(false)
const selectedMember = ref<TeamMemberRow | null>(null)
const activeDialog = ref<'manage' | 'remove' | 'transfer' | null>(null)

const openDialog = (
	dialog: 'manage' | 'remove' | 'transfer',
	member: TeamMemberRow,
): void => {
	selectedMember.value = member
	activeDialog.value = dialog
}

const { members, loading, error, busy, reload } = useTeamMembers()
const {
	invitations,
	busy: inviteBusy,
	reload: reloadInvites,
	resend,
	revoke,
} = useTeamInvitations()

const { roles, roleLabel } = useTeamRoles()
const { canManageMembers } = useCapabilities()
const { isOwner } = useTeamSettings()

const registryCall = useCall<TeamRegistry, { team: string }>({
	url: method(API.registry),
	params: teamParams,
	immediate: false,
})

watch(
	members,
	(list) => {
		if (list.length && !registryCall.data) registryCall.reload()
	},
	{ immediate: true },
)

const registry = computed(() => registryCall.data)

interface RosterRow {
	key: string
	name: string
	subtitle: string
	roles: TeamMemberRoleAssignment[]
	member: TeamMemberRow | null
	invite: InvitationRow | null
}

const inviterName = (user: string): string =>
	members.value.find((member) => member.user === user)?.full_name ?? user

const STATUS_DOTS: Record<string, string> = {
	Active: 'bg-surface-gray-5',
	Invited: 'bg-surface-amber-7',
	Suspended: 'bg-surface-red-7',
}

const MEMBER_STATUS_LABELS: Record<string, string> = {
	Active: __('Active'),
	Suspended: __('Suspended'),
}

const getStatus = (row: RosterRow): string =>
	row.invite ? 'Invited' : (row.member?.status ?? 'Active')

const getStatusLabel = (row: RosterRow): string => {
	if (!row.invite) return MEMBER_STATUS_LABELS[getStatus(row)] ?? getStatus(row)

	return row.invite.expires_on
		? __('Expires {0}', [formatDate(row.invite.expires_on)])
		: __('Invited')
}

const getGrantKey = (grant: TeamMemberRoleAssignment): string =>
	`${grant.role}::${grant.resource_type}::${grant.resource_name}`

const roster = computed<RosterRow[]>(() => [
	...members.value.map((member) => ({
		key: member.user,
		name: member.full_name,
		subtitle: member.email ?? member.user,
		roles: member.roles,
		member,
		invite: null,
	})),
	...invitations.value
		.filter((invite) => invite.status === 'Pending')
		.map((invite) => ({
			key: invite.name,
			name: invite.email,
			subtitle: invite.invited_by
				? __('Invited by {0}', [inviterName(invite.invited_by)])
				: __('Invitation'),
			roles: [
				{
					role: invite.role,
					resource_type: invite.resource_type ?? '*',
					resource_name: invite.resource_name ?? null,
				},
			],
			member: null,
			invite,
		})),
])

const query = ref(
	createListViewQuery({ sort: { key: 'role', direction: 'asc' } }),
)

const getRowKey = (row: RosterRow): string => row.key

const roleNames = (row: RosterRow): string =>
	row.roles.map((grant) => roleLabel(grant.role)).join(', ')

const memberRank = (row: RosterRow): number => {
	if (row.invite) return 4

	const ranks = row.roles.map((grant) => {
		const label = roleLabel(grant.role)
		if (label === 'Owner') return 0
		if (label === 'Admin') return 1
		return 2
	})

	return ranks.length ? Math.min(...ranks) : 3
}

const columns = computed<ListViewColumn<RosterRow>[]>(() => [
	{
		key: 'member',
		label: __('Member'),
		value: (row) =>
			`${row.name} ${row.member?.email ?? row.member?.user ?? ''}`,
		sortable: true,
	},
	{
		key: 'role',
		label: __('Role'),
		width: '9rem',
		value: roleNames,
		sortable: true,
		compare: (a, b) =>
			memberRank(a) - memberRank(b) || roleNames(a).localeCompare(roleNames(b)),
	},
	{
		key: 'access',
		label: __('Access to'),
		width: '18rem',
		value: (row) =>
			row.roles
				.map((grant) =>
					roleOnResourceLabel(roleLabel(grant.role), grant, registry.value),
				)
				.join(', '),
	},
	{
		key: 'status',
		label: __('Status'),
		width: '10rem',
		value: getStatusLabel,
	},
	{ key: 'actions', label: '', width: '2.5rem', align: 'end' },
])

const roleFilters = computed<ListViewFilter[]>(() => [
	{
		key: 'role',
		label: 'Roles',
		allLabel: 'All roles',
		options: [...new Set(roles.value.map((role) => roleLabel(role.name)))].map(
			(label) => ({ label, value: label }),
		),
	},
])
</script>

<template>
	<ListView
		v-model:query="query"
		:rows="roster"
		:columns="columns"
		:row-key="getRowKey"
		:loading="loading"
		:error="error"
		searchable
		search-placeholder="Search members by name, email"
		:filters="roleFilters"
		item-label="member"
		row-class="min-h-14 py-2"
		min-width="960px"
		:show-page-size="false"
		:show-count="false"
		:empty-state="{
			title: 'No members yet',
			description: 'Invite someone to share access to this team\'s resources.',
		}"
		@retry="reload"
	>
		<template #controls-start>
			<slot name="controls-start" />
		</template>

		<template #toolbar>
			<Button
				v-if="canManageMembers"
				variant="solid"
				label="Invite"
				icon-left="lucide-user-plus"
				@click="inviteDialog = true"
			/>
		</template>

		<template #member="{ row }">
			<div class="flex min-w-0 items-center gap-3">
				<Avatar
					:image="row.member?.user_image ?? undefined"
					:label="row.name"
					:theme="getAvatarTheme(row.member?.user ?? row.name)"
					size="lg"
				/>

				<div class="flex min-w-0 flex-col gap-0.5">
					<span class="truncate text-base-medium text-ink-gray-9">
						{{ row.name }}
					</span>
					<span class="truncate text-sm text-ink-gray-6">
						{{ row.subtitle }}
					</span>
				</div>
			</div>
		</template>

		<template #role="{ row }">
			<div class="flex min-w-0 flex-col gap-1 text-base text-ink-gray-8">
				<span
					v-for="grant in row.roles"
					:key="getGrantKey(grant)"
					class="truncate"
				>
					{{ roleLabel(grant.role) }}
				</span>
			</div>
		</template>

		<template #access="{ row }">
			<div class="flex min-w-0 flex-col gap-1 text-base text-ink-gray-7">
				<span
					v-for="grant in row.roles"
					:key="getGrantKey(grant)"
					class="truncate"
				>
					{{ resourceScopeLabel(grant, registry) }}
				</span>
				<span v-if="!row.roles.length" class="text-ink-gray-6">
					{{ __('No access') }}
				</span>
			</div>
		</template>

		<template #status="{ row }">
			<span class="flex items-center gap-2 text-sm text-ink-gray-7">
				<span
					class="size-2 shrink-0 rounded-full"
					:class="STATUS_DOTS[getStatus(row)]"
					aria-hidden="true"
				/>
				{{ getStatusLabel(row) }}
			</span>
		</template>

		<template #actions="{ row }">
			<InvitationRowActions
				v-if="row.invite"
				:invitation="row.invite"
				:can-manage="canManageMembers"
				:busy="inviteBusy === row.invite.name"
				@resend="resend"
				@revoke="revoke"
			/>
			<TeamMemberRowActions
				v-else-if="row.member"
				:member="row.member"
				:can-manage="canManageMembers"
				:is-owner="isOwner"
				:busy="busy === row.member.user"
				@manage-access="openDialog('manage', $event)"
				@transfer-requested="openDialog('transfer', $event)"
				@remove-requested="openDialog('remove', $event)"
			/>
		</template>
	</ListView>

	<InviteMemberDialog v-model:open="inviteDialog" @invited="reloadInvites" />
	<ManageRolesDialog
		:open="activeDialog === 'manage'"
		:member="selectedMember"
		@update:open="activeDialog = null"
	/>
	<RemoveMemberDialog
		:open="activeDialog === 'remove'"
		:member="selectedMember"
		@update:open="activeDialog = null"
	/>
	<TransferOwnershipDialog
		:open="activeDialog === 'transfer'"
		:member="selectedMember"
		@update:open="activeDialog = null"
	/>
</template>
