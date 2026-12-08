<script setup lang="ts">
import { computed } from 'vue'
import { API } from '@/api/methods'
import BucketFiles from '@/components/addons/storage/BucketFiles.vue'
import { __ } from '@/lib/translate'
import type { BucketSource } from '@/types/storage'

interface Props {
	resourceId: string
	canManage: boolean
}

const props = defineProps<Props>()

const source = computed<BucketSource>(() => ({
	params: { resource_id: props.resourceId },
	list: API.listServerBackups,
	downloadUrl: API.serverBackupUrl,
	remove: API.deleteServerBackups,
}))

const intro = __(
	"Each site's backups are under sites/<site>/backups, by date and time. Download a database and its files to restore the site on another server.",
)

const emptyState = {
	title: __('No backups'),
	description: __(
		"This server's sites had no offsite backups when it was terminated.",
	),
}

const missingState = {
	title: __('No offsite backups'),
	description: __(
		"This server's plan didn't include backup storage, so its sites kept no offsite backups.",
	),
}
</script>

<template>
	<div class="flex flex-col gap-4">
		<p class="text-p-base text-ink-gray-6">{{ intro }}</p>

		<BucketFiles
			:source="source"
			:can-manage="canManage"
			:empty-state="emptyState"
			:missing-state="missingState"
		/>
	</div>
</template>
