<script setup lang="ts">
import { Alert, Button, MultiSelect } from 'frappe-ui'
import { computed, ref } from 'vue'
import SSHKeyDialog from '@/components/servers/SSHKeyDialog.vue'
import { useCapabilities } from '@/composables/useCapabilities'
import { useTeamSSHKeys } from '@/composables/useTeamSSHKeys'
import type { TeamSSHKey } from '@/types/sshKeys'

interface Props {
	modelValue: string[]
	lockKeysYouCannotChange?: boolean
}

const props = withDefaults(defineProps<Props>(), {
	lockKeysYouCannotChange: false,
})
const emit = defineEmits<{ 'update:modelValue': [value: string[]] }>()
const { keys, loading, error, reload, create } = useTeamSSHKeys()
const { canManageSSHKeys } = useCapabilities()
const adding = ref(false)
const lockedKeys = computed(() =>
	props.lockKeysYouCannotChange
		? new Set(
				keys.value.filter((key) => !key.can_change).map((key) => key.name),
			)
		: new Set<string>(),
)
const options = computed(() =>
	keys.value.map((key) => ({
		label: key.title,
		value: key.name,
		disabled: lockedKeys.value.has(key.name),
	})),
)

function updateSelection(values: Array<string | number>) {
	const kept = props.modelValue.filter((name) => lockedKeys.value.has(name))
	emit('update:modelValue', [...new Set([...values.map(String), ...kept])])
}

function addKey(setOpen: (value: boolean) => void) {
	setOpen(false)
	adding.value = true
}

function saved(key: TeamSSHKey | null) {
	if (key && !props.modelValue.includes(key.name)) {
		emit('update:modelValue', [...props.modelValue, key.name])
	}
}
</script>

<template>
	<div class="space-y-3">
		<MultiSelect
			:model-value="modelValue"
			:options="options"
			:loading="loading"
			:disabled="!!error"
			:empty-text="keys.length ? 'No matching keys' : 'No team SSH keys yet'"
			label="SSH keys"
			placeholder="Add a key for SSH access"
			size="md"
			class="w-full"
			@update:model-value="updateSelection"
		>
			<template #footer="{ clear, selectedOptions, setOpen }">
				<div
					v-if="keys.length || canManageSSHKeys"
					class="flex items-center justify-between gap-2 border-t border-outline-gray-1 px-2 py-1.5"
				>
					<Button
						v-if="selectedOptions.length"
						variant="ghost"
						size="sm"
						label="Clear all"
						@click="clear"
					/>
					<Button
						v-if="canManageSSHKeys"
						variant="ghost"
						size="sm"
						icon-left="lucide-plus"
						label="Add SSH key"
						class="ml-auto"
						@click="addKey(setOpen)"
					/>
				</div>
			</template>
		</MultiSelect>
		<Alert
			v-if="error"
			theme="red"
			title="Couldn't load SSH keys"
			:description="error"
			:primary-action="{ label: 'Retry', onClick: reload }"
		/>
		<SSHKeyDialog v-model="adding" :save="create" @saved="saved" />
	</div>
</template>
