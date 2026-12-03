<script setup lang="ts">
import { Avatar, Badge, Button, useCall } from 'frappe-ui'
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
import { formatDate } from '@/lib/format'
import { resourceScopeLabel, roleOnResourceLabel } from '@/lib/resourceScope'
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
			subtitle: invite.expires_on
				? `Expires ${formatDate(invite.expires_on)}`
				: 'Invite sent',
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
	createListViewQuery({ sort: { key: 'access', direction: 'asc' } }),
)

const getRowKey = (row: RosterRow): string => row.key

const roleNames = (row: RosterRow): string =>
	row.roles.map((grant) => roleLabel(grant.role)).join(', ')

function memberRank(row: RosterRow): number {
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
		label: 'Member',
		value: (row) =>
			`${row.name} ${row.member?.email ?? row.member?.user ?? ''}`,
		sortable: true,
	},
	{
		key: 'access',
		label: 'Access',
		value: (row) =>
			row.roles
				.map((grant) =>
					roleOnResourceLabel(roleLabel(grant.role), grant, registry.value),
				)
				.join(', '),
		sortable: true,
		compare: (a, b) =>
			memberRank(a) - memberRank(b) || roleNames(a).localeCompare(roleNames(b)),
	},
	{ key: 'actions', label: '', width: '2.5rem', align: 'end' },
])

const roleFilters = computed<ListViewFilter[]>(() => [
	{
		key: 'access',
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
		row-class="min-h-12 py-1.5"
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
					:class="row.invite ? 'opacity-60' : ''"
				/>
				<div class="min-w-0">
					<div class="flex min-w-0 items-center gap-2">
						<span
							class="min-w-0 truncate text-sm-medium text-ink-gray-9"
							:title="row.name"
						>
							{{ row.name }}
						</span>

						<Badge
							v-if="row.invite"
							theme="amber"
							label="Invited"
							class="shrink-0"
						/>
						<Badge
							v-else-if="row.member?.status === 'Suspended'"
							theme="red"
							label="Suspended"
						/>
					</div>
					<p class="truncate text-p-sm text-ink-gray-5">{{ row.subtitle }}</p>
				</div>
			</div>
		</template>

		<template #access="{ row }">
			<div class="flex min-w-0 flex-col gap-1">
				<div
					v-for="grant in row.roles.slice(0, 3)"
					:key="`${grant.role}::${grant.resource_type}::${grant.resource_name}`"
					class="flex min-w-0 items-center gap-2"
				>
					<p class="truncate text-p-sm text-ink-gray-8">
						<span class="text-p-sm-medium">{{ roleLabel(grant.role) }}</span>
						<span class="text-ink-gray-5">
							on {{ resourceScopeLabel(grant, registry) }}
						</span>
					</p>
				</div>
				<p v-if="row.roles.length > 3" class="text-p-sm text-ink-gray-5">
					+{{ row.roles.length - 3 }}
					more
				</p>
				<p v-if="!row.roles.length" class="text-p-sm text-ink-gray-5">
					No access grants
				</p>
			</div>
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
