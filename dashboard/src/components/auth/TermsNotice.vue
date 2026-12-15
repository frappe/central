<script setup lang="ts">
// Central Settings keeps the version of each page. Change it there when legal publishes a new one.
const TERMS_URL = 'https://docs.frappe.io/legal/terms/frappe-cloud-terms'
const PRIVACY_URL = 'https://docs.frappe.io/legal/policies/privacy-policy'
</script>

<template>
	<p class="text-pretty text-center text-p-sm text-ink-gray-6">
		By continuing, you agree to our
		<a
			class="whitespace-nowrap text-ink-gray-8 underline underline-offset-2 hover:text-ink-gray-9"
			:href="TERMS_URL"
			target="_blank"
			rel="noopener noreferrer"
			>Terms</a
		>
		and
		<a
			class="whitespace-nowrap text-ink-gray-8 underline underline-offset-2 hover:text-ink-gray-9"
			:href="PRIVACY_URL"
			target="_blank"
			rel="noopener noreferrer"
			>Privacy Policy</a
		>, and to receive periodic emails with updates.
	</p>
</template>
