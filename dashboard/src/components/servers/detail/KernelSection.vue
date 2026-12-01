<script setup lang="ts">
import { Button, Select } from 'frappe-ui'
import { computed, ref } from 'vue'
import CodeBlock from '@/components/common/CodeBlock.vue'
import ConfirmDialog from '@/components/common/ConfirmDialog.vue'
import SettingsSection from '@/components/common/SettingsSection.vue'
import { useServerKernel } from '@/composables/useServerKernel'
import type { VirtualMachineRow } from '@/composables/useServers'
import { successToast } from '@/lib/feedback'
import { isAwakeOrSleeping } from '@/lib/status'

interface Props {
	server: VirtualMachineRow
	canChange: boolean
	isLocked: boolean
	isRescueSelected: boolean
}

const props = defineProps<Props>()
const { state, loading, error, saving, saveError, refresh, change } =
	useServerKernel(computed(() => props.server.resource_id))

const isDialogOpen = ref<true | null>(null)
const selectedKernel = ref('')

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
				? `${kernel.title} (current)`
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
	'sudo systemctl restart docker',
].join('\n')

const steps = computed(() => modulesSteps.value || recoverySteps)

const blockedReason = computed(() => {
	if (!isAwakeOrSleeping(props.server))
		return 'Start the server to change its kernel.'
	if (props.isRescueSelected)
		return 'Disable rescue mode and boot normally to change the kernel.'
	if (state.value && state.value.kernels.length < 2)
		return 'No other kernel is available for this server.'
	return ''
})

const isChangeDisabled = computed(
	() =>
		props.isLocked || loading.value || !state.value || !!blockedReason.value,
)

function openDialog(): void {
	selectedKernel.value = ''
	saveError.value = ''
	isDialogOpen.value = true
}

async function confirmChange(): Promise<void> {
	if (!(await change(selectedKernel.value))) return

	isDialogOpen.value = null
	successToast('Kernel changed. The server is restarting.')
}
</script>

<template>
	<SettingsSection title="Kernel">
		<template #description>
			<template v-if="currentTitle">
				Boots {{ currentTitle }}. Changing the kernel restarts the server.
			</template>
			<template v-else>
				The Linux kernel this server boots. Changing it restarts the server.
			</template>
			<span v-if="error" role="alert" class="mt-1 block text-ink-red-5">
				{{ error }}
				<button type="button" class="underline" @click="refresh">Retry</button>
			</span>
			<span v-else-if="canChange && blockedReason" class="mt-1 block">
				{{ blockedReason }}
			</span>
		</template>
		<template v-if="canChange" #actions>
			<Button label="Change" :disabled="isChangeDisabled" @click="openDialog" />
		</template>
	</SettingsSection>

	<ConfirmDialog
		v-model:target="isDialogOpen"
		title="Change kernel"
		confirm-label="Change and restart"
		size="3xl"
		:loading="saving"
		:error="saveError"
		:disabled="!selectedKernel || selectedKernel === state?.kernel_id"
		@confirm="confirmChange"
	>
		<div class="space-y-4">
			<Select
				v-model="selectedKernel"
				label="Kernel"
				placeholder="Select a kernel"
				:options="options"
				side="bottom"
				:disabled="saving"
			/>
			<div v-if="selectedKernel" class="space-y-2">
				<p class="text-p-sm text-ink-gray-7">
					<template v-if="modulesSteps">
						Run this on the server before you change the kernel. Docker,
						WireGuard, and eBPF tools need the kernel modules of the new kernel.
					</template>
					<template v-else>
						Run this on the server after it restarts. Docker, WireGuard, and
						eBPF tools need the kernel modules of the new kernel.
					</template>
				</p>
				<CodeBlock :code="steps" />
			</div>
			<p class="text-p-base text-ink-gray-7">
				The server restarts right away and loses what is in memory. Sites on
				this server are unavailable until it starts again.
			</p>
		</div>
	</ConfirmDialog>
</template>
