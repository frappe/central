<script setup lang="ts">
import { Alert, Button, LoadingIndicator } from 'frappe-ui'
import { computed, onBeforeUnmount, watch } from 'vue'
import { useRouter } from 'vue-router'
import ConfirmDialog from '@/components/common/ConfirmDialog.vue'
import ContactSupportLink from '@/components/common/ContactSupportLink.vue'
import TranslatedText from '@/components/common/TranslatedText.vue'
import { useSession } from '@/composables/useSession'
import { settingsOpen } from '@/composables/useSettings'
import {
	type ArchiveCheck,
	useTeamArchiveChecks,
} from '@/composables/useTeamArchiveChecks'
import { CHECK_COPY, describeCheck } from '@/lib/archiveChecks'
import { money } from '@/lib/format'
import { __ } from '@/lib/translate'

interface ArchiveTeamDialogProps {
	/** The team to archive; null closes the dialog. */
	target: string | null
	archiving: boolean
	error: string
}

const props = defineProps<ArchiveTeamDialogProps>()
const emit = defineEmits<{
	'update:target': [value: string | null]
	archive: []
}>()

const router = useRouter()
const { activeTeamLabel } = useSession()
const {
	checks,
	creditBalances,
	loading,
	error: checksError,
	isClear,
	reload,
} = useTeamArchiveChecks()

const creditText = computed(() =>
	creditBalances.value
		.map((credit) => money(credit.balance, credit.currency))
		.join(' and '),
)

const target = computed({
	get: () => props.target,
	set: (value: string | null) => emit('update:target', value),
})

let pendingRoute: string | undefined

function openFix(check: ArchiveCheck): void {
	pendingRoute = CHECK_COPY[check.key].route
	target.value = null
}

/** Close settings only after this dialog has left, or its overlay stays behind. */
function onAfterLeave(): void {
	if (!pendingRoute) return
	const route = pendingRoute
	pendingRoute = undefined
	settingsOpen.value = false
	router.push(route)
}

// An owner may settle an invoice in another tab; check again when they come back.
function onFocus(): void {
	if (props.target) reload()
}

watch(
	() => props.target,
	(team) => {
		if (team) reload()
	},
)
window.addEventListener('focus', onFocus)
onBeforeUnmount(() => window.removeEventListener('focus', onFocus))

const archiveCheckErrorTitle = __("Couldn't check if the team can be archived")
</script>

<template>
	<ConfirmDialog
		v-model:target="target"
		:title="__('Archive team')"
		:confirm-label="__('Archive team')"
		theme="red"
		size="md"
		:loading="archiving"
		:error="error"
		:disabled="!isClear"
		:confirm-text="isClear ? activeTeamLabel : undefined"
		@confirm="emit('archive')"
		@after-leave="onAfterLeave"
	>
		<div class="space-y-4">
			<p class="text-p-base text-ink-gray-7">
				<TranslatedText
					:text="__('Every member of {0} loses access. Invoices and records are kept. To use the team again, {1}.')"
				>
					<template #0>
						<span class="text-p-base-semibold text-ink-gray-9"
							>{{ activeTeamLabel }}</span
						>
					</template>
					<template #1>
						<ContactSupportLink :context="{ Team: activeTeamLabel }" />
					</template>
				</TranslatedText>
			</p>

			<div
				v-if="loading && !checks.length"
				class="flex items-center gap-2 text-p-sm text-ink-gray-5"
			>
				<LoadingIndicator class="size-4" />
				{{ __('Checking the team…') }}
			</div>
			<Alert
				v-else-if="checksError"
				theme="red"
				:title="archiveCheckErrorTitle"
				:description="checksError"
			>
				<template #actions>
					<Button :label="__('Try again')" @click="reload" />
				</template>
			</Alert>
			<ul
				v-else
				class="divide-y divide-outline-gray-1 rounded-6 border border-outline-gray-2"
				:aria-label="__('Before you archive')"
			>
				<li
					v-for="check in checks"
					:key="check.key"
					class="flex items-center gap-3 px-3 py-2.5"
				>
					<span
						aria-hidden="true"
						class="size-4 shrink-0"
						:class="
							check.passed
								? 'lucide-circle-check text-ink-green-6'
								: 'lucide-circle-alert text-ink-red-6'
						"
					/>
					<span class="min-w-0 flex-1 text-p-sm text-ink-gray-8">
						<span class="sr-only"
							>{{ check.passed ? __('Done:') : __('To do:') }}</span
						>
						{{ describeCheck(check) }}
					</span>
					<Button
						v-if="!check.passed"
						size="sm"
						:label="CHECK_COPY[check.key].action"
						@click="openFix(check)"
					/>
				</li>
			</ul>

			<Alert
				v-if="creditText"
				theme="amber"
				:title="__('The team has {0} of credit. Archiving forfeits it.', [creditText])"
			/>
		</div>
	</ConfirmDialog>
</template>
