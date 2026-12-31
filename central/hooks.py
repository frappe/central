app_name = "central"
app_title = "Central"
app_publisher = "frappe"
app_description = "The one stop console for Frappe Cloud"
app_email = "developers@frappe.io"
app_license = "agpl-3.0"

fixtures = [
	"Capability",
	# The trust-tier ladder (Beginner → Elite) with per-currency spend caps and
	# promotion thresholds — reference data every team's caps resolve against.
	"Trust Tier Level",
	{"dt": "Team Role", "filters": [["is_system", "=", 1]]},
	# Warpgate signs in through the Central OpenID Connect provider and checks the Atlas roles.
	# Product Operators create and edit products; only System Managers delete them.
	# Staff Viewers read Team, Site, Virtual Machine and the records the product dashboards use.
	# Support Operators read Team, Site and Virtual Machine, and open support sessions. Mail
	# Operators run the mail records. Frappe Staff marks a colleague and grants nothing.
	# Every role except Central User needs two-factor authentication.
	{
		"dt": "Role",
		"filters": [
			[
				"name",
				"in",
				[
					"Central User",
					"Atlas Host Access",
					"Atlas Warpgate Admin",
					"Product Operator",
					"Staff Viewer",
					"Support Operator",
					"Mail Operator",
					"Frappe Staff",
				],
			]
		],
	},
	"Notification Event Type",
]

email_css = ["/assets/central/css/email.css"]

# The TypeScript UI owns the product route.
website_route_rules = [
	{"from_route": "/dashboard/<path:app_path>", "to_route": "dashboard"},
]

# Central is a website application. Portal users land in the console; Desk stays
# reserved for users whose roles explicitly grant desk access.
website_user_home_page = "dashboard"

# Apps
# ------------------

required_apps = ["cloudtoolkit"]

add_to_apps_screen = [
	{
		"name": "central",
		"logo": "/assets/central/logo.svg",
		"title": "Central",
		"route": "/desk/central",
	}
]

# Includes in <head>
# ------------------

# include js, css files in header of desk.html
# app_include_css = "/assets/central/css/central.css"
# app_include_js = "/assets/central/js/central.js"

# include js, css files in header of web template
# web_include_css = "/assets/central/css/central.css"
# web_include_js = "/assets/central/js/central.js"

# include custom scss in every website theme (without file extension ".scss")
# website_theme_scss = "central/public/scss/website"

# include js, css files in header of web form
# webform_include_js = {"doctype": "public/js/doctype.js"}
# webform_include_css = {"doctype": "public/css/doctype.css"}

# include js in page
# page_js = {"page" : "public/js/file.js"}

# include js in doctype views
# doctype_js = {"doctype" : "public/js/doctype.js"}
doctype_js = {
	"Billing Profile": "public/js/accounting_sync.js",
	"Credit Ledger Entry": "public/js/accounting_sync.js",
	"Invoice": "public/js/accounting_sync.js",
}
# doctype_list_js = {"doctype" : "public/js/doctype_list.js"}
# doctype_tree_js = {"doctype" : "public/js/doctype_tree.js"}
# doctype_calendar_js = {"doctype" : "public/js/doctype_calendar.js"}

# Svg Icons
# ------------------
# include app icons in desk
# app_include_icons = "central/public/icons.svg"

# Home Pages
# ----------

# application home page (will override Website Settings)
# home_page = "login"

# website user home page (by Role)
# role_home_page = {
# 	"Role": "home_page"
# }

# Generators
# ----------

# automatically create page for each record of this doctype
# website_generators = ["Web Page"]

# automatically load and sync documents of this doctype from downstream apps
# importable_doctypes = [doctype_1]

# Jinja
# ----------

# add methods and filters to jinja environment
jinja = {
	# The body of the Webhook that carries a team's tier to Grove (AI Settings).
	"methods": ["central.services.ai.get_team_limits"],
}

