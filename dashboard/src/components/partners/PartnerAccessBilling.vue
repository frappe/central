<script setup lang="ts">
import { Button, ErrorMessage, Select, SettingsRow } from 'frappe-ui'
import { computed } from 'vue'
import type { PayerChange } from '@/components/partners/PayerChangeDialog.vue'
import SpendingLimitBar from '@/components/partners/SpendingLimitBar.vue'
import {
	getLimitAmount,
	getPartnerLimits,
	isPartnerPaying,
	nextPayerChangeDay,
} from '@/composables/usePartnerLinks'
import { formatDate, money } from '@/lib/format'
import { __ } from '@/lib/translate'
import type { PartnerLink, PartnerRole } from '@/types/api'

interface PartnerAccessBillingProps {
	link: PartnerLink
	/** A member who manages partners changes access, the payer and the budget. */
	canManage: boolean
	savingRole: boolean
	roleError: string
}

const props = defineProps<PartnerAccessBillingProps>()

const emit = defineEmits<{
	changeRole: [role: PartnerRole]
	changePayer: [change: PayerChange]
	setBudget: []
}>()

const partner = computed(() => props.link.partner_name)

const roleOptions = [
	{ label: __('Viewer'), value: 'Viewer' },
	{ label: __('Developer'), value: 'Developer' },
]
const roleHint = computed(() =>
	props.link.role === 'Developer'
		? __(
				'Your partner can create, change and delete servers. They cannot manage members or billing.',
			)
		: __(
				'Your partner can see your servers and sites, and cannot change them.',
			),
)

const payerText = computed(() => {
	const { link } = props
	const currency = link.partner_currency
	if (link.payer === 'Partner Requested')
		return __('You asked {0} to pay. They have not answered yet.', [
			partner.value,
		])
	if (link.payer === 'Partner')
		return isPartnerPaying(link)
			? __('{0} pays for your usage, in {1}.', [partner.value, currency])
			: __('{0} pays for your usage from {1}, in {2}.', [
					partner.value,
					formatDate(link.partner_pays_from),
					currency,
				])
	if (isPartnerPaying(link))
		return __('{0} pays until {1}. You pay from the next day.', [
			partner.value,
			formatDate(link.partner_pays_until),
		])
	return __('You pay for your usage.')
})

// The one change the customer can make now, with the words they confirm.
const payerAction = computed<PayerChange>(() => {
	const { link } = props
	const startDay = formatDate(nextPayerChangeDay())
	if (link.payer === 'Customer')
		return {
			link: link.name,
			payer: 'Partner Requested',
			title: __('Ask {0} to pay', [partner.value]),
			message: __(
				'If {0} accepts, it pays for your usage from {1}. From then, your prices show and are charged in {2}, its currency.',
				[partner.value, startDay, link.partner_currency],
			),
			confirmLabel: __('Ask {0} to pay', [partner.value]),
		}
	if (link.payer === 'Partner Requested')
		return {
			link: link.name,
			payer: 'Customer',
			title: __('Withdraw the request'),
			message: __('You keep paying for your usage.'),
			confirmLabel: __('Withdraw request'),
		}
	return {
		link: link.name,
		payer: 'Customer',
		title: __('Pay for your own usage'),
		message: isPartnerPaying(link)
			? __('You pay for your usage from {0}, in your own currency.', [startDay])
			: __('{0} will not start paying.', [partner.value]),
		confirmLabel: __('Pay myself'),
		isDestructive: true,
	}
})

// The team that pays sets the limit, because its money is at risk. The team that pays today
// owns the limit that applies, see getPartnerLimits.
const limits = computed(() => getPartnerLimits(props.link))
const isSetByPartner = computed(() => limits.value.current === 'Partner')
const currentLimit = computed(() =>
	getLimitAmount(props.link, limits.value.current),
)
const hasLimit = computed(() => currentLimit.value > 0)

const limitText = computed(() => {
	if (isSetByPartner.value)
		return hasLimit.value
			? __(
					'Set by {0}, who pays your bill. Frappe Cloud refuses a new server in your team that would go over it, also one you add.',
					[partner.value],
				)
			: __('No limit. {0} pays your bill and has not set a limit.', [
					partner.value,
				])
	if (hasLimit.value)
		return __(
			'You pay, so you set it. Frappe Cloud refuses a new server by {0} that would go over it.',
			[partner.value],
		)
	return props.link.role === 'Developer'
		? __(
				'No budget. {0} can add servers without a limit while it has Developer access.',
				[partner.value],
			)
		: __('No budget needed. With Viewer access, {0} cannot add servers.', [
				partner.value,
			])
})

