<script setup lang="ts">
import { Slider } from 'frappe-ui'
import { computed, ref, watch } from 'vue'
import LadderSelect from '@/components/servers/LadderSelect.vue'
import {
	capacityLimits,
	clamp,
	estimateConfig,
	maxAffordableDisk,
	maxAffordableVcpu,
	maxDiskForCapacity,
	maxVcpuForCapacity,
	ramFor,
} from '@/lib/composed'
import { __ } from '@/lib/translate'
import { formatGb, formatVcpu } from '@/lib/units'
import type {
	Capacity,
	ComposedConfig,
	LimitAdvice,
	Profile,
	RateCard,
} from '@/types/api'

// Design-your-own config controls (#84). Compute and Storage are both discrete
// ladders the slider snaps to (vCPU from the configurator's set incl. fractions;
// storage from its own ladder). RAM follows Compute automatically by the profile's
// ratio, shown as a derived pill — never independently chosen, so an off-ratio shape
// can't be expressed. Both sliders have a hard stop at `available` headroom. The
// price is shown by the parent; the server re-validates everything at provision (#83).
interface Props {
	profiles: Profile[]
	rateCard: RateCard
	available: number
	howToFit: (price: number) => LimitAdvice
	// The region's live capacity — the slider's second hard stop (below headroom), so a
	// customer can't design a config the region can't currently seat. Absent → no cap.
	capacity?: Capacity | null
	// Pre-fill the controls with a running config's shape (resize, #82/#84).
	initial?: ComposedConfig | null
	/** Resize keeps disk on its own control. This slider then only moves CPU. */
	hideDisk?: boolean
	minimumDisk?: number
	fixedDisk?: number
}

const props = defineProps<Props>()

// The chosen config (null while invalid / over headroom) — the parent provisions it.
const config = defineModel<ComposedConfig | null>({ required: true })

const profileName = ref<string>(
	props.initial?.sub_category ?? props.profiles[0]?.sub_category ?? '',
)
const profile = computed<Profile | null>(
	() =>
		props.profiles.find((p) => p.sub_category === profileName.value) ?? null,
)

const vcpuSteps = computed<number[]>(() =>
	[...(profile.value?.vcpu_steps ?? [])].sort((a, b) => a - b),
)
const diskSteps = computed<number[]>(() => {
	const minimum = props.minimumDisk ?? 0
	const steps = (profile.value?.disk_steps ?? []).filter(
		(disk) => disk >= minimum,
	)
	// A running disk can be between catalog steps or below the profile minimum.
	if (
		minimum &&
		(!profile.value?.disk_max || minimum <= profile.value.disk_max)
	)
		steps.push(minimum)
	return [...new Set(steps)].sort((a, b) => a - b)
})
const diskProfile = computed<Profile | null>(() =>
	profile.value ? { ...profile.value, disk_steps: diskSteps.value } : null,
)

// Both sliders are index-based over their ladder, so dragging always lands on a rung.
const vcpuIndex = ref(seedIndex(vcpuSteps.value, props.initial?.vcpus))
const diskIndex = ref(seedIndex(diskSteps.value, props.initial?.disk_gb))
const vcpus = computed<number>(
	() => vcpuSteps.value[vcpuIndex.value] ?? vcpuSteps.value[0] ?? 0,
)
const diskGb = computed<number>(
	() =>
		props.fixedDisk ??
		diskSteps.value[diskIndex.value] ??
		diskSteps.value[0] ??
		0,
)

// frappe-ui's Slider is espresso-styled (dark surface-gray fill + white thumb) and
// range-shaped — its v-model is a `number[]`. Wrap the single ladder index so the
// track follows the design system instead of the browser's native accent-color.
const vcpuModel = computed<number[]>({
	get: () => [vcpuIndex.value],
	set: ([i]) => (vcpuIndex.value = i ?? 0),
})
const diskModel = computed<number[]>({
	get: () => [diskIndex.value],
	set: ([i]) => (diskIndex.value = i ?? 0),
})
const ram = computed<number>(() =>
	profile.value ? ramFor(vcpus.value, profile.value) : 0,
)

