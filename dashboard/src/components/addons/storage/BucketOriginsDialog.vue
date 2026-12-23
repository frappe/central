<script setup lang="ts">
import { Alert, Button, Dialog, Textarea } from 'frappe-ui'
import { ref, watch } from 'vue'
import { useLatestFailure } from '@/composables/useLatestFailure'
import { bucketLabel, useObjectStorage } from '@/composables/useObjectStorage'
import { __ } from '@/lib/translate'
import type { StorageBucket } from '@/types/storage'

interface Props {
	origins: string[] | undefined
}

const props = defineProps<Props>()
const bucket = defineModel<StorageBucket | null>({ required: true })

const { setOrigins } = useObjectStorage()

const text = ref('')
const saving = ref(false)

watch(bucket, (target) => {
	if (target) text.value = (props.origins ?? []).join('\n')
})
const { message: error, run } = useLatestFailure(
	"The allowed origins couldn't be saved.",
	[bucket, text],
)

const save = async (): Promise<void> => {
	if (!bucket.value || saving.value) return

	const name = bucket.value.name
	const origins = text.value
		.split('\n')
		.map((line) => line.trim())
		.filter(Boolean)
	saving.value = true
	const saved = await run(() => setOrigins(name, origins))
	saving.value = false
	if (saved) bucket.value = null
}

const saveErrorTitle = __("Couldn't update the allowed origins")
</script>

<template>
	<Dialog
		:model-value="!!bucket"
		:title="bucket ? __('Allowed origins for {0}', [bucketLabel(bucket)]) : ''"
		size="md"
		@update:model-value="(open: boolean) => !open && (bucket = null)"
	>
		<Alert
			v-if="error"
			class="mb-4"
			theme="red"
			:title="saveErrorTitle"
			:description="error"
		/>

		<Textarea
			v-model="text"
			autofocus
			:rows="5"
			:label="__('Origins')"
			:placeholder="__('https://files.example.com')"
			:description="
				__(
					'One per line, as scheme://host or scheme://host:port, without a path. Leave it empty to allow none.',
				)
			"
		/>

		<div class="mt-6 flex justify-end gap-2">
			<Button :label="__('Cancel')" @click="bucket = null" />
			<Button
				variant="solid"
				:label="__('Save origins')"
				:loading="saving"
				@click="save"
			/>
		</div>
	</Dialog>
</template>
