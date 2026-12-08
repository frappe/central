import frappe
from frappe.model.naming import NamingSeries, set_new_name
from frappe.tests import IntegrationTestCase

from central.patches.v0_0.seed_own_naming_series import execute as seed_own_naming_series

PREFIXES = {"Support Access": "SUP-ACC-", "Support Session": "SUP-SES-", "Team Role": "TEAM-ROLE-"}


class TestNamingSeries(IntegrationTestCase):
	def test_each_doctype_takes_the_next_number_of_its_own_prefix(self):
		# The empty key is the counter that every `format:...{#####}` name shares.
		shared = NamingSeries(".#####")
		shared.update_counter(900)

		for doctype, prefix in PREFIXES.items():
			NamingSeries(f"{prefix}.#####").update_counter(41)
			document = frappe.new_doc(doctype)
			set_new_name(document)
			self.assertEqual(document.name, f"{prefix}00042")

		self.assertEqual(shared.get_current_value(), 900)

	def test_patch_starts_each_series_after_its_highest_used_name(self):
		series = NamingSeries("TEAM-ROLE-.#####")
		series.update_counter(0)
		frappe.get_doc(
			{"doctype": "Team Role", "name": "TEAM-ROLE-00777", "role_name": "Old Numbered", "is_system": 1}
		).db_insert()

		seed_own_naming_series()
		self.assertEqual(series.get_current_value(), 777)

		series.update_counter(900)
		seed_own_naming_series()
		self.assertEqual(series.get_current_value(), 900)