// Hard stops: the largest vCPU / storage rung that still fits the remaining headroom
// AND the region's live capacity (the more restrictive of the two), each given the
// other's current value.
const maxVcpuIndex = computed<number>(() =>
	diskProfile.value
		? indexOf(
				vcpuSteps.value,
				Math.min(
					maxAffordableVcpu(
						diskProfile.value,
						props.rateCard,
						props.available,
						diskGb.value,
					),
					maxVcpuForCapacity(diskProfile.value, props.capacity),
				),
			)
		: 0,
)
const maxDiskIndex = computed<number>(() =>
	diskProfile.value
		? indexOf(
				diskSteps.value,
				Math.min(
					maxAffordableDisk(
						diskProfile.value,
						props.rateCard,
						props.available,
						vcpus.value,
					),
					maxDiskForCapacity(diskProfile.value, props.capacity),
				),
			)
		: 0,
)

// Whether the region's capacity — not headroom — is what's holding the slider back, so
// the copy can name the real reason (a full region reads differently from a spent limit).
const cappedByCapacity = computed<boolean>(() => {
	if (!profile.value || !capacityLimits(props.capacity)) return false
	const capVcpu = maxVcpuForCapacity(profile.value, props.capacity)
	const capDisk = maxDiskForCapacity(profile.value, props.capacity)
	const affordVcpu = maxAffordableVcpu(
		profile.value,
		props.rateCard,
		props.available,
		diskGb.value,
	)
	const affordDisk = maxAffordableDisk(
		profile.value,
		props.rateCard,
		props.available,
		vcpus.value,
	)
	return capVcpu <= affordVcpu || capDisk <= affordDisk
})

// Dropdown ladders (the precise-pick companion to the sliders). Rungs past the
// headroom hard stop are disabled. RAM is keyed by its vCPU rung, so picking a RAM
// value just picks the matching vCPU — it can't express an off-ratio shape.
const vcpuOptions = computed(() =>
	vcpuSteps.value.map((v, i) => ({
		label: `${formatVcpu(v)} vCPU`,
		value: v,
		disabled: i > maxVcpuIndex.value,
	})),
)
const ramOptions = computed(() =>
	profile.value
		? vcpuSteps.value.map((v, i) => ({
				label: `${formatGb(ramFor(v, profile.value!))} GB RAM`,
				value: v,
				disabled: i > maxVcpuIndex.value,
			}))
		: [],
)
// The storage unit is driven from the Disk resource's unit on the rate card (#89),
// single-sourced rather than a hardcoded "GB"; falls back to 'GB' until it loads.
const diskUnit = computed<string>(() => props.rateCard.Disk?.unit ?? 'GB')
const diskOptions = computed(() =>
	diskSteps.value.map((d, i) => ({
		label: `${formatGb(d)} ${diskUnit.value}`,
		value: d,
		disabled: i > maxDiskIndex.value,
	})),
)

function setVcpu(v: number) {
	vcpuIndex.value = indexOf(vcpuSteps.value, v)
}
function setDisk(d: number) {
	diskIndex.value = indexOf(diskSteps.value, d)
}

function priceOf(cpu: number, disk: number): number {
	if (!profile.value) return 0
	return estimateConfig(
		{
			sub_category: profileName.value,
			vcpus: cpu,
			memory_gb: ramFor(cpu, profile.value),
			disk_gb: disk,
		},
		props.rateCard,
	)
}

const overHeadroom = computed<boolean>(
	() => priceOf(vcpus.value, diskGb.value) > props.available,
)

function limitNote(label: string, price: number): string[] {
	return price > props.available
		? [`${label} · ${props.howToFit(price).reason}`]
		: []
}

const limitNotes = computed<string[]>(() => {
	if (!profile.value) return []
	if (overHeadroom.value)
		return limitNote(__('This size'), priceOf(vcpus.value, diskGb.value))

	const cpu = vcpuSteps.value[vcpuIndex.value + 1]
	const disk = diskSteps.value[diskIndex.value + 1]
	return [
		...(cpu && cpu <= maxVcpuForCapacity(profile.value, props.capacity)
			? limitNote(`${formatVcpu(cpu)} vCPU`, priceOf(cpu, diskGb.value))
			: []),
		...(disk &&
		!props.hideDisk &&
		disk <= maxDiskForCapacity(diskProfile.value!, props.capacity)
			? limitNote(
					`${formatGb(disk)} ${diskUnit.value}`,
					priceOf(vcpus.value, disk),
				)
			: []),
	]
})

function stepDisk(delta: number) {
	diskIndex.value = clamp(diskIndex.value + delta, 0, maxDiskIndex.value)
}

// Reset to each ladder's floor when the profile changes (not on first mount).
watch(profile, () => {
	vcpuIndex.value = 0
	diskIndex.value = 0
})