# Installation
# ------------

# before_install = "central.install.before_install"
# Seed the catalog taxonomy masters (Plan Category / Sub-Category / Resource Type) on a
# fresh install — patches are skipped on fresh installs, so the seed can't live only
# there. Idempotent (ADR 0007).
#
# `ensure_constraints` is here for exactly the same reason: a CHECK constraint declared
# only in a patch would exist on migrated sites and be silently ABSENT on fresh ones.
# The money invariants are a property of the schema, not of a site's history (ADR 0018).
after_install = [
	"central.infrastructure.doctype.blocked_domain.blocked_domain.seed_regional_domains",
	"central.infrastructure.doctype.image_offering.image_offering.ensure_default_offerings",
	"central.billing.catalog.taxonomy_setup.ensure_catalog_masters",
	"central.services.doctype.service.service.ensure_services",
	"central.billing.revenue.public_ipv4.start_on_install",
	"central.billing.settings.ensure_snapshot_settings",
	"central.billing.settings.ensure_growth_levels",
	"central.billing.platform.constraints.ensure_constraints",
	"central.billing.settings.ensure_welcome_credit_amounts",
	"central.billing.settings.ensure_minimum_invoice_amounts",
	"central.billing.gateways.setup.ensure_gateway_records",
	"central.integrations.email_oauth.setup.ensure_email_oauth_providers",
	"central.billing.navigation.ensure_workspace_sidebars",
]

# Uninstallation
# ------------

# before_uninstall = "central.uninstall.before_uninstall"
# after_uninstall = "central.uninstall.after_uninstall"

# Integration Setup
# ------------------
# To set up dependencies/integrations with other apps
# Name of the app being installed is passed as an argument

# before_app_install = "central.utils.before_app_install"
# after_app_install = "central.utils.after_app_install"

# Integration Cleanup
# -------------------
# To clean up dependencies/integrations with other apps
# Name of the app being uninstalled is passed as an argument

# before_app_uninstall = "central.utils.before_app_uninstall"
# after_app_uninstall = "central.utils.after_app_uninstall"

# Build
# ------------------
# To hook into the build process

# after_build = "central.build.after_build"

# Desk Notifications
# ------------------
# See frappe.core.notifications.get_notification_config

# notification_config = "central.notifications.get_notification_config"

# Permissions
# -----------
# Permissions evaluated in scripted ways

# permission_query_conditions = {
# 	"Event": "frappe.desk.doctype.event.event.get_permission_query_conditions",
# }
#
# has_permission = {
# 	"Event": "frappe.desk.doctype.event.event.has_permission",
# }

persistent_cache_keys = ["deploy-log:*"]

# Document Events
# ---------------
# Hook on document methods and events

