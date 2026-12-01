import frappe

# Revenue by Region, Machine Profitability, Metal Capacity and Credit Book replace these.
RETIRED = (
	"Cluster-wise Revenue",
	"Atlas-based Revenue",
	"Metal Server Profitability",
	"Bare Metal ROI",
	"Region Capacity",
	"Bare Metal Capacity",
	"Team Credit Balance",
)


def execute():
	for report in RETIRED:
		frappe.delete_doc("Report", report, force=True, ignore_missing=True)
