<script setup lang="ts">
import { Alert, Dialog, TextInput, useCall } from 'frappe-ui'
import { computed, ref, watch } from 'vue'
import { API, method } from '@/api/methods'
import { useLatestFailure } from '@/composables/useLatestFailure'
import type { VirtualMachineRow } from '@/composables/useServers'
import { useSession } from '@/composables/useSession'
import { successToast } from '@/lib/feedback'
import { __ } from '@/lib/translate'

interface Props {
	server: VirtualMachineRow
}

const props = defineProps<Props>()
const open = defineModel<boolean>('open', { default: false })
const emit = defineEmits<{ renamed: [] }>()

const { activeTeam } = useSession()
const title = ref('')

const renameCall = useCall<
	{ title: string },
	{ team: string; resource_id: string; title: string }
>({
	url: method(API.renameServer),
	method: 'POST',
	immediate: false,
})

const { message: error, run } = useLatestFailure(
	"Couldn't rename the server.",
	[open, title],
)

watch(open, (isOpen) => {
	if (!isOpen) return

	title.value = props.server.title || ''
})

const canSave = computed(() => {
	const next = title.value.trim()
	return !!next && next !== props.server.title && !!activeTeam.value
})

async function save(): Promise<void> {
	if (!canSave.value || !activeTeam.value) return

	// The dialog shows a failure above the name.
	const team = activeTeam.value
	const saved = await run(() =>
		renameCall.submit({
			team,
			resource_id: props.server.resource_id,
			title: title.value.trim(),
		}),
	)
	if (!saved) return

	successToast(__('Server renamed'))
	open.value = false
	emit('renamed')
}

const renameServerErrorTitle = __("Couldn't rename the server")
</script>

<template>
	<Dialog
		v-model="open"
		:title="__('Rename server')"
		:actions="[
			{
				label: __('Save'),
				variant: 'solid',
				disabled: !canSave,
				onClick: save,
			},
		]"
	>
		<template #default>
			<div class="space-y-4">
				<Alert
					v-if="error"
					theme="red"
					:title="renameServerErrorTitle"
					:description="error"
				/>

				<TextInput
					v-model="title"
					:label="__('Name')"
					maxlength="140"
					autofocus
					@keyup.enter="save"
				/>
			</div>
		</template>
	</Dialog>
</template>
