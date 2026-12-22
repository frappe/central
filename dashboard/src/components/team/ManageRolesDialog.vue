<script setup lang="ts">
import {
	Alert,
	Avatar,
	Button,
	Combobox,
	Dialog,
	Select,
	useCall,
} from 'frappe-ui'
import { computed, ref, watch } from 'vue'
import { API, method } from '@/api/methods'
import DialogScrollList from '@/components/common/DialogScrollList.vue'
import { useRegions } from '@/composables/useRegions'
import { useTeamMembers } from '@/composables/useTeamMembers'
import { useTeamRoles } from '@/composables/useTeamRoles'
import { teamParams } from '@/composables/useTeamScope'
import { getErrorMessage } from '@/lib/feedback'
import { getResourceOptions } from '@/lib/resourceScope'
import { __ } from '@/lib/translate'
import type {
	ResourceType,
	TeamMemberRoleAssignment,
	TeamMemberRow,
	TeamRegistry,
} from '@/types/api'

interface Props {
	member: TeamMemberRow | null
}

const props = defineProps<Props>()
const open = defineModel<boolean>('open', { default: false })

const { roles } = useTeamRoles()
const { setRoles } = useTeamMembers()
const { regions } = useRegions()

const regionLabel = (
	regionName: string | null | undefined,
): string | undefined => {
	const region = regions.value.find((r) => r.region === regionName)
	if (!region?.display_name) return regionName ?? undefined
	return region.provider
		? `${region.display_name} · ${region.provider}`
		: region.display_name
}

const rows = ref<TeamMemberRoleAssignment[]>([])

const registryCall = useCall<TeamRegistry, { team: string }>({
	url: method(API.registry),
	params: teamParams,
	immediate: false,
})

watch(open, (isOpen) => {
	if (!isOpen || !props.member) return
	rows.value = props.member.roles.map((r) => ({ ...r }))
	if (!registryCall.data) registryCall.reload()
})

const roleOptions = computed(() =>
	roles.value
		.filter((r) => r.role_name !== 'Owner')
		.map((r) => ({ label: r.role_name, value: r.name })),
)

const resourceKey = (type: ResourceType, name: string | null): string =>
	`${type}::${name ?? ''}`

const applyResourceKey = (row: TeamMemberRoleAssignment, key: string): void => {
	const [type, name] = key.split('::') as [ResourceType, string]
	row.resource_type = type
	row.resource_name = name || null
}

const resourceOptions = computed(() =>
	getResourceOptions(
		registryCall.data,
		regionLabel,
		rows.value.map((row) => resourceKey(row.resource_type, row.resource_name)),
	),
)

const addRow = (): void => {
	rows.value = [
		...rows.value,
		{ role: '', resource_type: '*', resource_name: null },
	]
}

const removeRow = (index: number): void => {
	rows.value = rows.value.filter((_, i) => i !== index)
}

const dominatingIndex = computed(() =>
	rows.value.findIndex((r) => r.role === 'Admin'),
)

const shadowedIndexes = computed(() => {
	const wildcardRoles = new Set(
		rows.value
			.filter((r) => r.role && r.resource_type === '*')
			.map((r) => r.role),
	)
	return new Set(
		rows.value
			.map((row, index) => ({ row, index }))
			.filter(
				({ row }) => row.resource_type !== '*' && wildcardRoles.has(row.role),
			)
			.map(({ index }) => index),
	)
})

const canSubmit = computed(
	() => rows.value.length > 0 && rows.value.every((r) => r.role),
)

const submitting = ref(false)
const formError = ref('')
watch(rows, () => (formError.value = ''), { deep: true })

const submit = async (): Promise<void> => {
	if (!canSubmit.value || !props.member) return
	submitting.value = true
	const grants = rows.value.filter(
		(_, index) => !shadowedIndexes.value.has(index),
	)
	try {
		await setRoles(props.member.user, grants, { throwOnError: true })
		open.value = false
	} catch (e) {
		formError.value = getErrorMessage(
			e,
			"The member's access couldn't be saved.",
		)
	} finally {
		submitting.value = false
	}
}

const dialogOptions = computed(() => ({
	size: 'lg' as const,
	actions: [
		{
			label: __('Add role'),
			onClick: addRow,
			class: 'mr-auto',
			iconLeft: 'lucide-plus',
		},
		{
			label: __('Save'),
			variant: 'solid' as const,
			disabled: !canSubmit.value,
			onClick: submit,
		},
	],
}))

const updateAccessErrorTitle = __("Couldn't update access")
</script>

<template>
	<Dialog
		v-model="open"
		:title="__('Manage access')"
		:size="dialogOptions.size"
		:actions="dialogOptions.actions"
	>
		<template #default>
			<div class="flex max-h-[calc(100vh-14rem)] flex-col gap-4">
				<Alert
					v-if="formError"
					theme="red"
					:title="updateAccessErrorTitle"
					:description="formError"
				/>
				<div class="flex items-center gap-3">
					<Avatar :label="member?.full_name" size="2xl" />
					<div class="min-w-0">
						<p class="truncate text-base-medium text-ink-gray-9">
							{{ member?.full_name }}
						</p>
						<p class="truncate text-p-sm text-ink-gray-5">
							{{ member?.email ?? member?.user }}
						</p>
					</div>
				</div>

				<p class="text-p-sm text-ink-gray-5">
					{{ __('Assign roles to specific servers or sites, or to all resources.') }}
				</p>

				<Alert
					v-if="dominatingIndex !== -1"
					theme="blue"
					:title="__('Admin already covers everything')"
				/>

				<Alert
					v-if="shadowedIndexes.size"
					theme="blue"
					:title="__('A role on all resources already covers the rest')"
				/>

				<DialogScrollList fill>
					<div class="space-y-2">
						<div
							v-for="(row, index) in rows"
							:key="index"
							class="flex items-center gap-2"
							:class="{ 'opacity-50': dominatingIndex !== -1 && index !== dominatingIndex }"
						>
							<Select
								v-model="row.role"
								:options="roleOptions"
								:placeholder="__('Choose a role')"
								class="min-w-0 flex-1"
							/>
							<span class="shrink-0 text-p-sm text-ink-gray-5"
								>{{ __('on') }}</span
							>
							<Combobox
								:model-value="resourceKey(row.resource_type, row.resource_name)"
								:options="resourceOptions"
								class="min-w-0 flex-1"
								@update:model-value="applyResourceKey(row, $event as string)"
							/>
							<Button
								variant="ghost"
								icon="lucide-x"
								:label="__('Remove role')"
								@click="removeRow(index)"
							/>
						</div>
					</div>
				</DialogScrollList>
			</div>
		</template>
	</Dialog>
</template>
