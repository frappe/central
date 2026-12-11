<script setup lang="ts">
import { Badge, Button } from 'frappe-ui'
import { ref } from 'vue'
import ConfirmDialog from '@/components/common/ConfirmDialog.vue'
import SettingsSection from '@/components/common/SettingsSection.vue'
import AddAliasDialog from '@/components/services/mail/AddAliasDialog.vue'
import { getErrorMessage } from '@/lib/feedback'
import { __ } from '@/lib/translate'
import type { MailAccount } from '@/types/mail'

interface Props {
	account: MailAccount
	/** The domains an alias can be on. */
	domains: string[]
	canManage: boolean
	add: (alias: string) => Promise<void>
	remove: (alias: string) => Promise<void>
}

const props = defineProps<Props>()

const adding = ref(false)

const removeTarget = ref<string | null>(null)
const busy = ref(false)
const actionError = ref('')

const remove = async (alias: string): Promise<void> => {
	busy.value = true
	actionError.value = ''
	try {
		await props.remove(alias)
		removeTarget.value = null
	} catch (e) {
		actionError.value = getErrorMessage(e, __("It couldn't be removed."))
	} finally {
		busy.value = false
	}
}
</script>

<template>
	<SettingsSection
		:title="__('Aliases')"
		:description="__('An alias is one more address for this account. Mail that is sent to an alias arrives in this mailbox.')"
	>
		<template v-if="canManage" #actions>
			<Button
				icon-left="lucide-plus"
				:label="__('Add alias')"
				@click="adding = true"
			/>
		</template>

		<p
			v-if="!account.aliases.length"
			class="rounded-5 border border-dashed border-outline-gray-2 px-4 py-3 text-p-sm text-ink-gray-6"
		>
			{{ __('No aliases yet. Add one to receive mail at another address.') }}
		</p>

		<ul
			v-else
			class="divide-y divide-outline-gray-1 border-t border-outline-gray-1"
		>
			<li
				v-for="alias in account.aliases"
				:key="alias.email"
				class="flex items-center justify-between gap-3 py-1.5"
			>
				<span class="flex min-w-0 items-center gap-2">
					<span class="truncate text-base-medium text-ink-gray-9">
						{{ alias.email }}
					</span>
					<Badge v-if="!alias.enabled" theme="gray" :label="__('Off')" />
				</span>

				<!-- A label prop would replace the accessible name that names the alias. -->
				<Button
					v-if="canManage"
					variant="ghost"
					:aria-label="__('Remove {0}', [alias.email])"
					@click="removeTarget = alias.email"
				>
					{{ __('Remove') }}
				</Button>
			</li>
		</ul>
	</SettingsSection>

	<AddAliasDialog v-model="adding" :domains="domains" :add="add" />

	<ConfirmDialog
		v-model:target="removeTarget"
		:title="__('Remove alias')"
		:confirm-label="__('Remove')"
		theme="red"
		size="md"
		:loading="busy"
		:error="actionError"
		@confirm="remove"
		@after-leave="actionError = ''"
	>
		<p v-if="removeTarget" class="text-p-base text-ink-gray-7">
			{{ __('Remove {0}? Mail that is sent to it no longer arrives in {1}.', [removeTarget, account.email]) }}
		</p>
	</ConfirmDialog>
</template>
