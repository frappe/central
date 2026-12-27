<script setup lang="ts">
import { Alert, Button, Dialog, FormControl } from 'frappe-ui'
import { computed, ref, watch } from 'vue'
import { useLatestFailure } from '@/composables/useLatestFailure'
import { sshKeysProblem } from '@/lib/sshKeys'
import { __ } from '@/lib/translate'
import type { TeamSSHKey } from '@/types/sshKeys'

interface Props {
	modelValue: boolean
	keyToRotate?: TeamSSHKey | null
	save: (title: string, publicKey: string) => Promise<TeamSSHKey | void>
}

const props = defineProps<Props>()
const emit = defineEmits<{
	'update:modelValue': [value: boolean]
	saved: [key: TeamSSHKey | null]
}>()

const open = computed({
	get: () => props.modelValue,
	set: (value: boolean) => emit('update:modelValue', value),
})
const title = ref('')
const publicKey = ref('')
const busy = ref(false)
const { message: error, run } = useLatestFailure(
	"The SSH key couldn't be saved.",
	[open, title, publicKey],
)
const problem = computed(() => sshKeysProblem(publicKey.value))

watch(open, (value) => {
	if (!value) return
	title.value = props.keyToRotate?.title ?? ''
	publicKey.value = ''
})

async function submit() {
	if (
		busy.value ||
		!title.value.trim() ||
		!publicKey.value.trim() ||
		problem.value
	)
		return
	busy.value = true
	let key: TeamSSHKey | null = null
	const saved = await run(async () => {
		key = (await props.save(title.value.trim(), publicKey.value.trim())) ?? null
	})
	busy.value = false
	if (!saved) return

	emit('saved', key)
	open.value = false
}

const saveSshKeyErrorTitle = __("Couldn't save the SSH key")
</script>

<template>
	<Dialog
		v-model="open"
		:title="keyToRotate ? __('Rotate SSH key') : __('Add SSH key')"
		size="lg"
	>
		<div class="flex flex-col gap-5">
			<p class="text-p-sm text-ink-gray-6">
				{{ keyToRotate
					? __('The new public key will replace this key on servers that selected it.')
					: __('Save a public key for your team. It is selected here when you save it.') }}
			</p>
			<Alert
				v-if="error"
				theme="red"
				:title="saveSshKeyErrorTitle"
				:description="error"
			/>
			<FormControl
				v-if="!keyToRotate"
				autofocus
				v-model="title"
				:label="__('Name')"
				:placeholder="__('Work laptop')"
			/>
			<FormControl
				v-model="publicKey"
				:autofocus="!!keyToRotate"
				type="textarea"
				:label="__('SSH public key')"
				:placeholder="__('ssh-ed25519 AAAA…')"
				:aria-invalid="!!problem"
			/>
			<p v-if="problem" class="text-p-sm text-ink-red-6">{{ problem }}</p>
			<p v-else class="text-p-sm text-ink-gray-5">
				{{ __('Paste one line from a .pub file. Private keys are never needed.') }}
			</p>
			<div class="flex justify-end gap-2">
				<Button :label="__('Cancel')" :disabled="busy" @click="open = false" />
				<Button
					:label="keyToRotate ? __('Rotate key') : __('Add key')"
					variant="solid"
					:loading="busy"
					:disabled="!title.trim() || !publicKey.trim() || !!problem"
					@click="submit"
				/>
			</div>
		</div>
	</Dialog>
</template>
