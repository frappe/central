<script setup lang="ts">
import { Alert, Button, Dialog, Spinner } from 'frappe-ui'
import { computed, toRef } from 'vue'
import { useBillingSetup } from '@/composables/useBillingSetup'
import { useTrialBackup } from '@/composables/useTrialBackup'
import { formatBytes } from '@/lib/bytes'
import { formatDate } from '@/lib/format'
import { __ } from '@/lib/translate'
import type { TrialBackupFileKind } from '@/types/api'

interface TrialBackupDialogProps {
	/** The ended trial's Site. Null closes the dialog. */
	site: string | null
}

const props = defineProps<TrialBackupDialogProps>()
const emit = defineEmits<{ 'update:site': [value: string | null] }>()

const { backup, step, error, prepare, downloadUrl } = useTrialBackup(
	toRef(props, 'site'),
)
const { profile } = useBillingSetup()
// The backup lives on the trial's server, so it goes when the server is deleted.
const deletesOn = computed(() => profile.value?.open_trial?.deletes_on ?? null)

const open = computed({
	get: () => props.site !== null,
	set: (isOpen: boolean) => {
		if (!isOpen) emit('update:site', null)
	},
})

const FILE_LABELS: Record<TrialBackupFileKind, string> = {
	database: __('Database'),
	'public-file': __('Public files'),
	'private-file': __('Private files'),
	site_config: __('Config'),
}

const keptUntil = computed(() =>
	deletesOn.value
		? __(
				'Download it before {0}. Your site and its data are deleted on that day.',
				[formatDate(deletesOn.value)],
			)
		: '',
)

const backupErrorTitle = __("Couldn't take the backup")
</script>

<template>
	<Dialog v-model:open="open" :title="__('Download your data')">
		<template #default>
			<div class="space-y-4">
				<Alert
					v-if="error"
					theme="red"
					:title="backupErrorTitle"
					:description="error"
				/>

				<template v-if="step === 'ready' && backup?.files.length">
					<p class="text-p-base text-ink-gray-7">
						{{ __('Your backup is ready. Download each file.') }}
						{{ keptUntil }}
					</p>
					<ul
						class="divide-y divide-outline-gray-1 rounded-6 border border-outline-gray-2"
					>
						<li
							v-for="file in backup.files"
							:key="file.file_id"
							class="flex items-center gap-3 px-4 py-3"
						>
							<span class="min-w-0 flex-1 text-p-base text-ink-gray-9">
								{{ FILE_LABELS[file.kind] }}
							</span>
							<span
								v-if="file.size_bytes !== null"
								class="text-p-sm tabular-nums text-ink-gray-6"
							>
								{{ formatBytes(file.size_bytes) }}
							</span>
							<Button
								:label="__('Download')"
								icon-left="lucide-download"
								:href="downloadUrl(file)"
							/>
						</li>
					</ul>
				</template>

				<p v-else-if="step === 'ready'" class="text-p-base text-ink-gray-7">
					{{ __('The backup has no files to download. Take the backup again.') }}
				</p>

				<div
					v-else-if="step === 'preparing'"
					class="flex items-start gap-3"
					aria-live="polite"
				>
					<Spinner class="mt-0.5 size-4 shrink-0 text-ink-gray-5" />
					<p class="text-p-base text-ink-gray-7">
						{{ __('Taking a backup of your site. This can take a few minutes, because the server wakes up first. Keep this page open.') }}
					</p>
				</div>

				<p v-else class="text-p-base text-ink-gray-7">
					{{ __('We take a backup of your site now: its database, its public and private files, and its config. The config holds only the encryption keys that a restore needs for saved passwords.') }}
					{{ keptUntil }}
				</p>
			</div>
		</template>

		<template v-if="step !== 'preparing'" #actions>
			<div class="flex justify-end">
				<Button
					:variant="step === 'ready' ? 'subtle' : 'solid'"
					icon-left="lucide-archive"
					:label="step === 'ready' ? __('Take a new backup') : __('Take backup')"
					@click="prepare"
				/>
			</div>
		</template>
	</Dialog>
</template>
