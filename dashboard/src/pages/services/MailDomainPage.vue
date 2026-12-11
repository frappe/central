<script setup lang="ts">
import { computed } from 'vue'
import { useRoute } from 'vue-router'
import DomainDetail from '@/components/services/mail/DomainDetail.vue'
import MailDetailPage from '@/components/services/mail/MailDetailPage.vue'
import { useCapabilities } from '@/composables/useCapabilities'

const route = useRoute()
const { canManageMail } = useCapabilities()

const domain = computed(() => String(route.params.domain))
</script>

<template>
	<MailDetailPage v-slot="{ tenant }">
		<DomainDetail
			:key="`${tenant.name} ${domain}`"
			:tenant="tenant"
			:name="domain"
			:can-manage="canManageMail"
		/>
	</MailDetailPage>
</template>
