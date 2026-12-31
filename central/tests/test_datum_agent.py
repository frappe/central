import os
import shutil
import subprocess
from pathlib import Path
from unittest import skipUnless

from frappe.tests import UnitTestCase

import central

ROLE_FILE = Path(central.__file__).parent / "integrations/datum_agent/web_logs.yaml"


class TestDatumAgentRole(UnitTestCase):
	@skipUnless(shutil.which("vector"), "needs the vector binary")
	def test_the_role_file_passes_its_vector_tests(self) -> None:
		variables = {
			"PRODUCT": "central",
			"BENCH_LOGS": "/logs",
			"DATUM_ENDPOINT": "https://datum.test",
			"DATUM_TOKEN": "token",
		}
		subprocess.run(
			["vector", "test", "--dangerously-allow-env-var-interpolation", str(ROLE_FILE)],
			env=os.environ | variables,
			check=True,
		)
