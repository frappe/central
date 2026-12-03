/** A mail region where a team can turn mail on. It is Mailroom's region, not a server region. */
export interface MailRegion {
	code: string
	title: string
}

/** A team's Mail Tenant in one mail region, as Central holds it. */
export interface MailTenant {
	name: string
	/** The code of the mail region. */
	mail_region: string
	mail_region_title: string | null
	status: 'Pending' | 'Active' | 'Suspended'
	mail_hostname: string | null
	jmap_url: string | null
	creation: string
}

export interface Mail {
	tenants: MailTenant[]
	regions: MailRegion[]
	/** True while Mailroom cannot say which regions it serves. */
	unavailable?: boolean
}

/** A limit of 0 or null is not set: the tenant can hold any number. */
export interface MailLimits {
	max_domains: number | null
	max_accounts: number | null
	/** The storage the accounts share. With one, each account needs a storage limit. */
	max_disk_gb: number | null
	/** The storage limit a new account starts with, in GB. 0 or null is none. */
	default_disk_quota_gb: number | null
	/** The daily send limit a new account starts with, in recipients. Null until the tenant has a mail server. */
	default_daily_send_limit: number | null
	/** The daily send limits an account can take. */
	send_limits: number[]
	/** True when the team can set the send limit of an account and the default. */
	custom_send_limits: boolean
}

export interface MailUsage {
	domains: number
	accounts: number
	used_disk_bytes: number | null
	/** The storage limits of the accounts together, in GB. */
	allocated_disk_gb: number | null
}

/** A Mail Tenant as Mailroom holds it now. */
export interface MailTenantProfile {
	name: string
	mail_hostname: string | null
	jmap_url: string | null
	limits: MailLimits
	usage: MailUsage
}

export interface MailActivityDay {
	date: string
	sent: number
	failed: number
	received: number
	spam: number
}

export interface MailActivity {
	/** False while Mailroom does not count mail. */
	tracked: boolean
	days: MailActivityDay[]
}

export interface MailDnsRecordGroup {
	key: string
	label: string
	description: string
	is_mandatory: boolean
}

export interface MailDnsRecord {
	group: string
	category: string
	type: string
	host: string
	fqdn: string
	value: string
	/** Mailroom sends 0 for a record type that has none. */
	priority: number | null
	weight: number | null
	port: number | null
	ttl: number | null
	is_mandatory: boolean
	is_verified: boolean
	last_checked_at: string | null
}

export interface MailDomain {
	domain: string
	enabled: boolean
	catch_all_address: string | null
	sub_addressing: boolean
	is_verified: boolean
	last_verified_at: string | null
	created_at: string
	dns_record_groups?: MailDnsRecordGroup[]
	dns_records?: MailDnsRecord[]
}

/** The record set `verify_domain` answers. */
export interface MailDnsRecordSet {
	domain: string
	is_verified: boolean
	groups: MailDnsRecordGroup[]
	records: MailDnsRecord[]
	/** Records a resolver failure said nothing about. */
	inconclusive?: number
}

export interface MailOwnershipCheck {
	domain: string
	ownership_record: {
		type: string
		host: string
		fqdn: string
		value: string
	}
}

/** One more address that delivers to an account. */
export interface MailAlias {
	email: string
	/** False when the alias is turned off: it then takes no mail. */
	enabled: boolean
}

export interface MailAccount {
	email: string
	domain: string
	enabled: boolean
	/** A send-only account: mail that is sent to it bounces. */
	disable_receiving: boolean
	display_name: string | null
	aliases: MailAlias[]
	/** 0 means no limit. */
	disk_quota_gb: number | null
	used_disk_bytes: number | null
	send_usage?: { day: number; month: number }
	/** The most recipients the account can send to in one UTC day. */
	daily_send_limit: number | null
	created_at: string
}

export interface MailAccountPage {
	items: MailAccount[]
	total: number
}

/** An app password signs in a mail client. An API key is a Bearer token for JMAP. */
export type MailCredentialKind = 'app_password' | 'api_key'

export interface MailCredential {
	id: string
	description: string
	expires_at: string | null
	/** The only addresses and networks that can use it. Empty allows any address. */
	allowed_ips: string[]
	created_at: string
}

export interface MailCredentials {
	app_passwords: MailCredential[]
	api_keys: MailCredential[]
}

/** A credential as it is answered once, with its secret. */
export interface MintedMailCredential extends MailCredential {
	secret: string
	kind: MailCredentialKind
	email: string
}