const canSetBudget = computed(
	() =>
		props.canManage &&
		!isSetByPartner.value &&
		(hasLimit.value || props.link.role === 'Developer'),
)

const usedLabel = computed(() =>
	isSetByPartner.value
		? __('a month in use')
		: __('a month on servers {0} added', [partner.value]),
)
const limitWarning = (left: string) =>
	isSetByPartner.value
		? __(
				'You cannot add a server that costs more than {0} a month. Ask your partner to raise the limit.',
				[left],
			)
		: __('{0} cannot add a server that costs more than {1} a month.', [
				partner.value,
				left,
			])

// After a change of who pays, the other team's limit applies from the 1st.
const nextLimit = computed(() => {
	const next = limits.value.next
	if (!next) return null
	const { link } = props
	const value = getLimitAmount(link, next.owner)
	const from = formatDate(next.from)
	if (next.owner === 'Customer')
		return {
			title: __('Your budget for {0} from {1}', [partner.value, from]),
			description: value
				? __('{0}. It counts only the servers {1} adds.', [
						money(value, link.customer_currency ?? '', {
							trimTrailingZeros: true,
						}),
						partner.value,
					])
				: __('Not set. {0} can add servers without a limit.', [partner.value]),
			canSet: props.canManage,
			hasValue: value > 0,
		}
	return {
		title: __('Spending limit from {0}', [from]),
		description: value
			? __('{0}, set by {1}. It counts all servers in your team.', [
					money(value, link.partner_currency ?? '', {
						trimTrailingZeros: true,
					}),
					partner.value,
				])
			: __('{0} has not set one yet.', [partner.value]),
		canSet: false,
		hasValue: value > 0,
	}
})

function askToRaise(): void {
	const email = props.link.partner_contact?.email
	if (email) window.open(`mailto:${email}`)
}
</script>

<template>
	<section class="rounded-6 border border-outline-gray-2 px-4 pt-4">
		<h2 class="text-base-semibold text-ink-gray-8">
			{{ __('Access and billing') }}
		</h2>
		<div class="divide-y divide-outline-gray-1">
			<div>
				<SettingsRow
					class="max-sm:flex-col max-sm:items-start max-sm:gap-3"
					:title="__('Access')"
					:description="roleHint"
				>
					<Select
						class="w-36"
						:aria-label="__('Partner access')"
						:options="roleOptions"
						:model-value="link.role"
						:disabled="!canManage || savingRole"
						@update:model-value="emit('changeRole', $event as PartnerRole)"
					/>
				</SettingsRow>
				<ErrorMessage v-if="roleError" class="pb-3.5" :message="roleError" />
			</div>

			<SettingsRow
				class="max-sm:flex-col max-sm:items-start max-sm:gap-3"
				:title="__('Who pays')"
				:description="payerText"
			>
				<Button
					v-if="canManage"
					:label="payerAction.confirmLabel"
					@click="emit('changePayer', payerAction)"
				/>
			</SettingsRow>

			<div class="pb-3.5">
				<SettingsRow
					class="max-sm:flex-col max-sm:items-start max-sm:gap-3"
					:title="isSetByPartner ? __('Spending limit') : __('Partner budget')"
					:description="limitText"
				>
					<Button
						v-if="isSetByPartner && hasLimit && link.partner_contact"
						icon-left="lucide-mail"
						:label="__('Ask to raise it')"
						@click="askToRaise"
					/>
					<Button
						v-else-if="canSetBudget"
						icon-left="lucide-piggy-bank"
						:label="hasLimit ? __('Change budget') : __('Set a budget')"
						@click="emit('setBudget')"
					/>
				</SettingsRow>
				<SpendingLimitBar
					:used="link.spending_limit_used ?? 0"
					:limit="currentLimit"
					:currency="link.spending_limit_currency ?? ''"
					:used-label="usedLabel"
					:warning="limitWarning"
				/>
			</div>

			<SettingsRow
				v-if="nextLimit"
				class="max-sm:flex-col max-sm:items-start max-sm:gap-3"
				:title="nextLimit.title"
				:description="nextLimit.description"
			>
				<Button
					v-if="nextLimit.canSet"
					icon-left="lucide-piggy-bank"
					:label="nextLimit.hasValue ? __('Change budget') : __('Set a budget')"
					@click="emit('setBudget')"
				/>
			</SettingsRow>
		</div>
	</section>
</template>