doc_events = {
	"Notification Log": {
		"after_insert": "central.notification.failed_email.email_admins_when_owner_email_fails",
	},
	"User": {
		"validate": [
			"central.users.validate_user_image",
			"central.identity.staff_access.require_two_factor",
		],
		"after_insert": "central.users.grant_central_user_role",
		"before_validate": "central.identity.staff_credentials.revoke_on_new_password",
		"validate_reset_password": "central.identity.staff_credentials.revoke_on_password_reset",
		"on_update": [
			"central.infrastructure.doctype.wireguard_device.wireguard_device.remove_disabled_user_devices",
			"central.infrastructure.doctype.warpgate_access.warpgate_access.end_lost_access",
			"central.identity.api_access.end_sessions_on_staff_access",
			"central.identity.staff_credentials.revoke_on_staff_access",
		],
	},
	"Activity Log": {
		"before_insert": "central.users.add_sign_in_method",
	},
	# Frappe keeps the mark of a finished authenticator setup here, for both sign-in pages.
	"DefaultValue": {
		"after_insert": "central.identity.two_factor.notify_authenticator_setup",
	},
	"OAuth Client": {
		"before_insert": "central.oidc.validate_registered_client",
	},
	# A Billing Profile's level reaches Grove by the Webhook AI Settings keeps, with retries.
	"Trust Tier Level": {
		# A level's renamed label renames the Tier at Grove.
		"on_update": "central.services.ai.on_level_update",
	},
	"Payment Method": {
		"on_update": "central.signups.credit.on_payment_method_update",
	},
	# Money records change only through billing code (central/billing/platform/records.py).
	**{
		doctype: {
			"validate": "central.billing.platform.records.refuse_manual_edit",
			"on_trash": "central.billing.platform.records.refuse_manual_delete",
		}
		for doctype in (
			"Invoice",
			"Payment Attempt",
			"Refund",
			"Payment Dispute",
			"Credit Ledger Entry",
			"Credit Wallet",
			"Credit Transfer",
			"Usage Day",
			"Usage Month",
			"Usage Rollup",
			"Usage Report",
			"Usage Segment",
			"Webhook Event",
			"Billing Event",
			"Top-up Order",
		)
	},
	# Activity feed. Frappe writes a Version for each save of a tracked DocType, and the feed
	# keeps the fields that central/central/doctype/activity_event/tracked.py lists.
	"Version": {
		"after_insert": "central.central.doctype.activity_event.activity_event.record_version",
	},
	# A Version records no creation and no deletion, so these DocTypes record both themselves.
	"VM Snapshot": {
		"after_insert": "central.central.doctype.activity_event.activity_event.record_created",
		"on_trash": "central.central.doctype.activity_event.activity_event.record_deleted",
	},
	"Site": {
		"after_insert": "central.central.doctype.activity_event.activity_event.record_created",
		"on_trash": "central.central.doctype.activity_event.activity_event.record_deleted",
	},
	"Site Domain": {
		"after_insert": "central.central.doctype.activity_event.activity_event.record_created",
		"on_trash": "central.central.doctype.activity_event.activity_event.record_deleted",
	},
	"Team": {
		"after_insert": "central.central.doctype.activity_event.activity_event.record_created",
		"on_trash": "central.central.doctype.activity_event.activity_event.record_deleted",
	},
	"Team Role": {
		"after_insert": "central.central.doctype.activity_event.activity_event.record_created",
		"on_trash": "central.central.doctype.activity_event.activity_event.record_deleted",
	},
	"Team Invitation": {
		"after_insert": "central.central.doctype.activity_event.activity_event.record_created",
		"on_trash": "central.central.doctype.activity_event.activity_event.record_deleted",
	},
	"Team SSH Key": {
		"after_insert": "central.central.doctype.activity_event.activity_event.record_created",
		"on_trash": "central.central.doctype.activity_event.activity_event.record_deleted",
	},
	"API Key": {
		"after_insert": "central.central.doctype.activity_event.activity_event.record_created",
		"on_trash": "central.central.doctype.activity_event.activity_event.record_deleted",
	},
	"WireGuard Device": {
		"after_insert": "central.central.doctype.activity_event.activity_event.record_created",
		"on_trash": "central.central.doctype.activity_event.activity_event.record_deleted",
	},
}

# Scheduled Tasks
# ---------------

