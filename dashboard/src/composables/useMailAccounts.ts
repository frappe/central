import { useCall } from 'frappe-ui'
import { computed, ref } from 'vue'
import { API, method } from '@/api/methods'
import { createListViewQuery } from '@/components/common/list-view'
import { mailTenantParams } from '@/composables/useMail'
import { successToast } from '@/lib/feedback'
import { submitOrThrow } from '@/lib/frappeCall'
import { __ } from '@/lib/translate'
import type {
	MailAccount,
	MailAccountPage,
	MailCredentialKind,
	MailCredentials,
	MintedMailCredential,
} from '@/types/mail'

// Mailroom holds the accounts of a Mail Tenant and their credentials; Central keeps
// none. Call these in the setup of a component that is keyed by the tenant.

export interface NewMailAccount {
	email: string
	display_name?: string
}

export interface NewMailCredential {
	kind: MailCredentialKind
	description: string
	expires_at?: string
	allowed_ips?: string[]
}

export interface MailAccountChanges {
	display_name?: string
	disk_quota_gb?: number
	daily_send_limit?: number
	disable_receiving?: boolean
	enabled?: boolean
}

/** One page of a Mail Tenant's accounts, by address. Mailroom searches and pages, so
 *  `query` drives the request. Nothing loads until `reload` is called once. */
export const useMailAccounts = (tenant: string) => {
	const scope = mailTenantParams(tenant)
	const query = ref(createListViewQuery({ pageSize: 20 }))

	const listCall = useCall<
		MailAccountPage,
		ReturnType<typeof scope> & {
			search: string
			domain: string
			start: number
			limit: number
		}
	>({
		url: method(API.mailAccounts),
		params: () => ({
			...scope(),
			search: query.value.search.trim(),
			domain: query.value.filters.domain ?? '',
			start: (query.value.page - 1) * query.value.pageSize,
			limit: query.value.pageSize,
		}),
		immediate: false,
		refetch: true,
	})

	const createCall = useCall<
		MailAccount,
		ReturnType<typeof scope> & NewMailAccount
	>({ url: method(API.createMailAccount), method: 'POST', immediate: false })

	return {
		query,
		accounts: computed(() => listCall.data?.items ?? []),
		total: computed(() => listCall.data?.total ?? 0),
		loading: computed(() => listCall.loading),
		error: computed(() => listCall.error),
		reload: () => listCall.reload(),

		/** Create an account with the defaults of the tenant. It has no password: it signs in
		 *  with a credential. */
		createAccount: async (account: NewMailAccount): Promise<MailAccount> => {
			await submitOrThrow(createCall, { ...scope(), ...account })
			successToast(__('{0} created', [account.email]))
			return createCall.data!
		},
	}
}

/** One account with its aliases, app passwords and API keys, and what changes them. */
export const useMailAccount = (tenant: string, email: string) => {
	const scope = mailTenantParams(tenant)
	const accountScope = () => ({ ...scope(), email })
	type AccountScope = ReturnType<typeof accountScope>

	const accountCall = useCall<MailAccount, AccountScope>({
		url: method(API.mailAccount),
		params: accountScope,
	})
	const credentialsCall = useCall<MailCredentials, AccountScope>({
		url: method(API.mailCredentials),
		params: accountScope,
	})

	const post = <TData, TParams extends object>(path: string) =>
		useCall<TData, TParams>({
			url: method(path),
			method: 'POST',
			immediate: false,
		})
	const updateCall = post<MailAccount, AccountScope & MailAccountChanges>(
		API.updateMailAccount,
	)
	const deleteCall = post<{ email: string }, AccountScope>(
		API.deleteMailAccount,
	)
	type AliasScope = AccountScope & { alias: string }
	const addAliasCall = post<MailAccount, AliasScope>(API.addMailAlias)
	const removeAliasCall = post<MailAccount, AliasScope>(API.removeMailAlias)
	const mintCall = post<
		Omit<MintedMailCredential, 'kind' | 'email'>,
		AccountScope & NewMailCredential
	>(API.createMailCredential)
	const revokeCall = post<
		{ id: string },
		AccountScope & { kind: MailCredentialKind; id: string }
	>(API.deleteMailCredential)

	return {
		account: computed(() => accountCall.data),
		loading: computed(() => accountCall.loading && !accountCall.data),
		error: computed(() => accountCall.error),
		reload: () => accountCall.reload(),

		credentials: computed(() => credentialsCall.data),
		credentialsLoading: computed(
			() => credentialsCall.loading && !credentialsCall.data,
		),
		credentialsError: computed(() => credentialsCall.error),
		reloadCredentials: () => credentialsCall.reload(),

		updateAccount: async (changes: MailAccountChanges): Promise<void> => {
			await submitOrThrow(updateCall, { ...accountScope(), ...changes })
			await accountCall.reload()
		},

		deleteAccount: async (): Promise<void> => {
			await submitOrThrow(deleteCall, accountScope())
			successToast(__('{0} deleted', [email]))
		},

		/** Add one more address that delivers to the account. */
		addAlias: async (alias: string): Promise<void> => {
			await submitOrThrow(addAliasCall, { ...accountScope(), alias })
			await accountCall.reload()
			successToast(__('{0} added', [alias]))
		},

		removeAlias: async (alias: string): Promise<void> => {
			await submitOrThrow(removeAliasCall, { ...accountScope(), alias })
			await accountCall.reload()
			successToast(__('{0} removed', [alias]))
		},

		/** Mint an app password or an API key. Its secret is answered only here. */
		createCredential: async (
			credential: NewMailCredential,
		): Promise<MintedMailCredential> => {
			await submitOrThrow(mintCall, { ...accountScope(), ...credential })
			await credentialsCall.reload()
			return { ...mintCall.data!, kind: credential.kind, email }
		},

		revokeCredential: async (
			kind: MailCredentialKind,
			id: string,
		): Promise<void> => {
			await submitOrThrow(revokeCall, { ...accountScope(), kind, id })
			await credentialsCall.reload()
		},
	}
}
