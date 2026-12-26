<script setup lang="ts">
import { Alert, Button, Dialog, TextInput } from 'frappe-ui'
import { computed, ref, watch } from 'vue'
import { getCidrError } from '@/lib/firewall'
import { __ } from '@/lib/translate'
import type { AIAllowedIp } from '@/types/ai'

interface Props {
	allowedIps: AIAllowedIp[]
	saving: boolean
	error: string
}

const props = defineProps<Props>()
const open = defineModel<boolean>('open', { default: false })
const emit = defineEmits<{ save: [allowedIps: AIAllowedIp[]]; edit: [] }>()

const rows = ref<AIAllowedIp[]>([])
// Errors wait for the first save, so a half-typed address is not marked wrong.
const showErrors = ref(false)

watch(open, (isOpen) => {
	if (!isOpen) return
	rows.value = props.allowedIps.map((row) => ({ ...row }))
	if (!rows.value.length) addRow()
	showErrors.value = false
})
// The page holds the save error, so it clears it when a row changes.
watch(
	() => JSON.stringify(rows.value),
	() => emit('edit'),
)

// A row left empty is not an entry.
const entries = computed(() =>
	rows.value
		.map((row) => ({ ip_range: row.ip_range.trim(), note: row.note.trim() }))
		.filter((row) => row.ip_range || row.note),
)
const hasChanges = computed(
	() => JSON.stringify(entries.value) !== JSON.stringify(props.allowedIps),
)

function addRow(): void {
	rows.value.push({ ip_range: '', note: '' })
}

// Checked before saving; Grove validates the complete list again.
function getRowError(row: AIAllowedIp): string {
	const isEmpty = !row.ip_range.trim() && !row.note.trim()
	return showErrors.value && !isEmpty ? getCidrError(row.ip_range) : ''
}

function save(): void {
	if (props.saving || !hasChanges.value) return
	showErrors.value = true
	if (!rows.value.some(getRowError)) emit('save', entries.value)
}
</script>

<template>
	<Dialog
		v-model="open"
		:title="__('Allowed IPs')"
		:actions="[
			{
				label: __('Save'),
				variant: 'solid',
				disabled: !hasChanges,
				loading: saving,
				onClick: save,
			},
		]"
	>
		<template #default>
			<div class="space-y-4">
				<p class="text-p-sm text-ink-gray-6">
					{{ __('Your API keys work only from these IP addresses and ranges. Requests from other addresses get a 403 error. Add the public address of every server that uses a key. With no entries, keys work from any address.') }}
				</p>

				<Alert
					v-if="error"
					theme="red"
					:title="__('Couldn\'t save the allowed IPs')"
					:description="error"
				/>

				<div class="space-y-2">
					<div v-for="(row, index) in rows" :key="index" class="space-y-1">
						<div class="flex items-center gap-2">
							<TextInput
								v-model="row.ip_range"
								class="flex-1"
								:aria-label="__('IP address or range, entry {0}', [index + 1])"
								placeholder="203.0.113.0/24"
								@keyup.enter="save"
							/>
							<TextInput
								v-model="row.note"
								class="flex-1"
								maxlength="140"
								:aria-label="__('Note, entry {0}', [index + 1])"
								:placeholder="__('Note (optional)')"
								@keyup.enter="save"
							/>
							<Button
								variant="ghost"
								icon="lucide-trash-2"
								:aria-label="__('Remove entry {0}', [index + 1])"
								@click="rows.splice(index, 1)"
							/>
						</div>
						<p
							v-if="getRowError(row)"
							class="text-p-sm text-ink-red-5"
							role="alert"
						>
							{{ getRowError(row) }}
						</p>
					</div>
					<Button
						variant="ghost"
						icon-left="lucide-plus"
						:label="__('Add address')"
						@click="addRow"
					/>
				</div>
			</div>
		</template>
	</Dialog>
</template>
