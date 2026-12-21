<script setup lang="ts">
import { Avatar, Badge, Button } from 'frappe-ui'
import { computed, ref } from 'vue'

import {
	createListViewQuery,
	ListView,
	type ListViewColumn,
} from '@/components/common/list-view'
import RoleBuilderDialog from '@/components/team/RoleBuilderDialog.vue'
import RoleCapabilitiesPanel from '@/components/team/RoleCapabilitiesPanel.vue'
import RoleRowActions from '@/components/team/RoleRowActions.vue'

import { useCapabilities } from '@/composables/useCapabilities'
import { useTeamMembers } from '@/composables/useTeamMembers'
import { useTeamRoles } from '@/composables/useTeamRoles'
import { useTeamRowSelection } from '@/composables/useTeamRowSelection'
import { getAvatarTheme } from '@/lib/avatar'
import { reportError } from '@/lib/feedback'
import { getRoleAreaAccess, ROLE_AREAS, roleDisplay } from '@/lib/roles'
import { __ } from '@/lib/translate'
import type { TeamMemberRow, TeamRoleRow } from '@/types/api'

const newRoleDialog = ref(false)
const { roles, loading, error, reload, deleteRole } = useTeamRoles()
const { members } = useTeamMembers()
const { canManageMembers } = useCapabilities()

const query = ref(createListViewQuery())
const deletingName = ref('')

// Role doc name -> members holding it, for the avatar stack in the Members column.
const membersByRole = computed<Record<string, TeamMemberRow[]>>(() => {
	const map: Record<string, TeamMemberRow[]> = {}
	for (const member of members.value) {
		const uniqueRoles = new Set(member.roles.map((grant) => grant.role))
		for (const role of uniqueRoles) {
			;(map[role] ??= []).push(member)
		}
	}
	return map
})

const roleMembers = (role: TeamRoleRow): TeamMemberRow[] =>
	membersByRole.value[role.name] ?? []

const onDeleteRole = async (role: TeamRoleRow): Promise<void> => {
	deletingName.value = role.name

	try {
		await deleteRole(role.name, role.role_name)
	} catch (error) {
		reportError(error)
	} finally {
		deletingName.value = ''
	}
}

const columns: ListViewColumn<TeamRoleRow>[] = [
	{
		key: 'role',
		label: 'Role',
		value: (role) => role.role_name,
		sortable: true,
	},
	...ROLE_AREAS.map((area) => ({
		key: area.key,
		label: area.label,
		width: '7rem',
		value: (role: TeamRoleRow) =>
			getRoleAreaAccess(role.capabilities, area.prefixes) ?? '',
	})),
	{ key: 'members', label: 'Members', width: '10rem' },
	{ key: 'actions', label: '', width: '2.5rem', align: 'end' },
]

const ACCESS_LABELS = { manage: __('Manage'), view: __('View') }

const getRoleKey = (role: TeamRoleRow): string => role.name

// Clicking a role opens its capabilities — the definitive "what does this role
// mean" view. Selection resolves through `roles`, so a deleted role (or a team
// switch) closes the panel on its own.
const { selectedKey, selected, select, clear } = useTeamRowSelection(
	roles,
	getRoleKey,
)
</script>

<template>
	<ListView
		v-model:query="query"
		:rows="roles"
		:columns="columns"
		:row-key="getRoleKey"
		:loading="loading"
		:error="error"
		searchable
		search-placeholder="Search roles..."
		item-label="role"
		row-class="min-h-14 py-2"
		:show-page-size="false"
		:show-count="false"
		:active-key="selectedKey"
		:empty-state="{
			title: 'No roles yet',
			description: canManageMembers
				? 'Create a role to choose what team members can view and change.'
				: 'Roles define what team members can view and change. Ask a team admin to create a role.',
		}"
		@retry="reload"
		@row-click="select"
	>
		<!-- The page's view switcher rides on the controls row, ahead of search. -->
		<template #controls-start>
			<slot name="controls-start" />
		</template>

		<template #toolbar>
			<Button
				v-if="canManageMembers"
				label="New role"
				icon-left="lucide-plus"
				@click="newRoleDialog = true"
			/>
		</template>

		<template #role="{ row }">
			<div class="flex min-w-0 items-center gap-3">
				<span
					class="flex size-8 shrink-0 items-center justify-center rounded-4 bg-surface-gray-2 text-ink-gray-7"
				>
					<span
						:class="roleDisplay(row).icon"
						class="size-4"
						aria-hidden="true"
					/>
				</span>

				<div class="flex min-w-0 flex-col gap-0.5">
					<p class="flex items-center gap-2 text-base-medium text-ink-gray-9">
						{{ row.role_name }}
						<Badge v-if="!row.is_system" :label="__('Custom')" />
					</p>
					<p class="text-sm text-ink-gray-6">
						{{ roleDisplay(row).description }}
					</p>
				</div>
			</div>
		</template>

		<template v-for="area in ROLE_AREAS" :key="area.key" #[area.key]="{ row }">
			<span
				v-if="getRoleAreaAccess(row.capabilities, area.prefixes)"
				class="text-base"
				:class="
					getRoleAreaAccess(row.capabilities, area.prefixes) === 'manage'
						? 'text-ink-gray-8'
						: 'text-ink-gray-6'
				"
			>
				{{ ACCESS_LABELS[getRoleAreaAccess(row.capabilities, area.prefixes)!] }}
			</span>
			<span
				v-else
				class="text-base text-ink-gray-4"
				:aria-label="__('No access')"
			>
				–
			</span>
		</template>

		<template #members="{ row }">
			<span v-if="!roleMembers(row).length" class="text-base text-ink-gray-6">
				{{ __('Nobody yet') }}
			</span>
			<div v-else class="flex items-center">
				<Avatar
					v-for="member in roleMembers(row).slice(0, 5)"
					:key="member.user"
					:label="member.full_name"
					:theme="getAvatarTheme(member.user)"
					shape="circle"
					class="-ml-2 ring-2 ring-[var(--surface-base)] first:ml-0"
				/>
				<span
					v-if="roleMembers(row).length > 5"
					class="relative -ml-2 flex h-6 min-w-6 shrink-0 items-center justify-center rounded-full bg-surface-gray-2 px-1 text-xs text-ink-gray-6 ring-2 ring-[var(--surface-base)]"
				>
					+{{ roleMembers(row).length - 5 }}
				</span>
			</div>
		</template>

		<template #actions="{ row }">
			<RoleRowActions
				:role="row"
				:can-manage="canManageMembers"
				:busy="deletingName === row.name"
				@delete="onDeleteRole"
			/>
		</template>
	</ListView>

	<RoleCapabilitiesPanel
		:role="selected"
		@update:role="(v: TeamRoleRow | null) => !v && clear()"
	/>

	<RoleBuilderDialog v-model:open="newRoleDialog" @created="reload" />
</template>
