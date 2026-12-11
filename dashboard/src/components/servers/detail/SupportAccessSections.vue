<script setup lang="ts">
import { Button } from 'frappe-ui'
import { ref } from 'vue'
import ConfirmDialog from '@/components/common/ConfirmDialog.vue'
import SettingsSection from '@/components/common/SettingsSection.vue'
import type { SupportAccess } from '@/composables/useSupportAccess'
import { formatDateTime } from '@/lib/datetime'
import { getErrorMessage, successToast } from '@/lib/feedback'
import { __ } from '@/lib/translate'

interface Props {
	rows: SupportAccess[]
	revoke: (name: string) => Promise<void>
}

const props = defineProps<Props>()

const target = ref<SupportAccess | null>(null)
const revoking = ref(false)
const revokeError = ref('')

async function confirmRevoke(access: SupportAccess): Promise<void> {
	revoking.value = true
	revokeError.value = ''
	try {
		await props.revoke(access.name)
		target.value = null
		successToast(__('Support access ended'))
	} catch (failure) {
		revokeError.value = getErrorMessage(
			failure,
			"Support access couldn't be ended.",
		)
	} finally {
		revoking.value = false
	}
}
</script>

<template>
	<SettingsSection
		v-for="access in rows"
		:key="access.name"
		:title="__('Support access')"
	>
		<template #description>
			{{ __('Support can sign in to {0} until {1}, and open this server: every site on it, Pilot and a root terminal.', [
					access.site,
					formatDateTime(access.access_allowed_till),
				]) }}
		</template>
		<template v-if="access.can_revoke" #actions>
			<Button :label="__('Revoke')" @click="target = access" />
		</template>
	</SettingsSection>

	<ConfirmDialog
		v-model:target="target"
		:title="__('End support access?')"
		:message="
				target
					? __(
							'Support can no longer sign in to {0} or open its server. Ask on the ticket if they still need access.',
							[target.site],
						)
					: ''
			"
		:confirm-label="__('Revoke')"
		theme="red"
		:loading="revoking"
		:error="revokeError"
		@confirm="confirmRevoke"
		@after-leave="revokeError = ''"
	/>
</template>
