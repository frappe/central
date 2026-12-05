<script setup lang="ts">
import { Button, ErrorMessage, Switch, TextInput } from 'frappe-ui'
import { ref, watch } from 'vue'
import ConfirmDialog from '@/components/common/ConfirmDialog.vue'
import SettingsSection from '@/components/common/SettingsSection.vue'
import type { MailDomainChanges } from '@/composables/useMailDomains'
import { getErrorMessage, reportError, successToast } from '@/lib/feedback'
import { __ } from '@/lib/translate'
import type { MailDomain } from '@/types/mail'

interface Props {
	domain: MailDomain
	canManage: boolean
	update: (changes: MailDomainChanges) => Promise<void>
	remove: () => Promise<void>
}

const props = defineProps<Props>()
const emit = defineEmits<{ deleted: [] }>()

const catchAll = ref('')
watch(
	() => props.domain.catch_all_address,
	(address) => {
		catchAll.value = address ?? ''
	},
	{ immediate: true },
)

const saving = ref(false)
const catchAllError = ref('')

const saveCatchAll = async (): Promise<void> => {
	saving.value = true
	catchAllError.value = ''
	try {
		// An empty address clears it, so mail for an unknown address is refused again.
		await props.update({ catch_all_address: catchAll.value.trim() })
		successToast(__('Catch-all address saved'))
	} catch (e) {
		catchAllError.value = getErrorMessage(e, __('Try again in a moment.'))
	} finally {
		saving.value = false
	}
}

const change = async (
	changes: MailDomainChanges,
	title: string,
): Promise<void> => {
	saving.value = true
	try {
		await props.update(changes)
	} catch (e) {
		reportError(e, { title })
	} finally {
		saving.value = false
	}
}

const disableTarget = ref<MailDomain | null>(null)
const deleteTarget = ref<MailDomain | null>(null)
const busy = ref(false)
const actionError = ref('')

const disable = async (): Promise<void> => {
	busy.value = true
	actionError.value = ''
	try {
		await props.update({ enabled: false })
		disableTarget.value = null
	} catch (e) {
		actionError.value = getErrorMessage(
			e,
			__("The domain couldn't be disabled."),
		)
	} finally {
		busy.value = false
	}
}

const remove = async (): Promise<void> => {
	busy.value = true
	actionError.value = ''
	try {
		await props.remove()
		deleteTarget.value = null
		emit('deleted')
	} catch (e) {
		actionError.value = getErrorMessage(
			e,
			__("The domain couldn't be deleted."),
		)
	} finally {
		busy.value = false
	}
}

const plusAddressingErrorTitle = __("Couldn't change plus addressing")
const enableErrorTitle = __("Couldn't enable the domain")
</script>

<template>
	<SettingsSection
		:title="__('Catch-all address')"
		:help="__('Mail for an address that no account has')"
		:description="__('Receives mail sent to an address on this domain that no account has. Without one, that mail is refused.')"
	>
		<form
			class="flex max-w-md items-start gap-2"
			@submit.prevent="saveCatchAll"
		>
			<div class="min-w-0 flex-1">
				<TextInput
					v-model="catchAll"
					type="email"
					:aria-label="__('Catch-all address')"
					:placeholder="__('No catch-all address')"
					autocomplete="off"
					:disabled="!canManage || saving"
				/>
				<ErrorMessage
					v-if="catchAllError"
					class="mt-2"
					:message="catchAllError"
				/>
			</div>
			<Button
				v-if="canManage"
				type="submit"
				:label="__('Save')"
				:loading="saving"
				:disabled="catchAll.trim() === (domain.catch_all_address ?? '')"
			/>
		</form>
	</SettingsSection>

	<SettingsSection
		:title="__('Plus addressing')"
		:description="__('Delivers mail for jane+shop@{0} to jane@{0}.', [domain.domain])"
	>
		<template #actions>
			<Switch
				:model-value="domain.sub_addressing"
				:disabled="!canManage || saving"
				@update:model-value="change({ sub_addressing: !domain.sub_addressing }, plusAddressingErrorTitle)"
			>
				<template #label>
					<span class="sr-only">{{ __('Plus addressing') }}</span>
				</template>
			</Switch>
		</template>
	</SettingsSection>

	<template v-if="canManage">
		<SettingsSection
			v-if="domain.enabled"
			:title="__('Disable domain')"
			:description="__('A disabled domain does not take mail. Its accounts and their mail are kept.')"
		>
			<template #actions>
				<Button :label="__('Disable domain')" @click="disableTarget = domain" />
			</template>
		</SettingsSection>

		<SettingsSection
			v-else
			:title="__('Enable domain')"
			:description="__('The domain takes mail again once its DNS records are checked.')"
		>
			<template #actions>
				<Button
					:label="__('Enable domain')"
					:loading="saving"
					@click="change({ enabled: true }, enableErrorTitle)"
				/>
			</template>
		</SettingsSection>

		<SettingsSection
			:title="__('Delete domain')"
			:description="__('Permanently deletes the domain. Delete its accounts first.')"
		>
			<template #actions>
				<Button
					theme="red"
					:label="__('Delete domain')"
					@click="deleteTarget = domain"
				/>
			</template>
		</SettingsSection>
	</template>

	<ConfirmDialog
		v-model:target="disableTarget"
		:title="__('Disable domain')"
		:confirm-label="__('Disable domain')"
		size="md"
		:loading="busy"
		:error="actionError"
		@confirm="disable"
		@after-leave="actionError = ''"
	>
		<p class="text-p-base text-ink-gray-7">
			{{ __('Disable {0}? It stops taking mail at once. When you enable it again, its DNS records must be checked again.', [domain.domain]) }}
		</p>
	</ConfirmDialog>

	<ConfirmDialog
		v-model:target="deleteTarget"
		:title="__('Delete domain')"
		:confirm-label="__('Delete domain')"
		theme="red"
		size="md"
		:confirm-text="domain.domain"
		:loading="busy"
		:error="actionError"
		@confirm="remove"
		@after-leave="actionError = ''"
	>
		<p class="text-p-base text-ink-gray-7">
			{{ __('Delete {0}? A domain that still has an account can\'t be deleted.', [domain.domain]) }}
		</p>
	</ConfirmDialog>
</template>
