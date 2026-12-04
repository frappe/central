<script setup lang="ts">
import { Button, ErrorMessage, LoadingText, SettingsRow } from 'frappe-ui'
import { computed, ref, watch } from 'vue'
import EmptyState from '@/components/common/EmptyState.vue'
import AddPartnerDialog from '@/components/partners/AddPartnerDialog.vue'
import AnswerPartnerRequestDialog, {
	type PartnerRequestAnswer,
} from '@/components/partners/AnswerPartnerRequestDialog.vue'
import EndPartnerLinkDialog from '@/components/partners/EndPartnerLinkDialog.vue'
import PartnerAccessBilling from '@/components/partners/PartnerAccessBilling.vue'
import PartnerRequestsInbox from '@/components/partners/PartnerRequestsInbox.vue'
import PartnerSummaryCard from '@/components/partners/PartnerSummaryCard.vue'
import PayerChangeDialog, {
	type PayerChange,
} from '@/components/partners/PayerChangeDialog.vue'
import SpendingLimitDialog, {
	type SpendingLimitChange,
} from '@/components/partners/SpendingLimitDialog.vue'
import { useCapabilities } from '@/composables/useCapabilities'
import { useOnboarding } from '@/composables/useOnboarding'
import {
	setPartnerRole,
	usePartnerLinkIntent,
	usePartnerRequests,
	useTeamPartner,
} from '@/composables/usePartnerLinks'
import { useSession } from '@/composables/useSession'
import { features } from '@/lib/features'
import { getErrorMessage, successToast } from '@/lib/feedback'
import { __ } from '@/lib/translate'
import type { PartnerLink, PartnerRequest, PartnerRole } from '@/types/api'

const session = useSession()
const intent = usePartnerLinkIntent()
const { pendingSteps } = useOnboarding()
const { canManagePartners } = useCapabilities()
const { link, loading, error, reload } = useTeamPartner()
const {
	requests,
	error: requestsError,
	reload: reloadRequests,
} = usePartnerRequests(computed(() => link.value?.name ?? null))

const adding = ref(false)
const ending = ref<PartnerLink | null>(null)

// A Connect link for a team still in onboarding adds the partner there. A team that has
// finished onboarding gets the dialog here.
const isLinkWaiting = computed(() => {
	const team = session.teams.value.find(
		(option) => option.name === session.activeTeam.value,
	)
	return (
		features.partners &&
		Boolean(intent.code.value) &&
		Boolean(team) &&
		!team?.has_partner &&
		!pendingSteps.value.length
	)
})
watch(
	isLinkWaiting,
	(isWaiting) => {
		if (isWaiting) adding.value = true
	},
	{ immediate: true },
)
watch(adding, (isOpen) => {
	if (!isOpen && intent.code.value) intent.clear()
})

const payerChange = ref<PayerChange | null>(null)

const savingRole = ref(false)
const roleError = ref('')

async function changeRole(role: PartnerRole): Promise<void> {
	if (!link.value || role === link.value.role) return
	savingRole.value = true
	roleError.value = ''
	try {
		await setPartnerRole(link.value.name, role)
		await onLinkChanged()
		successToast(__('Access changed to {0}', [role]))
	} catch (failure) {
		roleError.value = getErrorMessage(failure, "We couldn't change the access.")
	} finally {
		savingRole.value = false
	}
}

function onChanged(): void {
	session.reload()
	reload()
}

const answering = ref<PartnerRequestAnswer | null>(null)
const budgetChange = ref<SpendingLimitChange | null>(null)
// Budgets are in the customer's own currency, whoever pays today.
const budgetCurrency = computed(
	() =>
		link.value?.customer_currency ?? link.value?.spending_limit_currency ?? '',
)

function answer(request: PartnerRequest, approve: boolean): void {
	if (!link.value) return
	answering.value = {
		request,
		approve,
		partnerName: link.value.partner_name,
		currency: budgetCurrency.value,
	}
}

// A change to the link's access or budget can close an open request, so both reload.
async function onLinkChanged(): Promise<void> {
	await Promise.all([reload(), reloadRequests()])
}

function setBudget(): void {
	const current = link.value
	if (!current) return
	budgetChange.value = {
		link: current.name,
		owner: 'Customer',
		limit: current.partner_budget,
		currency: budgetCurrency.value,
		title: __('Budget for {0}', [current.partner_name]),
		message: __(
			'The most {0} may add to your monthly bill, before tax. It counts only the servers they add.',
			[current.partner_name],
		),
	}
}
</script>

<template>
	<div class="h-full overflow-y-auto">
		<main class="mx-auto flex max-w-3xl flex-col gap-4 p-3 md:p-4 lg:mt-6">
			<div>
				<h1 class="text-lg-semibold text-ink-gray-9">{{ __('Partner') }}</h1>
				<p class="mt-0.5 text-p-base text-ink-gray-5">
					{{ __('The Frappe partner that works with your team.') }}
				</p>
			</div>

			<LoadingText v-if="loading && !link" :text="__('Loading partner')" />

			<div v-else-if="error" class="space-y-3">
				<ErrorMessage :message="error" />
				<Button :label="__('Try again')" @click="reload" />
			</div>

			<template v-else-if="link">
				<PartnerSummaryCard :link="link" />

				<div v-if="requestsError" class="space-y-3">
					<ErrorMessage :message="requestsError" />
					<Button :label="__('Try again')" @click="reloadRequests" />
				</div>

				<PartnerRequestsInbox
					v-else
					:requests="requests"
					:partner-name="link.partner_name"
					:currency="budgetCurrency"
					:can-manage="canManagePartners"
					@answer="answer"
				/>

				<PartnerAccessBilling
					:link="link"
					:can-manage="canManagePartners"
					:saving-role="savingRole"
					:role-error="roleError"
					@change-role="changeRole"
					@change-payer="payerChange = $event"
					@set-budget="setBudget"
				/>

				<section
					v-if="canManagePartners"
					class="rounded-6 border border-outline-gray-2 px-4"
				>
					<SettingsRow
						class="max-sm:flex-col max-sm:items-start max-sm:gap-3"
						:title="__('End the link')"
						:description="
							__('{0} loses access to your team at once. Servers they created stay with you.', [
								link.partner_name,
							])
						"
					>
						<Button
							theme="red"
							variant="subtle"
							:label="__('End link')"
							@click="ending = link"
						/>
					</SettingsRow>
				</section>
			</template>

			<EmptyState
				v-else
				icon="lucide-handshake"
				:title="__('No partner yet')"
				:description="
					features.partners
						? __('A Frappe partner can build and run your systems. Add one with the code they gave you.')
						: __('Adding a Frappe partner is not available yet.')
				"
			>
				<template v-if="canManagePartners && features.partners" #action>
					<Button
						variant="solid"
						:label="__('Add partner')"
						@click="adding = true"
					/>
				</template>
			</EmptyState>
		</main>

		<AddPartnerDialog
			v-model:open="adding"
			:initial-code="intent.code.value"
			:reference="intent.reference.value"
			@added="onChanged"
		/>
		<PayerChangeDialog v-model:target="payerChange" @changed="onChanged" />
		<AnswerPartnerRequestDialog
			v-model:target="answering"
			@answered="onLinkChanged"
		/>
		<SpendingLimitDialog
			v-model:target="budgetChange"
			@changed="onLinkChanged"
		/>
		<EndPartnerLinkDialog
			v-model:target="ending"
			:other-team-name="link?.partner_name ?? ''"
			@ended="onChanged"
		/>
	</div>
</template>
