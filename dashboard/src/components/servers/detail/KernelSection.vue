<script setup lang="ts">
import { Alert, Button, Checkbox, Select } from 'frappe-ui'
import { computed, ref, watch } from 'vue'
import CodeBlock from '@/components/common/CodeBlock.vue'
import ConfirmDialog from '@/components/common/ConfirmDialog.vue'
import SettingsSection from '@/components/common/SettingsSection.vue'
import { useServerKernel } from '@/composables/useServerKernel'
import type { VirtualMachineRow } from '@/composables/useServers'
import { successToast } from '@/lib/feedback'
import { isAwakeOrSleeping } from '@/lib/status'
import { __ } from '@/lib/translate'

interface Props {
	server: VirtualMachineRow
	canChange: boolean
	isLocked: boolean
	isRescueSelected: boolean
}

const props = defineProps<Props>()
const {
	state,
	loading,
	error,
	saving,
	saveError,
	clearSaveError,
	refresh,
	change,
} = useServerKernel(computed(() => props.server.resource_id))

const isDialogOpen = ref<true | null>(null)
const selectedKernel = ref('')
const hasModules = ref(false)
watch(selectedKernel, () => {
	hasModules.value = false
	clearSaveError()
})

const currentTitle = computed(() => {
	if (!state.value) return ''
	const current = state.value.kernels.find(
		(kernel) => kernel.id === state.value?.kernel_id,
	)
	return current?.title ?? ''
})

const options = computed(() =>
	(state.value?.kernels ?? []).map((kernel) => ({
		label:
			kernel.id === state.value?.kernel_id
				? __('{0} (current)', [kernel.title])
				: kernel.title,
		value: kernel.id,
	})),
)

// Atlas titles a kernel like "ubuntu-24.04 - kernel 6.8.0-150-generic". The modules
// package carries the same version, so the steps can name it before the restart.
// The hold stops apt cleanup from removing modules that the host kernel needs.
const modulesSteps = computed(() => {
	const kernel = state.value?.kernels.find(
		(row) => row.id === selectedKernel.value,
	)
	const version = kernel?.title.match(/kernel\s+(\d\S*)/)?.[1]
	if (!version) return ''
	const modulesPackage = `linux-modules-${version}`
	return [
		'sudo apt-get update',
		`sudo apt-get install -y --no-install-recommends ${modulesPackage}`,
		`sudo apt-mark hold ${modulesPackage}`,
	].join('\n')
})

// When the title has no version, the server can only name its modules after it boots the new kernel.
const recoverySteps = [
	'sudo apt-get update',
	'sudo apt-get install -y --no-install-recommends "linux-modules-$(uname -r)"',
	'sudo apt-mark hold "linux-modules-$(uname -r)"',
	'sudo depmod -a',
	'sudo systemctl restart ufw',
	'sudo systemctl restart docker',
].join('\n')

const steps = computed(() => modulesSteps.value || recoverySteps)
const isAfterRestart = computed(
	() => !!selectedKernel.value && !modulesSteps.value,
)
const stepsHint = computed(() =>
	isAfterRestart.value
		? __(
				'The modules for this kernel can only be installed after the restart. Run these steps as soon as the server is up. Until then, the firewall (ufw) stays off and ports it blocks can be reached from the internet. Docker, WireGuard, and eBPF tools also fail.',
			)
		: __(
				'Install the modules for the new kernel on the server before you change it. Without them, the firewall (ufw) does not start after the restart and stays off, so ports it blocks can be reached from the internet. Docker, WireGuard, and eBPF tools also fail.',
			),
)
const modulesLabel = computed(() =>
	isAfterRestart.value
		? __('I will run these steps right after the restart')
		: __('I installed the kernel modules on the server'),
)

const blockedReason = computed(() => {
	if (!isAwakeOrSleeping(props.server))
		return __('Start the server to change its kernel.')
	if (props.isRescueSelected)
		return __('Disable rescue mode and boot normally to change the kernel.')
	if (state.value && state.value.kernels.length < 2)
		return __('No other kernel is available for this server.')
	return ''
})

const isChangeDisabled = computed(
	() =>
		props.isLocked || loading.value || !state.value || !!blockedReason.value,
)

function openDialog(): void {
	selectedKernel.value = ''
	hasModules.value = false
	clearSaveError()
	isDialogOpen.value = true
}

async function confirmChange(): Promise<void> {
	if (!(await change(selectedKernel.value))) return

	isDialogOpen.value = null
	successToast(__('Kernel changed. The server is restarting.'))
}
</script>

<template>
	<SettingsSection :title="__('Kernel')">
		<template #description>
			{{ currentTitle
					? __('Boots {0}. Changing the kernel restarts the server.', [currentTitle])
					: __('The Linux kernel this server boots. Changing it restarts the server.') }}
			<span v-if="error" role="alert" class="mt-1 block text-ink-red-5">
				{{ error }}
				<button type="button" class="underline" @click="refresh">
					{{ __('Retry') }}
				</button>
			</span>
			<span v-else-if="canChange && blockedReason" class="mt-1 block">
				{{ blockedReason }}
			</span>
		</template>
		<template v-if="canChange" #actions>
			<Button
				:label="__('Change')"
				:disabled="isChangeDisabled"
				@click="openDialog"
			/>
		</template>
	</SettingsSection>

	<ConfirmDialog
		v-model:target="isDialogOpen"
		:title="__('Change kernel')"
		:confirm-label="__('Change and restart')"
		size="2xl"
		:loading="saving"
		:error="saveError"
		:disabled="
			!selectedKernel || selectedKernel === state?.kernel_id || !hasModules
		"
		@confirm="confirmChange"
	>
		<div class="space-y-4">
			<Select
				v-model="selectedKernel"
				:label="__('Kernel')"
				:placeholder="__('Select a kernel')"
				:options="options"
				side="bottom"
				:disabled="saving"
			/>
			<Alert
				theme="red"
				:title="__('Without the kernel modules, the firewall stays off')"
				:description="stepsHint"
			/>
			<template v-if="selectedKernel">
				<CodeBlock :code="steps" />
				<Checkbox v-model="hasModules" :label="modulesLabel" />
			</template>
			<p class="text-p-base text-ink-gray-7">
				{{ __('Sites on this server go offline during the restart.') }}
			</p>
		</div>
	</ConfirmDialog>
</template>
