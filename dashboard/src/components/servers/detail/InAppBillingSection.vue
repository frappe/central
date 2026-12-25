<script setup lang="ts">
import { Skeleton, Switch } from 'frappe-ui'
import { computed } from 'vue'
import SettingsSection from '@/components/common/SettingsSection.vue'
import { useInAppBilling } from '@/composables/useInAppBilling'
import { useSession } from '@/composables/useSession'
import { openSettings } from '@/composables/useSettings'
import { successToast } from '@/lib/feedback'
import { __ } from '@/lib/translate'

interface Props {
	resourceId: string
	/** The saved setting, or null until the server details load. */
	savedValue: boolean | null
	/** Why the server details did not load. */
	loadError: string
}

const props = defineProps<Props>()
const emit = defineEmits<{ reload: [] }>()

const { isAllowed, saving, saveError, save } = useInAppBilling(
	computed(() => props.resourceId),
	computed(() => props.savedValue),
)

const { isTeamInAppBillingOn } = useSession()
const isOffForTeam = computed(() => isTeamInAppBillingOn.value === false)

const isLoadFailed = computed(
	() => isAllowed.value === null && !!props.loadError,
)

async function change(enabled: boolean): Promise<void> {
	if (!(await save(enabled))) return

	successToast(
		enabled
			? __('In-app cloud billing is on')
			: __('In-app cloud billing is off'),
	)
	emit('reload')
}
</script>

<template>
	<SettingsSection :title="__('In-app cloud billing')">
		<template #description>
			{{ __(
					'Let System Managers on this server\'s sites change your team\'s billing.',
				) }}
			<span v-if="isOffForTeam" class="mt-1 block">
				{{ __('Off for the whole team.') }}
				<button type="button" class="underline" @click="openSettings('team')">
					{{ __('Open team settings') }}
				</button>
			</span>
			<span
				v-if="isLoadFailed || saveError"
				role="alert"
				class="mt-1 block text-ink-red-5"
			>
				{{ saveError || loadError }}
				<button
					v-if="isLoadFailed"
					type="button"
					class="underline"
					@click="emit('reload')"
				>
					{{ __('Retry') }}
				</button>
			</span>
		</template>

		<template v-if="!isLoadFailed" #actions>
			<Skeleton
				v-if="isAllowed === null"
				class="h-4 w-6 shrink-0 rounded-full"
				aria-busy="true"
			/>
			<Switch
				v-else
				:model-value="isAllowed && !isOffForTeam"
				:disabled="saving || isOffForTeam"
				@update:model-value="change"
			>
				<template #label>
					<span class="sr-only">{{ __('In-app cloud billing') }}</span>
				</template>
			</Switch>
		</template>
	</SettingsSection>
</template>
