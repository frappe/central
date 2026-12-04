<script setup lang="ts">
import {
	Avatar,
	Button,
	type DropdownOptions,
	ErrorMessage,
	LoadingText,
} from 'frappe-ui'
import { computed, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import RowActionsMenu from '@/components/common/RowActionsMenu.vue'
import CustomerAttentionBanner from '@/components/partners/CustomerAttentionBanner.vue'
import CustomerBillingAccess from '@/components/partners/CustomerBillingAccess.vue'
import CustomerConsumption from '@/components/partners/CustomerConsumption.vue'
import CustomerServers from '@/components/partners/CustomerServers.vue'
import EndPartnerLinkDialog from '@/components/partners/EndPartnerLinkDialog.vue'
import PartnerRequestDialog, {
	type PartnerRequestDraft,
} from '@/components/partners/PartnerRequestDialog.vue'
import PartnerRequestHistory from '@/components/partners/PartnerRequestHistory.vue'
import PayerChangeDialog, {
	type PayerChange,
} from '@/components/partners/PayerChangeDialog.vue'
import SpendingLimitDialog, {
	type SpendingLimitChange,
} from '@/components/partners/SpendingLimitDialog.vue'
import { useBreadcrumbs } from '@/composables/useBreadcrumbs'
import { useCapabilities } from '@/composables/useCapabilities'
import {
	getPartnerPayerChange,
	type PartnerPayerAction,
	useCustomerSummary,
} from '@/composables/usePartnerLinks'
import { useSession } from '@/composables/useSession'
import { formatDate } from '@/lib/format'
import { __ } from '@/lib/translate'
import type { PartnerLink, PartnerRequestType } from '@/types/api'

const route = useRoute()
const router = useRouter()
const session = useSession()
const { setBreadcrumbs } = useBreadcrumbs()
const { canManagePartners } = useCapabilities()

const linkName = computed(() => String(route.params.link))
const { customer, loading, error, reload } = useCustomerSummary(linkName)

watch(
	() => customer.value?.customer_name,
	(name) =>
		setBreadcrumbs([
			{ label: __('Customers'), route: { name: 'Customers' } },
			{ label: name ?? __('Customer') },
		]),
	{ immediate: true },
)

const payerChange = ref<PayerChange | null>(null)
const limitChange = ref<SpendingLimitChange | null>(null)
const requestDraft = ref<PartnerRequestDraft | null>(null)
const ending = ref<PartnerLink | null>(null)

function changePayer(action: PartnerPayerAction): void {
	if (!customer.value) return
	payerChange.value = getPartnerPayerChange(
		customer.value,
		action,
		customer.value.partner_currency ?? customer.value.currency,
	)
}

function setLimit(): void {
	const current = customer.value
	if (!current) return
	limitChange.value = {
		link: current.name,
		owner: 'Partner',
		limit: current.spending_limit,
		currency: current.partner_currency ?? current.currency,
		title: __('Spending limit for {0}', [current.customer_name]),
		message: __(
			'The most {0} may add to your monthly bill, before tax. A new or larger server over it is refused.',
			[current.customer_name],
		),
	}
}

function ask(type: PartnerRequestType): void {
	const current = customer.value
	if (!current) return
	requestDraft.value = {
		link: current.name,
		type,
		customerName: current.customer_name,
		currency: current.customer_currency ?? current.currency,
		currentLimit: current.partner_budget,
	}
}

const menu = computed<DropdownOptions>(() => {
	const current = customer.value
	if (!current) return []
	const options: DropdownOptions = [
		{
			label: __('Email owner'),
			icon: 'lucide-mail',
			onClick: () => window.open(`mailto:${current.customer_email}`),
		},
	]
	if (canManagePartners.value)
		options.push({
			label: __('End link'),
			icon: 'lucide-unlink',
			theme: 'red',
			onClick: () => (ending.value = current),
		})
	return options
})

function openTeam(): void {
	if (customer.value)
		session.setActiveTeam(customer.value.customer_team, '/dashboard/servers')
}
</script>

<template>
	<div class="h-full overflow-y-auto">
		<Teleport defer to="#header-actions">
			<Button
				v-if="customer?.can_open"
				:label="__('Open team')"
				icon-left="lucide-arrow-up-right"
				@click="openTeam"
			/>
			<RowActionsMenu
				:options="menu"
				:label="__('Actions for {0}', [customer?.customer_name ?? ''])"
			/>
		</Teleport>

		<main class="mx-auto flex max-w-3xl flex-col gap-4 p-3 md:p-4 lg:mt-6">
			<LoadingText v-if="loading && !customer" :text="__('Loading customer')" />

			<div v-else-if="error" class="space-y-3">
				<ErrorMessage :message="error" />
				<Button :label="__('Try again')" @click="reload" />
			</div>

			<template v-else-if="customer">
				<div class="flex items-center gap-3">
					<Avatar
						:image="customer.customer_logo ?? undefined"
						:label="customer.customer_name"
						size="2xl"
						shape="square"
					/>
					<div class="min-w-0">
						<h1 class="truncate text-lg-semibold text-ink-gray-9">
							{{ customer.customer_name }}
						</h1>
						<p class="mt-0.5 truncate text-p-sm text-ink-gray-5">
							{{ __('{0} · Customer since {1}', [
									customer.customer_email,
									formatDate(customer.linked_on),
								]) }}
						</p>
					</div>
				</div>

				<CustomerAttentionBanner
					:customer="customer"
					:can-manage="canManagePartners"
					@accept="changePayer('accept')"
					@decline="changePayer('decline')"
				/>
				<CustomerServers
					:servers="customer.servers"
					:currency="customer.currency"
				/>
				<CustomerConsumption
					:consumption="customer.consumption"
					:invoices="customer.invoices"
					:currency="customer.currency"
				/>
				<CustomerBillingAccess
					:customer="customer"
					:can-manage="canManagePartners"
					@stop-paying="changePayer('stop')"
					@set-limit="setLimit"
					@ask="ask"
				/>
				<PartnerRequestHistory
					:requests="customer.requests"
					:currency="customer.customer_currency ?? customer.currency"
				/>
			</template>
		</main>

		<PayerChangeDialog v-model:target="payerChange" @changed="reload" />
		<SpendingLimitDialog v-model:target="limitChange" @changed="reload" />
		<PartnerRequestDialog v-model:target="requestDraft" @sent="reload" />
		<EndPartnerLinkDialog
			v-model:target="ending"
			:other-team-name="ending?.customer_name ?? ''"
			@ended="router.push({ name: 'Customers' })"
		/>
	</div>
</template>