// Keep both sliders inside the live hard stops (clamp down only, so this converges).
watch([maxVcpuIndex, maxDiskIndex], () => {
	if (vcpuIndex.value > maxVcpuIndex.value) vcpuIndex.value = maxVcpuIndex.value
	if (diskIndex.value > maxDiskIndex.value) diskIndex.value = maxDiskIndex.value
})

watch(diskSteps, () => {
	diskIndex.value = Math.min(
		diskIndex.value,
		Math.max(0, diskSteps.value.length - 1),
	)
})

// Publish the chosen config — null while there's no priceable, in-headroom shape.
watch(
	[profile, vcpus, ram, diskGb, overHeadroom],
	() => {
		config.value =
			profile.value && !overHeadroom.value && diskGb.value > 0
				? {
						sub_category: profileName.value,
						vcpus: vcpus.value,
						memory_gb: ram.value,
						disk_gb: diskGb.value,
					}
				: null
	},
	{ immediate: true },
)

function seedIndex(ladder: number[], value: number | undefined): number {
	const i = value === undefined ? -1 : ladder.indexOf(value)
	return i < 0 ? 0 : i
}
function indexOf(ladder: number[], value: number): number {
	const i = ladder.indexOf(value)
	return i < 0 ? 0 : i
}
</script>

<template>
	<div class="space-y-4">
		<!-- Optimisation profile — only when the region offers more than one. -->
		<div v-if="profiles.length > 1" class="flex flex-wrap gap-2">
			<button
				v-for="p in profiles"
				:key="p.sub_category"
				type="button"
				class="rounded-5 border px-2.5 py-1 text-p-xs transition-colors"
				:class="
          profileName === p.sub_category
            ? 'border-outline-gray-4 bg-surface-gray-2 text-ink-gray-9'
            : 'border-outline-gray-2 text-ink-gray-6 hover:border-outline-gray-3'
        "
				@click="profileName = p.sub_category"
			>
				{{ p.sub_category }}
			</button>
		</div>

		<template v-if="profile">
			<!-- Compute: vCPU slider with the derived RAM shown as a pill. -->
			<div class="flex items-center gap-4">
				<span class="w-20 shrink-0 text-p-sm text-ink-gray-7">Compute</span>
				<Slider
					v-model="vcpuModel"
					:max="Math.max(0, maxVcpuIndex)"
					class="min-w-0 flex-1"
				/>
				<LadderSelect
					class="shrink-0"
					:options="vcpuOptions"
					:selected="vcpus"
					@select="setVcpu"
				/>
				<LadderSelect
					class="shrink-0"
					:options="ramOptions"
					:selected="vcpus"
					@select="setVcpu"
				/>
			</div>

			<!-- Storage: independent ladder slider with rung-by-rung ± steppers. -->
			<div v-if="!hideDisk" class="flex items-center gap-4">
				<span class="w-20 shrink-0 text-p-sm text-ink-gray-7">Storage</span>
				<Slider
					v-model="diskModel"
					:max="Math.max(0, maxDiskIndex)"
					class="min-w-0 flex-1"
				/>
				<button
					type="button"
					class="shrink-0 rounded-5 bg-surface-gray-2 px-3 py-1.5 text-ink-gray-7 hover:bg-surface-gray-3 disabled:opacity-50"
					:disabled="diskIndex <= 0"
					aria-label="Less storage"
					@click="stepDisk(-1)"
				>
					<span class="lucide-minus size-4" aria-hidden="true" />
				</button>
				<LadderSelect
					class="shrink-0"
					:options="diskOptions"
					:selected="diskGb"
					@select="setDisk"
				/>
				<button
					type="button"
					class="shrink-0 rounded-5 bg-surface-gray-2 px-3 py-1.5 text-ink-gray-7 hover:bg-surface-gray-3 disabled:opacity-50"
					:disabled="diskIndex >= maxDiskIndex"
					aria-label="More storage"
					@click="stepDisk(1)"
				>
					<span class="lucide-plus size-4" aria-hidden="true" />
				</button>
			</div>

			<ul
				v-if="limitNotes.length"
				class="space-y-2 text-sm leading-4 text-ink-gray-7"
			>
				<li
					v-for="note in limitNotes"
					:key="note"
					class="flex items-center gap-1.5"
				>
					<span class="lucide-lock size-3.5 shrink-0" aria-hidden="true" />
					{{ note }}
				</li>
			</ul>
			<p
				v-if="cappedByCapacity && !overHeadroom"
				class="text-p-xs text-ink-gray-5"
			>
				Sizes are limited by this region's available capacity right now.
			</p>
		</template>
	</div>
</template>