scheduler_events = {
	"cron": {
		"* * * * *": [
			"central.integrations.resource_actions.recover_requests",
			"central.infrastructure.doctype.warpgate_access.warpgate_access.revoke_ended_access",
			"central.integrations.datum.publish_logs",
			"central.integrations.metrics.publish_metrics",
			# A new server's Pilot can refuse the rename for its first seconds.
			"central.infrastructure.doctype.site.site.poll_site_renames",
			"central.infrastructure.doctype.site.site.retry_refused_renames",
		],
		"*/10 * * * *": [
			# Repair observed state through scoped regional reads.
			"central.integrations.servers.reconcile",
			"central.infrastructure.doctype.virtual_machine.backup_key.settle_pending_backup_keys",
			"central.infrastructure.doctype.region.cargo_connection.register_pending_cargo",
		],
		# 09:00 system time (Asia/Kolkata): remind INR teams to top up before the payment date.
		"0 9 * * *": ["central.billing.payments.top_up_reminders.run_top_up_reminders"],
		# 17:30 IST is 12:00 UTC: Central samples each bucket once a day to check what Cargo pushes.
		"30 17 * * *": ["central.billing.revenue.usage_checks.sample_storage"],
		# 05:00 IST: a dry run of the next billing run, ready before the working day starts.
		"0 5 * * *": ["central.billing.projection.batch.start_next_run"],
		# 14:00 IST is 08:30 UTC: the trial emails reach most customers in their working day.
		# Each email goes once, so the 15:00 run only retries a trial whose step failed at 14:00.
		"0 14,15 * * *": ["central.signups.trial.send_trial_emails"],
		# 07:30 IST is 02:00 UTC: yesterday has closed and Grove's late commits have landed.
		"30 7 * * *": ["central.billing.revenue.usage_checks.check_yesterday"],
		# 08:00 IST on the 1st: usage days are UTC, and the UTC month closes at 05:30 IST.
		"0 8 1 * *": ["central.billing.revenue.invoicing.draft_monthly_invoices"],
		# 23:45 IST: the last write of a month is its month-end state.
		"45 23 * * *": [
			"central.billing.doctype.billing_month_snapshot.billing_month_snapshot.record_snapshots",
			"central.billing.doctype.customer_month.customer_month.record_customer_months",
			"central.billing.doctype.metal_server_day.metal_server_day.record_metal_server_days",
		],
		"*/5 * * * *": [
			# Credit a recent top-up whose callback and webhook are late.
			"central.billing.payments.reconciliation.reconcile_recent_top_up_orders",
			# Retry proxy routes that failed or never ran, up to the attempt limit.
			"central.infrastructure.doctype.site_domain.site_domain.retry_failed",
			"central.infrastructure.doctype.site.site.record_ready_sites",
			"central.infrastructure.doctype.vm_snapshot.vm_snapshot.sync_pending_snapshots",
			"central.infrastructure.doctype.frappemail_service.frappemail_service.refill_mailboxes",
			"central.services.doctype.ai_trial_key.ai_trial_key.refill_trial_keys",
			"central.infrastructure.doctype.wireguard_device.wireguard_device.remove_pending_devices",
			"central.signups.crm_leads.sync_crm_leads",
		],
	},
	# Maintenance jobs run once per period at a time Frappe spreads across sites.
	"hourly_maintenance": [
		"central.infrastructure.doctype.vm_snapshot.vm_snapshot.delete_expired_snapshots",
	],
	"daily_maintenance": ["central.signups.crm_leads.retry_failed_crm_calls"],
	"daily_long": [
		"central.infrastructure.doctype.vm_snapshot.vm_snapshot.take_automatic_snapshots",
		"central.infrastructure.doctype.github_connection.daily_checks.run",
		"central.billing.ingester.gst_state_backfill.record_missing_gst_states",
	],
	"daily": [
		"central.billing.payments.mandate_status.recheck_mandate_tokens",
		"central.identity.doctype.team_invitation.team_invitation.expire_pending_invitations",
		"central.signups.trial.run_trials",
		"central.signups.backup.delete_expired_backups",
		"central.infrastructure.doctype.site_domain.site_domain.release_held_routes",
		"central.billing.revenue.dunning.run_dunning",
		"central.billing.payments.charges.cleanup_payment_logs",
		"central.billing.projection.batch.prune",
		"central.billing.payments.emandate.run_emandate_cycle",
		"central.billing.catalog.subscriptions.backfill_missing_subscriptions",
		"central.billing.payments.settlement.run_billing_details_reminder",
		"central.billing.revenue.credits.run_credit_expiry",
		"central.billing.revenue.gst_status.run_gst_status_refresh",
		"central.billing.ingester.customer.sync_pending_profiles",
		"central.billing.ingester.advance.sync_pending_advances",
		"central.billing.revenue.usage_ledger.fill_missing_days",
		"central.billing.revenue.usage_corrections.write_off_expired",
		"central.billing.revenue.usage_retention.prune_old_months",
		"central.billing.revenue.usage_retention.prune_reports",
		"central.billing.revenue.usage_retention.sample_report_bodies",
		"central.services.doctype.deleted_bucket.deleted_bucket.prune_deleted_buckets",
		"central.billing.platform.invariants.run_invariant_audit",
		"central.billing.payments.reconciliation.recheck_completed_refunds",
	],
	"hourly": [
		"central.identity.doctype.support_access.support_access.expire_support_access",
		"central.billing.revenue.invoicing.collect_due_invoices",
		"central.billing.doctype.credit_transfer.credit_transfer.process_due_transfers",
		"central.billing.revenue.storage_bridge.read_storage_usage",
		"central.billing.revenue.grove_bridge.read_ai_usage",
		"central.services.ai.alert_keys_near_cap",
		"central.billing.revenue.usage_recount.recount_changed",
		"central.billing.payments.collection.collect_on_payment_date",
		"central.billing.ingester.erpnext_sync.retry_failed_syncs",
		"central.billing.payments.reconciliation.run_reconciliation",
		"central.billing.payments.webhooks.retry_failed_webhooks",
		"central.billing.payments.setup_expiry.expire_unfinished_setups",
		"central.billing.payments.setup_expiry.retry_unfinished_releases",
		"central.billing.payments.mandate_refunds.refund_owed_authorisations",
		"central.billing.platform.alerts.run_operator_alerts",
		"central.signups.alerts.alert_failed_signups",
		"central.infrastructure.doctype.pilot_credential.token_lifetime.enforce_token_lifetime",
		"central.notification.digest.send_due_digests",
	],
	"monthly": [
		"central.billing.payments.payments.expire_payment_methods",
	],
}

