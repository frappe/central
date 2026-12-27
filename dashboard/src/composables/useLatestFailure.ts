import { computed, shallowRef, type WatchSource, watch } from 'vue'
import { getErrorMessage } from '@/lib/feedback'

/**
 * The failure of a form's latest attempt. A change to any of `clearOn` clears it, and a
 * reply to an attempt that started before the clear is dropped, so the form shows only
 * a message about what is on screen now.
 */
export function useLatestFailure(
	fallback: string,
	clearOn: WatchSource[] = [],
) {
	const failure = shallowRef<unknown>(null)
	let generation = 0

	function clear(): void {
		generation++
		failure.value = null
	}

	/** Runs `action`. Resolves true when it succeeds, false when it fails. */
	async function run(action: () => Promise<unknown>): Promise<boolean> {
		clear()
		const current = generation
		try {
			await action()
			return true
		} catch (error) {
			if (current === generation) failure.value = error
			return false
		}
	}

	/** Shows a failure that no request produced, such as a check in the browser. */
	function fail(error: unknown): void {
		failure.value = error
	}

	if (clearOn.length) watch(clearOn, clear)

	return {
		failure,
		message: computed(() =>
			failure.value ? getErrorMessage(failure.value, fallback) : '',
		),
		clear,
		run,
		fail,
	}
}
