<script setup lang="ts">
import { Alert, Button, SettingsRow, Switch, TextInput } from 'frappe-ui'
import { computed, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import CopyableValue from '@/components/common/CopyableValue.vue'
import ImageUpload from '@/components/common/ImageUpload.vue'
import ArchiveTeamDialog from '@/components/team/ArchiveTeamDialog.vue'
import { useCapabilities } from '@/composables/useCapabilities'
import { useSession } from '@/composables/useSession'
import { settingsOpen } from '@/composables/useSettings'
import { useTeamSettings } from '@/composables/useTeamSettings'
import { __ } from '@/lib/translate'

const router = useRouter()
const { activeTeam, activeTeamLabel, activeTeamLogo, isTeamInAppBillingOn } =
	useSession()
const {
	saving,
	error,
	clearError,
	rename,
	setLogo,
	setInAppBilling,
	archiveTeam,
} = useTeamSettings()

const { canEditTeam, canDeleteTeam, canManageBilling } = useCapabilities()

const name = ref(activeTeamLabel.value)
watch(activeTeamLabel, (label) => {
	name.value = label
})
const changed = computed(
	() => !!name.value.trim() && name.value.trim() !== activeTeamLabel.value,
)

async function onSave(): Promise<void> {
	if (!changed.value) return
	await rename(name.value.trim())
}
watch(name, clearError)

const archiveTarget = ref<string | null>(null)
watch(archiveTarget, clearError)

async function onArchive(): Promise<void> {
	if (await archiveTeam()) {
		archiveTarget.value = null
		settingsOpen.value = false
		router.push('/servers')
	}
}

const updateTeamErrorTitle = __("Couldn't update the team")
</script>

<template>
	<div class="mt-6">
		<div class="space-y-6">
			<Alert
				v-if="error && !archiveTarget"
				theme="red"
				:title="updateTeamErrorTitle"
				:description="error"
			/>
			<ImageUpload
				v-if="activeTeam"
				:label="__('Logo')"
				:name="name.trim() || activeTeamLabel"
				:image="activeTeamLogo"
				:attach-to="{
					doctype: 'Team',
					docname: activeTeam,
					fieldname: 'team_logo',
				}"
				shape="square"
				:busy="saving"
				:read-only="!canEditTeam"
				@change="setLogo"
			>
				<div class="min-w-0">
					<p class="truncate text-base font-medium text-ink-gray-9">
						{{ activeTeamLabel }}
					</p>
					<CopyableValue :value="activeTeam" :label="__('Team ID')" />
				</div>
			</ImageUpload>

			<div class="flex items-end gap-2">
				<TextInput
					v-model="name"
					v-focus="canEditTeam"
					:label="__('Team name')"
					class="flex-1"
					:disabled="!canEditTeam"
					@keydown.enter="onSave"
				/>
				<Button
					v-if="canEditTeam && changed"
					variant="solid"
					:label="__('Save')"
					:loading="saving"
					@click="onSave"
				/>
			</div>
			<p v-if="!canEditTeam" class="text-p-sm text-ink-gray-5">
				{{ __('Editing the team requires the Admin or Owner role.') }}
			</p>
		</div>

		<div
			v-if="canManageBilling && isTeamInAppBillingOn !== null"
			class="mt-8 border-t border-outline-gray-1"
		>
			<SettingsRow
				:title="__('In-app cloud billing')"
				:description="__('Let System Managers on your sites change this team\'s billing.')"
			>
				<Switch
					:model-value="isTeamInAppBillingOn"
					:disabled="saving"
					@update:model-value="setInAppBilling"
				>
					<template #label>
						<span class="sr-only">{{ __('In-app cloud billing') }}</span>
					</template>
				</Switch>
			</SettingsRow>
		</div>

		<div v-if="canDeleteTeam" class="mt-8 border-t border-outline-gray-1">
			<SettingsRow
				:title="__('Archive team')"
				:description="__('Close this team for every member. Terminate its servers and pay its invoices first.')"
			>
				<Button
					theme="red"
					:label="__('Archive')"
					@click="archiveTarget = activeTeam"
				/>
			</SettingsRow>
		</div>

		<ArchiveTeamDialog
			v-model:target="archiveTarget"
			:archiving="saving"
			:error="error"
			@archive="onArchive"
		/>
	</div>
</template>