after_migrate = [
	"central.infrastructure.doctype.blocked_domain.blocked_domain.seed_regional_domains",
	"central.billing.catalog.taxonomy_setup.ensure_catalog_masters",
	"central.services.doctype.service.service.ensure_services",
	"central.billing.settings.ensure_snapshot_settings",
	"central.billing.settings.ensure_growth_levels",
	"central.billing.platform.constraints.ensure_constraints",
	"central.billing.gateways.setup.ensure_gateway_records",
	"central.integrations.email_oauth.setup.ensure_email_oauth_providers",
	"central.billing.navigation.ensure_workspace_sidebars",
	# The Webhook that carries a team's tier to Grove, so an edit to its spec rolls out.
	"central.services.doctype.ai_settings.ai_settings.sync_webhook",
	"central.investigator.knowledge.load_knowledge_bases_after_migrate",
	"central.identity.staff_access.ensure_staff_role_profiles",
	"central.users.ensure_system_manager_two_factor",
]

# Usage Segment subjects: each subject doctype names the module that tells the segment ledger
# when its subjects were billed and which of them a team's draft bills. The module defines
# billed_windows(subjects, before) and team_subjects(team); see revenue/usage_segments.py.
billing_segment_subjects = {
	"Virtual Machine": "central.billing.revenue.public_ipv4",
}

# Testing
# -------

# Frappe v17 gives new users a random ID. The tests still create users by email and use it as the ID.
email_as_user_id_in_tests = True

