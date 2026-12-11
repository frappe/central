<script setup lang="ts">
import { computed } from 'vue'
import { useRoute } from 'vue-router'
import AccountDetail from '@/components/services/mail/AccountDetail.vue'
import MailDetailPage from '@/components/services/mail/MailDetailPage.vue'
import { useCapabilities } from '@/composables/useCapabilities'

const route = useRoute()
const { canManageMail } = useCapabilities()

const email = computed(() => String(route.params.email))
</script>

<template>
	<MailDetailPage v-slot="{ tenant }">
		<AccountDetail
			:key="`${tenant.name} ${email}`"
			:tenant="tenant"
			:email="email"
			:can-manage="canManageMail"
		/>
	</MailDetailPage>
</template>
