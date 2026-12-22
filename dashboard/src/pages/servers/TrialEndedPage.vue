<script setup lang="ts">
import { Alert, Button, LoadingIndicator } from 'frappe-ui'
import { computed, ref, watch } from 'vue'
import AuthShell from '@/components/auth/AuthShell.vue'
import ContactSupportLink from '@/components/common/ContactSupportLink.vue'
import ResizeServerDialog from '@/components/servers/ResizeServerDialog.vue'
import TrialBackupDialog from '@/components/servers/TrialBackupDialog.vue'
import { useBillingSetup } from '@/composables/useBillingSetup'
import { useCapabilities } from '@/composables/useCapabilities'
import { useServerMapData } from '@/composables/useServerMapData'
import { useServers } from '@/composables/useServers'
import { formatDate } from '@/lib/format'
import { __ } from '@/lib/translate'

const { profile, loading, hasLoadFailed, refresh } = useBillingSetup()
const { canManageBilling, canDownloadTrialData } = useCapabilities()
const { servers } = useServerMapData()
const { opening, openSite } = useServers()

const trial = computed(() => {
	const openTrial = profile.value?.open_trial
	return openTrial?.state === 'Ended' ? openTrial : null
})
const server = computed(
	() => servers.value.find((row) => row.name === trial.value?.server) ?? null,
)

const isUpgrading = ref(false)
const backupSite = ref<string | null>(null)
// The profile has no trial once it converts, so the page keeps the site to open it.
const upgradedSite = ref<string | null>(null)

// The Upgrade dialog converts the trial. When it closes, the profile says whether it did.
watch(isUpgrading, async (isOpen) => {
	if (isOpen) return
	const site = trial.value?.site ?? null
	await refresh()
	if (site && !trial.value) upgradedSite.value = site
})

const summary = computed(() => {
	const name = trial.value?.product
		? __('Your {0} site', [trial.value.product_title])
		: __('Your site')
	return trial.value?.deletes_on
		? __('{0} is closed. Its data is deleted on {1}.', [
				name,
				formatDate(trial.value.deletes_on),
			])
		: __('{0} is closed. Its data will be deleted.', [name])
})

const loadErrorTitle = __("Couldn't load your trial")
</script>

<template>
	<AuthShell>
		<div
			v-if="loading && !profile"
			class="flex justify-center py-10"
			:aria-label="__('Loading')"
		>
			<LoadingIndicator class="size-6 text-ink-gray-5" />
		</div>

		<Alert
			v-else-if="hasLoadFailed"
			theme="red"
			:title="loadErrorTitle"
			:description="__('Check your connection and try again.')"
			:primary-action="{ label: __('Try again'), onClick: refresh }"
		/>

		<template v-else-if="upgradedSite">
			<h1 class="text-2xl-semibold text-ink-gray-9">
				{{ __('Your site is open again') }}
			</h1>
			<p class="mt-2 text-p-base text-ink-gray-6">
				{{ __('Your trial is upgraded, and billing has started.') }}
			</p>
			<div class="mt-7 space-y-2">
				<Button
					class="w-full"
					variant="solid"
					:label="__('Open my site')"
					:loading="opening !== ''"
					@click="openSite(upgradedSite)"
				/>
				<Button
					class="w-full"
					:label="__('Go to Frappe Cloud')"
					:route="{ name: 'Servers' }"
				/>
			</div>
		</template>

		<template v-else-if="trial">
			<h1 class="text-2xl-semibold text-ink-gray-9">
				{{ __('Your free trial has ended') }}
			</h1>
			<p class="mt-2 text-p-base text-ink-gray-6">{{ summary }}</p>

			<div class="mt-7 space-y-3">
				<section class="rounded-8 border border-outline-gray-2 p-4">
					<h2 class="text-base-semibold text-ink-gray-9">
						{{ __('Upgrade from trial') }}
					</h2>
					<p class="mt-1 text-p-sm text-ink-gray-6">
						{{ __('Choose a plan and add a payment method. Your site opens again, exactly as you left it.') }}
					</p>
					<Button
						v-if="canManageBilling"
						class="mt-4 w-full"
						variant="solid"
						:label="__('Upgrade from trial')"
						:disabled="!server"
						@click="isUpgrading = true"
					/>
					<p v-else class="mt-3 text-p-sm text-ink-gray-5">
						{{ __("Ask your team's Owner, an Admin or a Billing member to upgrade.") }}
					</p>
				</section>

				<section class="rounded-8 border border-outline-gray-2 p-4">
					<h2 class="text-base-semibold text-ink-gray-9">
						{{ __('Download your data') }}
					</h2>
					<p class="mt-1 text-p-sm text-ink-gray-6">
						{{ __('Get its database and files, to keep or to restore somewhere else.') }}
					</p>
					<Button
						v-if="canDownloadTrialData && trial.site"
						class="mt-4 w-full"
						icon-left="lucide-download"
						:label="__('Download your data')"
						@click="backupSite = trial.site"
					/>
					<p v-else class="mt-3 text-p-sm text-ink-gray-5">
						{{ __("Only your team's Owner or an Admin can download the data.") }}
					</p>
				</section>
			</div>

			<p class="mt-6 text-center text-p-sm text-ink-gray-5">
				{{ __('Need help?') }}
				<ContactSupportLink
					:context="{ Topic: 'Free trial ended', Site: trial.site }"
				>
					{{ __('Contact support') }}
				</ContactSupportLink>
			</p>
		</template>

		<template v-else>
			<h1 class="text-2xl-semibold text-ink-gray-9">
				{{ __('No ended trial') }}
			</h1>
			<p class="mt-2 text-p-base text-ink-gray-6">
				{{ __('This team has no free trial that has ended.') }}
			</p>
			<Button
				class="mt-7 w-full"
				:label="__('Go to Frappe Cloud')"
				:route="{ name: 'Servers' }"
			/>
		</template>

		<ResizeServerDialog v-model:open="isUpgrading" :server="server" />
		<TrialBackupDialog v-model:site="backupSite" />
	</AuthShell>
</template>