# Tests run on a fresh site (patches skipped), so seed the taxonomy masters the test
# fixtures depend on — and apply the money constraints — before the suite runs.
before_tests = [
	"central.billing.catalog.taxonomy_setup.ensure_catalog_masters",
	"central.services.doctype.service.service.ensure_services",
	"central.billing.settings.ensure_snapshot_settings",
	"central.billing.settings.ensure_growth_levels",
	"central.billing.platform.constraints.ensure_constraints",
	"central.billing.settings.ensure_welcome_credit_amounts",
	"central.billing.gateways.setup.ensure_gateway_records",
	"central.integrations.email_oauth.setup.ensure_email_oauth_providers",
	"central.billing.navigation.ensure_workspace_sidebars",
	"central.identity.staff_access.ensure_staff_role_profiles",
]

# Extend DocType Class
# ------------------------------
#
# Specify custom mixins to extend the standard doctype controller.
# extend_doctype_class = {
# 	"Task": "central.custom.task.CustomTaskMixin"
# }
extend_doctype_class = {
	"Personal Data Deletion Request": ["central.identity.account_deletion.AccountDeletionRequest"],
}

# Website Users may call only the whitelisted methods that set allow_website_user or allow_guest.
enforce_website_user_check = True

# Overriding Methods
# ------------------------------
#
# override_whitelisted_methods = {
# 	"frappe.desk.doctype.event.event.get_events": "central.event.get_events"
# }
override_whitelisted_methods = {
	"frappe.realtime.has_permission": "central.permissions.realtime_has_permission",
	"frappe.twofactor.reset_otp_secret": "central.identity.staff_credentials.reset_otp_secret",
}
#
# each overriding function accepts a `data` argument;
# generated from the base implementation of the doctype dashboard,
# along with any modifications made in other Frappe apps
# override_doctype_dashboards = {
# 	"Task": "central.task.get_dashboard_data"
# }
override_doctype_dashboards = {
	"Currency": "central.billing.api.dashboard_overrides.currency_dashboard",
}

# exempt linked doctypes from being automatically cancelled
#
# auto_cancel_exempted_doctypes = ["Auto Repeat"]

# Ignore links to specified DocTypes when deleting documents
# -----------------------------------------------------------

# An event outlives the resource it describes.
ignore_links_on_delete = ["Activity Event"]

# Request Events
# ----------------
before_request = ["central.oidc.take_client_credentials"]
after_request = ["central.integrations.metrics.count_request"]

# The OpenID Connect discovery document of the Central issuer, and affiliate links at /r/<code>.
page_renderer = ["central.oidc.DiscoveryPage", "central.signups.affiliate_link.AffiliateLinkPage"]

# Job Events
# ----------
# before_job = ["central.utils.before_job"]
# after_job = ["central.utils.after_job"]

# User Data Protection
# --------------------

user_data_fields = [
	{"doctype": "Team Invitation", "filter_by": "email", "redact_fields": ["email"]},
]

# Authentication and authorization

# Team-scoped billing records: operators only; customers use the billing API.
_BILLING_TEAM_RECORDS = (
	"Billing Event",
	"Billing Notification Log",
	"Billing Profile",
	"Billing Projection Summary",
	"Billing Run Team",
	"Billing Scenario",
	"Billing Waiver",
	"Commitment",
	"Credit Ledger Entry",
	"Credit Transfer",
	"Credit Wallet",
	"Customer Month",
	"Entitlement Token",
	"Gateway Customer",
	"Invoice",
	"Payment Attempt",
	"Payment Dispute",
	"Payment Method",
	"Project",
	"Refund",
	"Subscription",
	"Subscription Change",
	"Tax Profile",
	"Top-up Order",
	"Usage Month",
	"Usage Rollup",
	"Usage Segment",
)

