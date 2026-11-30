<script setup lang="ts">
import { Alert, Button, SettingsRow, Skeleton, Switch } from 'frappe-ui'
import { computed, ref } from 'vue'
import AffiliateLinkBox from '@/components/affiliate/AffiliateLinkBox.vue'
import ConfirmDialog from '@/components/common/ConfirmDialog.vue'
import EmptyState from '@/components/common/EmptyState.vue'
import { useAffiliate } from '@/composables/useAffiliate'
import { closeSettings } from '@/composables/useSettings'
import { getErrorMessage, successToast } from '@/lib/feedback'
import { __ } from '@/lib/translate'
import { router } from '@/router'

const {
	affiliate,
	cookieDays,
	isJoined,
	isPausedByFrappe,
	loading,
	error,
	saving,
	reload,
	setJoined,
} = useAffiliate()

const saveError = ref('')
// Leaving asks first. The switch stays on until the person confirms.
const confirmingLeave = ref<true | null>(null)
const leaveError = ref('')

const howItWorks = computed(() => [
	{ icon: 'lucide-link', title: __('One link for every Frappe product') },
	{
		icon: 'lucide-chart-column-increasing',
		title: __('Signups and paying customers for each campaign'),
	},
	{
		icon: 'lucide-clock',
		title: __('Signups within {0} days of a click count toward your total', [
			cookieDays.value,
		]),
	},
])

async function toggle(joined: boolean): Promise<void> {
	saveError.value = ''
	if (!joined) {
		leaveError.value = ''
		confirmingLeave.value = true
		return
	}

	try {
		await setJoined(true)
		successToast(__('You are now an affiliate.'))
	} catch (failure) {
		saveError.value = getErrorMessage(
			failure,
			__("You couldn't join the affiliate program. Try again."),
		)
	}
}

async function leave(): Promise<void> {
	try {
		await setJoined(false)
		confirmingLeave.value = null
	} catch (failure) {
		// The dialog stays open, with the reason inside it.
		leaveError.value = getErrorMessage(
			failure,
			__("You couldn't leave the affiliate program. Try again."),
		)
	}
}

function openAffiliatePage(): void {
	closeSettings()
	router.push('/affiliate')
}
</script>

<template>
	<div class="mt-6">
		<EmptyState
			v-if="error && cookieDays === null"
			icon="lucide-cloud-off"
			:title="__('The affiliate program couldn\'t load')"
			:description="getErrorMessage(error, __('Try again in a moment.'))"
		>
			<template #action>
				<Button :label="__('Retry')" @click="reload" />
			</template>
		</EmptyState>

		<div v-else-if="cookieDays === null" class="space-y-2" aria-busy="true">
			<Skeleton v-for="row in 3" :key="row" class="h-14 rounded-6" />
		</div>

		<template v-else>
			<Alert
				v-if="saveError"
				class="mb-4"
				theme="red"
				:title="__('Affiliate program not changed')"
				:description="saveError"
			/>

			<SettingsRow
				class="!py-0"
				:title="__('Join the affiliate program')"
				:description="
					__(
						'Get your link right away. Affiliate appears in your sidebar while you are a member.',
					)
				"
			>
				<Switch
					:model-value="isJoined"
					:disabled="saving || loading || isPausedByFrappe"
					@update:model-value="toggle"
				/>
			</SettingsRow>

			<Alert
				v-if="isPausedByFrappe"
				class="mt-4"
				theme="amber"
				:title="__('Frappe paused your affiliate link')"
				:description="__('Contact support to turn it on again.')"
			/>

			<div v-if="isJoined && affiliate" class="mt-8">
				<AffiliateLinkBox :link="affiliate.link" :label="__('Your link')" />

				<Button
					class="mt-4"
					variant="solid"
					icon-right="lucide-arrow-right"
					:label="__('Make links and see performance')"
					@click="openAffiliatePage"
				/>
			</div>

			<section v-else class="mt-8" aria-labelledby="affiliate-how-it-works">
				<h3 id="affiliate-how-it-works" class="text-base text-ink-gray-5">
					{{ __('How it works') }}
				</h3>
				<ul class="mt-3 space-y-3">
					<li
						v-for="point in howItWorks"
						:key="point.icon"
						class="flex items-center gap-3 text-base text-ink-gray-7"
					>
						<span
							:class="[point.icon, 'size-4 shrink-0 text-ink-gray-5']"
							aria-hidden="true"
						/>
						{{ point.title }}
					</li>
				</ul>
			</section>
		</template>

		<ConfirmDialog
			v-model:target="confirmingLeave"
			:title="__('Leave the affiliate program?')"
			:message="
				__(
					'Your links stop counting new signups. The signups you already brought stay counted, and you can join again.',
				)
			"
			:confirm-label="__('Leave')"
			size="md"
			:loading="saving"
			:error="leaveError"
			@confirm="leave"
		/>
	</div>
</template>
