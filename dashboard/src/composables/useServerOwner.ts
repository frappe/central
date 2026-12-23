import { useCall } from 'frappe-ui'
import { computed, type Ref, watch } from 'vue'
import { API, method } from '@/api/methods'
import type { ServerOwner } from '@/types/servers'

/** Only an operator gets an answer so a refused call leaves `owner` empty. */
export function useServerOwner(
	resourceId: Ref<string>,
	isMissing: Ref<boolean>,
) {
	const ownerCall = useCall<ServerOwner, { resource_id: string }>({
		url: method(API.getServerOwner),
		method: 'GET',
		immediate: false,
	})

	watch(
		[resourceId, isMissing],
		([id, missing]) => {
			ownerCall.reset()
			// A refused call is expected for a non-operator and leaves `owner` empty.
			if (missing) ownerCall.submit({ resource_id: id }).catch(() => {})
		},
		{ immediate: true },
	)

	return {
		owner: computed(() => (ownerCall.error ? null : (ownerCall.data ?? null))),
	}
}