permission_query_conditions = {
	"Team SSH Key": "central.permissions.team_ssh_key_query_conditions",
	"WireGuard Device": "central.permissions.wireguard_device_query_conditions",
	"Firewall Ruleset": "central.permissions.firewall_ruleset_query_conditions",
	"Virtual Machine": "central.permissions.server_query_conditions",
	"Pilot Credential": "central.permissions.pilot_credential_query_conditions",
	"Resource Action": "central.permissions.resource_action_query_conditions",
	"Site": "central.permissions.site_query_conditions",
	"Site Domain": "central.permissions.site_domain_query_conditions",
	"Team": "central.permissions.team_query_conditions",
	"Team Invitation": "central.permissions.team_invitation_query_conditions",
	"Team Notification": "central.permissions.team_notification_query_conditions",
	"Activity Event": "central.permissions.activity_event_query_conditions",
	"Support Session": "central.permissions.support_session_query_conditions",
	"Support Access": "central.permissions.support_access_query_conditions",
	"Team Role": "central.permissions.team_role_query_conditions",
	"Notification Digest Setting": "central.permissions.notification_digest_setting_query_conditions",
	"Team Service": "central.permissions.team_service_query_conditions",
	"Team Mail Tenant": "central.permissions.team_mail_tenant_query_conditions",
	"User Notification Preference": "central.permissions.user_notification_preference_query_conditions",
	"API Key": "central.permissions.api_key_query_conditions",
	"VM Snapshot": "central.permissions.vm_snapshot_query_conditions",
	"Deploy App": "central.permissions.deploy_app_query_conditions",
	"Deploy Request": "central.permissions.deploy_request_query_conditions",
	**dict.fromkeys(_BILLING_TEAM_RECORDS, "central.permissions.billing_record_query_conditions"),
}

has_permission = {
	"Team SSH Key": "central.permissions.team_ssh_key_has_permission",
	"WireGuard Device": "central.permissions.wireguard_device_has_permission",
	"Firewall Ruleset": "central.permissions.firewall_ruleset_has_permission",
	"Virtual Machine": "central.permissions.server_has_permission",
	"Pilot Credential": "central.permissions.pilot_credential_has_permission",
	"Resource Action": "central.permissions.resource_action_has_permission",
	"Site": "central.permissions.site_has_permission",
	"Site Domain": "central.permissions.site_domain_has_permission",
	"Team": "central.permissions.team_has_permission",
	"Team Invitation": "central.permissions.team_invitation_has_permission",
	"Team Notification": "central.permissions.team_notification_has_permission",
	"Activity Event": "central.permissions.activity_event_has_permission",
	"Support Session": "central.permissions.support_session_has_permission",
	"Support Access": "central.permissions.support_access_has_permission",
	"Team Role": "central.permissions.team_role_has_permission",
	"Notification Digest Setting": "central.permissions.has_notification_digest_setting_permission",
	"Team Service": "central.permissions.team_service_has_permission",
	"Team Mail Tenant": "central.permissions.team_mail_tenant_has_permission",
	"User Notification Preference": "central.permissions.user_notification_preference_has_permission",
	"API Key": "central.permissions.api_key_has_permission",
	"VM Snapshot": "central.permissions.vm_snapshot_has_permission",
	"Deploy App": "central.permissions.deploy_app_has_permission",
	"Deploy Request": "central.permissions.deploy_request_has_permission",
	**dict.fromkeys(_BILLING_TEAM_RECORDS, "central.permissions.billing_record_has_permission"),
}

# --------------------------------

# Narrows a request signed with an API Key to its team, scopes and methods, keeps staff accounts
# on the staff networks, then keeps customers and guests on Central's own API methods.
auth_hooks = [
	"central.identity.doctype.api_key.api_key.authenticate",
	"central.identity.api_access.validate_staff_network",
	"central.identity.api_access.validate_request",
]

# Automatically update python controller files with type annotations for this app.
export_python_type_annotations = True

# Require all whitelisted methods to have type annotations
require_type_annotated_api_methods = True

# Days Log Settings keeps a record before its daily clean-up drops it.
default_log_clearing_doctypes = {
	"Activity Event": 365,
	"AI Trial Key": 30,
}

# Translation
# ------------
# List of apps whose translatable strings should be excluded from this app's translations.
# ignore_translatable_strings_from = []

flow_agents = ["central.investigator.agents.get_agents"]
