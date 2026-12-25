import type { VirtualMachineRow } from '@/composables/useServers'
import type { FirewallRules } from '@/lib/firewall'

export interface MetricPoint {
	time: number
	is_up: boolean
	cpu_percent: number | null
	memory_bytes: number
	disk_used_bytes: number
	disk_total_bytes: number
	disk_read_bytes_per_second: number
	disk_write_bytes_per_second: number
	received_bytes_per_second: number | null
	sent_bytes_per_second: number | null
}

export interface ServerMonitoring {
	available: boolean
	points?: MetricPoint[]
	sample_interval_seconds?: number
}

export interface MetricsRange {
	period: string
	start: string | null
	end: string | null
}

/** A team key that can sign in to one server. */
export interface ServerSSHKey {
	name: string
	title: string
	fingerprint: string
}

/** One step of a resize, in the order the resize runs them. */
export interface ResizeProgressStep {
	key: 'sent' | 'stopped' | 'applied' | 'started'
	label: string
	state: 'done' | 'current' | 'pending'
}

/** A resize in flight or failed, derived by Central from its action and the server's
 *  observed status history. Absent once the resize succeeds. */
export interface ResizeProgress {
	steps: ResizeProgressStep[]
	target: {
		vcpus: number
		memory_megabytes: number
		disk_gigabytes: number
	}
	/** When the resize was sent, or when it was asked for while it waits to be sent. */
	started_at: string
	/** The message to show a person, set only when the resize failed. */
	error: string | null
}

export interface ServerOverview {
	server: VirtualMachineRow & {
		creation: string
		/** Null for a server that Central discovered rather than created. */
		created_by: string | null
		created_by_name: string | null
		created_by_email: string | null
		plan_title: string | null
		plan_rate: number | null
		plan_currency: string | null
		plan_billing_cycle: string | null
		team_name: string
		ssh_command: string | null
		ssh_keys: ServerSSHKey[]
		/** The one-click app the server was created from, or null for any other server. */
		application: string | null
		/** The https:// address of the app's guide, or null when it has none. */
		documentation_url: string | null
		/** The hostname the regional proxy routes to port 80, or null for a Frappe server. */
		public_domain: string | null
		has_public_ipv6: boolean
		is_firewall_enabled: boolean
		is_termination_protected: boolean
		/** System Managers on the server's sites can change the team's billing. */
		allow_in_app_billing: boolean
		has_ipv4_internet: boolean
		has_wireguard_access: boolean
		/** Null until Central first reads the firewall from the region. */
		firewall_rules: FirewallRules | null
		/** The team rulesets the server uses. Empty when it has its own rules. */
		firewall_rulesets: string[]
		/** The resize in flight or failed, or null when there is none to show. */
		resize_progress: ResizeProgress | null
		/** Set only for a System Manager. */
		operator_links: {
			desk_url: string
			/** Null until the region has an Atlas URL and the server an Atlas ID. */
			atlas_url: string | null
		} | null
		region_details: {
			display_name: string | null
			provider: string | null
			country_code: string | null
			has_wireguard_gateway: boolean
		}
	}
}

export interface ServerOwner {
	team: string
	label: string
	is_read_only: boolean
}

export interface IdleSleepState {
	/** Zero means the server never sleeps. */
	sleep_after_idle_seconds: number
}

export interface UsageAlertLimits {
	/** Percent of CPU use that raises an alert. Zero turns the alert off. */
	cpu_usage_limit: number
	/** Percent of memory use that raises an alert. Zero turns the alert off. */
	memory_usage_limit: number
	/** Percent of disk use that raises an alert. Zero turns the alert off. */
	disk_space_limit: number
}

export interface RescueState {
	is_rescue_mode_enabled: boolean | null
	is_in_rescue_mode: boolean | null
}

export interface Kernel {
	id: string
	title: string
}

export interface KernelState {
	/** Null when the region can't say which kernel the server boots. */
	kernel_id: string | null
	kernels: Kernel[]
}
