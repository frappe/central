<script setup lang="ts">
import { Button, TabButtons } from 'frappe-ui'
import { ref } from 'vue'
import TeamActivity from '@/components/activity/TeamActivity.vue'
import MembersPanel from '@/components/team/MembersPanel.vue'
import RolesPanel from '@/components/team/RolesPanel.vue'
import TeamHeader from '@/components/team/TeamHeader.vue'
import { useCapabilities } from '@/composables/useCapabilities'
import { openSettings } from '@/composables/useSettings'
import { __ } from '@/lib/translate'

// Members, roles and activity share one header, so they are tabs on one page.
// Team settings (logo, rename, delete) open from the pencil.
const { canEditTeam, canDeleteTeam } = useCapabilities()

const tab = ref('team')
const tabs = [
	{ label: 'Team', value: 'team' },
	{ label: 'Roles', value: 'roles' },
	{ label: 'Activity', value: 'activity' },
]
</script>

<template>
	<Teleport defer to="#header-actions">
		<Button
			v-if="canEditTeam || canDeleteTeam"
			variant="ghost"
			icon="lucide-settings"
			:label="__('Team settings')"
			:tooltip="__('Team settings')"
			@click="openSettings('team')"
		/>
	</Teleport>

	<div class="relative flex h-full min-h-0">
		<TeamActivity v-if="tab === 'activity'" class="min-w-0">
			<template #controls>
				<TabButtons :options="tabs" v-model="tab" aria-label="Team sections" />
			</template>
		</TeamActivity>

		<div v-else class="flex min-h-0 min-w-0 flex-1 flex-col p-3 md:p-4">
			<TeamHeader v-if="tab === 'team'" class="mb-4 shrink-0" />

			<div class="flex min-h-0 flex-1 flex-col">
				<MembersPanel v-if="tab === 'team'">
					<template #controls-start>
						<TabButtons
							:options="tabs"
							v-model="tab"
							aria-label="Team sections"
						/>
					</template>
				</MembersPanel>
				<RolesPanel v-else-if="tab === 'roles'">
					<template #controls-start>
						<TabButtons
							:options="tabs"
							v-model="tab"
							aria-label="Team sections"
						/>
					</template>
				</RolesPanel>
			</div>
		</div>

		<div id="team-page-aside" class="contents" />
	</div>
</template>
