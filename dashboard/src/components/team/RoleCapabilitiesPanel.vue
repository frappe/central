<script setup lang="ts">
import { ref, watch } from 'vue'
import SidePanel from '@/components/common/SidePanel.vue'
import CapabilityList from '@/components/team/CapabilityList.vue'
import { useTeamRoles } from '@/composables/useTeamRoles'
import { roleDisplay } from '@/lib/roles'
import type { TeamRoleRow } from '@/types/api'

// A role's capabilities, docked beside the page content and teleported into the
// Access page's flex row. Opened from a role row on the Roles tab, or a member's
// role badge on the Team tab.
const role = defineModel<TeamRoleRow | null>('role', { default: null })
const { capabilities } = useTeamRoles()

// The Teleport stays mounted so SidePanel can play its slide-out; `shown` holds
// the last role so the body doesn't blank halfway through that animation.
const shown = ref<TeamRoleRow | null>(null)
watch(role, (value) => {
	if (value) shown.value = value
})
</script>

<template>
	<Teleport defer to="#team-page-aside">
		<SidePanel
			:open="!!role"
			:subtitle="shown ? roleDisplay(shown).description : ''"
			@update:open="(v: boolean) => !v && (role = null)"
		>
			<template #title>
				<div v-if="shown" class="mb-1 flex items-center gap-2.5">
					<span
						class="flex size-7 shrink-0 items-center justify-center rounded-4 bg-surface-gray-2 text-ink-gray-7"
					>
						<span
							:class="roleDisplay(shown).icon"
							class="size-4"
							aria-hidden="true"
						/>
					</span>
					<span class="truncate text-lg-semibold text-ink-gray-9">
						{{ shown.role_name }}
					</span>
				</div>
			</template>

			<CapabilityList
				v-if="shown"
				:caps="shown.capabilities"
				:palette="capabilities"
			/>
		</SidePanel>
	</Teleport>
</template>
