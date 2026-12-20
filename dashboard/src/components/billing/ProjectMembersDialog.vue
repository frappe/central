<script setup lang="ts">
import { Alert, Button, Dialog, Select, useCall } from 'frappe-ui'
import { computed, ref, watch } from 'vue'
import { API, method } from '@/api/methods'
import RowActionsMenu from '@/components/common/RowActionsMenu.vue'
import { useBillingOverview } from '@/composables/useBillingOverview'
import { getErrorMessage, successToast } from '@/lib/feedback'
import { subscriptionTitle } from '@/lib/subscriptions'
import { __ } from '@/lib/translate'
import type { Project, SubscriptionRow } from '@/types/billing'

// Which servers show under a Project's heading in the cost breakdown — the other
// direction of AssignProjectDialog (there you pick a project for one server;
// here you pick servers for one project). Reuses the same tag/untag endpoint
// and the team's already-loaded subscriptions — no new reads. Controlled by the
// card/panel via v-model:project, like RenameProjectDialog.
interface Props {
	project: Project | null
}

const props = defineProps<Props>()
const open = defineModel<boolean>('open', { default: false })
const emit = defineEmits<{ changed: [] }>()

const { subscriptions, reloadSubscriptionGrouping } = useBillingOverview()

// Servers only — the same set SubscriptionsCard's row action can tag (a team-level
// metered service has no "Move to project" entry point yet either).
const members = computed<SubscriptionRow[]>(() =>
	(subscriptions.data ?? []).filter(
		(s) => s.has_server && s.project === props.project?.name,
	),
)
const candidates = computed(() =>
	(subscriptions.data ?? [])
		.filter((s) => s.has_server && s.project !== props.project?.name)
		.map((s) => ({ label: subscriptionTitle(s), value: s.name })),
)

const NONE = ''
const toAdd = ref(NONE)
const formError = ref('')
watch(open, (isOpen) => {
	if (isOpen) {
		toAdd.value = NONE
		formError.value = ''
	}
})
watch(toAdd, () => (formError.value = ''))

const assign = useCall<
	unknown,
	{ subscription: string; project: string | null }
>({
	url: method(API.setSubscriptionProject),
	method: 'POST',
	immediate: false,
})

// One row mutates at a time; `busy` holds its name so the row can show a spinner.
const busy = ref('')

async function addMember(): Promise<void> {
	if (!toAdd.value || !props.project) return
	busy.value = toAdd.value
	try {
		await assign.submit({
			subscription: toAdd.value,
			project: props.project.name,
		})
		if (assign.error) throw assign.error
		toAdd.value = NONE
		reloadSubscriptionGrouping()
		emit('changed')
	} catch (e) {
		formError.value = getErrorMessage(e, "The server couldn't be added.")
	} finally {
		busy.value = ''
	}
}

async function removeMember(sub: SubscriptionRow): Promise<void> {
	busy.value = sub.name
	try {
		await assign.submit({ subscription: sub.name, project: null })
		if (assign.error) throw assign.error
		successToast(__('{0} removed from this project.', [subscriptionTitle(sub)]))
		reloadSubscriptionGrouping()
		emit('changed')
	} catch (e) {
		formError.value = getErrorMessage(e, "The server couldn't be removed.")
	} finally {
		busy.value = ''
	}
}

const updateServersErrorTitle = __("Couldn't update the project's servers")
</script>

<template>
	<Dialog
		v-model="open"
		:title="project ? __('{0} — servers', [project.title]) : ''"
	>
		<template #default>
			<div class="space-y-4">
				<Alert
					v-if="formError"
					theme="red"
					:title="updateServersErrorTitle"
					:description="formError"
				/>
				<div v-if="members.length" class="divide-y divide-outline-gray-1">
					<div
						v-for="sub in members"
						:key="sub.name"
						class="flex items-center justify-between gap-3 py-2.5"
					>
						<span class="truncate text-sm text-ink-gray-8">
							{{ subscriptionTitle(sub) }}
						</span>
						<RowActionsMenu
							:options="[
								{
									label: __('Remove from project'),
									icon: 'lucide-x',
									onClick: () => removeMember(sub),
								},
							]"
							:label="__('Remove from project')"
							icon="lucide-ellipsis"
							:busy="busy === sub.name"
						/>
					</div>
				</div>
				<p v-else class="text-p-sm text-ink-gray-5">
					{{ __('No servers in this project yet — add one below.') }}
				</p>

				<div class="flex items-end gap-2 border-t border-outline-gray-2 pt-4">
					<Select
						v-if="candidates.length"
						v-model="toAdd"
						:options="[{ label: __('Choose a server…'), value: NONE }, ...candidates]"
						:label="__('Add a server')"
						class="flex-1"
					/>
					<p v-else class="text-p-sm text-ink-gray-5">
						{{ __('Every server is already in this project.') }}
					</p>
					<Button
						v-if="candidates.length"
						:label="__('Add')"
						:disabled="!toAdd"
						@click="addMember"
					/>
				</div>
			</div>
		</template>
	</Dialog>
</template>
