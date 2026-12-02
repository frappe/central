# Central background work is late

Central does work that customers wait for, but that no request shows. The alert key names the check.

| Alert key | Check |
| --- | --- |
| `billing-run-open-seconds` | A Billing Run is not Complete after 1 day, and it has an invoice to issue or a team that failed to draft. Open the Billing Run Team list and filter **Outcome** = Failed, then read **Reason**. Open the Invoice list and filter Outstanding invoices of the period without a **Due Date**. Invoices held for **Billing Details** wait for the customer and do not raise this alert. |
| `route-pending-seconds:<type>`, `routes-failed-in-1h:<type>` | Open the Site Domain list. Filter by Pending or Failed. Check the proxy of the region. |
| `automatic-snapshots-failed-today`, `snapshot-pending-seconds` | Open the VM Snapshot list. Read **Error Detail**. Check the Atlas of the region. |
| `emails-failed-in-1h`, `email-waiting-seconds` | Open the Email Queue list. Read the error. Check the outgoing Email Account. |
| `job-late-seconds:<job>` | The scheduler or the workers stopped. Run `bench --site <site> doctor`. |
| `queued-jobs:<queue>`, `jobs-failed-in-1h:<queue>` | Open RQ Job in Desk. Read the failed jobs. Add workers when the queue only grows. |
| `invoice-sync` (Low) | Open the Invoice list. Filter **ERPNext Sync Status** = Failed. Read **ERPNext Sync Error**. |
