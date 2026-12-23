import { onUnmounted, type Ref, ref, watch } from 'vue'
import { API } from '@/api/methods'
import {
	frappeErrorMessage,
	getFrappe,
	methodUrl,
	postFrappe,
} from '@/lib/auth'
import type {
	TrialBackup,
	TrialBackupFile,
	TrialBackupStatus,
} from '@/types/api'

/** Where the backup is: not asked for, being taken on the server, or ready to download. */
export type TrialBackupStep = 'idle' | 'preparing' | 'ready'

const POLL_MS = 5000
// A sleeping server wakes first, then the backup runs. After this, the customer tries again.
const MAXIMUM_ATTEMPTS = 120
// The server's clock can differ a little from the browser's.
const CLOCK_SKEW_MS = 2 * 60 * 1000

/** A backup of the ended trial's `site`, taken on request, and the links to download its files. */
export function useTrialBackup(site: Readonly<Ref<string | null>>) {
	const backup = ref<TrialBackup | null>(null)
	const step = ref<TrialBackupStep>('idle')
	const error = ref('')
	let timer: ReturnType<typeof setTimeout> | undefined
	// A new site or a closed dialog starts a new run. A reply to an earlier run is dropped.
	let generation = 0

	async function prepare(): Promise<void> {
		const name = site.value
		if (!name) return
		const current = ++generation
		step.value = 'preparing'
		error.value = ''
		backup.value = null
		const requestedAt = Date.now() - CLOCK_SKEW_MS
		try {
			await postFrappe(methodUrl(API.backupTrialSite), { name })
		} catch (exception) {
			if (current !== generation) return
			fail(
				frappeErrorMessage(exception, "Couldn't start the backup. Try again."),
			)
			return
		}
		if (current !== generation) return
		pollBackup(name, requestedAt, 1, current)
	}

	async function pollBackup(
		name: string,
		requestedAt: number,
		attempt: number,
		current: number,
	): Promise<void> {
		// Central answers "no backup yet" while the server wakes up, so an error is a real failure.
		let status: TrialBackupStatus
		try {
			status = await getFrappe<TrialBackupStatus>(
				methodUrl(API.getTrialSiteBackup),
				{ name },
			)
		} catch (exception) {
			if (current !== generation) return
			fail(
				frappeErrorMessage(exception, "Couldn't read the backup. Try again."),
			)
			return
		}
		if (current !== generation) return
		if (status.failed) {
			fail("The backup couldn't be taken. Try again in a few minutes.")
			return
		}
		const latest = status.backup
		if (latest && Date.parse(latest.created_at) >= requestedAt) {
			backup.value = latest
			step.value = 'ready'
			return
		}
		if (attempt >= MAXIMUM_ATTEMPTS) {
			fail(
				'The backup is taking longer than expected. Try again in a few minutes.',
			)
			return
		}
		timer = setTimeout(
			() => pollBackup(name, requestedAt, attempt + 1, current),
			POLL_MS,
		)
	}

	function downloadUrl(file: TrialBackupFile): string {
		const query = new URLSearchParams({
			name: site.value ?? '',
			timestamp: backup.value?.timestamp ?? '',
			file_id: file.file_id,
		})
		return `${methodUrl(API.downloadTrialSiteBackup)}?${query}`
	}

	function fail(message: string): void {
		step.value = 'idle'
		error.value = message
	}

	// A new site, or a closed dialog, starts again from the first step.
	watch(site, () => {
		generation++
		clearTimeout(timer)
		step.value = 'idle'
		error.value = ''
		backup.value = null
	})

	onUnmounted(() => clearTimeout(timer))

	return { backup, step, error, prepare, downloadUrl }
}
