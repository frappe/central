<script setup lang="ts">
import { Alert, Dialog, useCall } from 'frappe-ui'
import { computed, ref, watch } from 'vue'
import { API, method } from '@/api/methods'
import SSHKeysField from '@/components/servers/SSHKeysField.vue'
import { useLatestFailure } from '@/composables/useLatestFailure'
import { useSession } from '@/composables/useSession'
import { __ } from '@/lib/translate'
import type { ServerSSHKey } from '@/types/servers'

interface Props {
	resourceId: string
	keys: ServerSSHKey[]
}

const props = defineProps<Props>()
const open = defineModel<boolean>('open', { default: false })
const emit = defineEmits<{ saved: [] }>()

const { activeTeam } = useSession()
const selected = ref<string[]>([])

const keysCall = useCall<
	null,
	{ team: string; resource_id: string; ssh_keys: string[] }
>({
	url: method(API.setServerSSHKeys),
	method: 'POST',
	immediate: false,
})

const { message: error, run } = useLatestFailure(
	"Couldn't change the SSH keys.",
	[open, () => selected.value.join()],
)

watch(open, (isOpen) => {
	if (!isOpen) return

	selected.value = props.keys.map((key) => key.name)
})

const isChanged = computed(
	() => selected.value.join() !== props.keys.map((key) => key.name).join(),
)

async function save(): Promise<void> {
	if (!isChanged.value || !activeTeam.value) return

	// The dialog shows a failure above the keys.
	const team = activeTeam.value
	const saved = await run(() =>
		keysCall.submit({
			team,
			resource_id: props.resourceId,
			ssh_keys: selected.value,
		}),
	)
	if (!saved) return

	open.value = false
	emit('saved')
}

const updateSshKeysErrorTitle = __("Couldn't update the SSH keys")
</script>

<template>
	<Dialog
		v-model="open"
		:title="__('Edit SSH keys')"
		:actions="[
			{
				label: __('Save'),
				variant: 'solid',
				disabled: !isChanged,
				loading: keysCall.loading,
				onClick: save,
			},
		]"
	>
		<template #default>
			<div class="space-y-4">
				<Alert
					v-if="error"
					theme="red"
					:title="updateSshKeysErrorTitle"
					:description="error"
				/>

				<SSHKeysField v-model="selected" lock-keys-you-cannot-change />

				<p class="text-p-sm text-ink-gray-5">
					{{ selected.length
							? __('The change applies at the next sign-in. Open sessions stay connected.')
							: __('With no key, only the web console in Actions can sign in.') }}
				</p>
			</div>
		</template>
	</Dialog>
</template>
