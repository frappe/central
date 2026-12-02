<script setup lang="ts">
import { Avatar, Button } from 'frappe-ui'
import { formatDate } from '@/lib/format'
import { __ } from '@/lib/translate'
import type { PartnerLink } from '@/types/api'

interface PartnerSummaryCardProps {
	link: PartnerLink
}

const props = defineProps<PartnerSummaryCardProps>()

function openMail(): void {
	const email = props.link.partner_contact?.email
	if (email) window.open(`mailto:${email}`)
}
</script>

<template>
	<section class="rounded-6 border border-outline-gray-2 p-4">
		<div class="flex flex-wrap items-center gap-3">
			<Avatar
				:image="link.partner_logo ?? undefined"
				:label="link.partner_name"
				size="2xl"
				shape="square"
			/>
			<div class="min-w-0 flex-1 basis-48">
				<p class="truncate text-base-medium text-ink-gray-9">
					{{ link.partner_name }}
				</p>
				<p class="mt-0.5 text-p-sm text-ink-gray-5">
					{{ __('Partner since {0}', [formatDate(link.linked_on)]) }}
				</p>
			</div>
			<Button
				v-if="link.partner_contact"
				icon-left="lucide-mail"
				:label="__('Email')"
				@click="openMail"
			/>
		</div>
		<div
			v-if="link.partner_contact"
			class="mt-4 flex flex-wrap items-center gap-x-5 gap-y-1.5 border-t border-outline-gray-1 pt-3 text-p-sm text-ink-gray-7"
		>
			<span class="flex min-w-0 items-center gap-1.5">
				<span class="lucide-user size-3.5 text-ink-gray-5" aria-hidden="true" />
				{{ link.partner_contact.name }}
			</span>
			<span class="flex min-w-0 items-center gap-1.5 break-all">
				<span
					class="lucide-at-sign size-3.5 shrink-0 text-ink-gray-5"
					aria-hidden="true"
				/>
				{{ link.partner_contact.email }}
			</span>
		</div>
	</section>
</template>
