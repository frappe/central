-- title: Central background work is late
-- description: Billing runs, routes, snapshots, emails and jobs are late. Customers wait longer for these to finish.
-- severity: Medium
-- resource_type: Region
-- runbook_url: https://github.com/frappe/central/blob/develop/beacon/runbooks/central-background-work.md
-- charts: central-oldest-work, central-failures, central-job-queue
-- interval: 60
-- pending_for: 60
-- resolve_after: 300
-- Central work that customers wait for, but that no request shows. One alert for each check: a billing run open for 1 day with work that Central owes, a proxy route pending for 30 min,
-- 3 proxy routes that failed in 1 h, an automatic snapshot that failed today, a snapshot pending for 2 h, 5 failed emails in 1 h, an email waiting for 30 min,
-- a scheduled job 15 min late, or 1,000 queued jobs. Invoices that fail to sync to accounting are Low. Failed jobs show in central-failed-jobs.
-- Central sends all gauges of one collection with one timestamp. The rule reads only the newest collection, so a series that Central stopped sending, because its problem cleared, does not keep the alert. A count of the last hour or day alerts only while failures still come: Central sends the failures of the last 5 min as *_last_5_minutes, so the alert resolves soon after the last one.
WITH (SELECT max(ts) FROM datum.samples_recent WHERE metric = 'central_job_queue_length' AND resource_id = 'central' AND ts > now() - INTERVAL 10 MINUTE) AS snapshot,
     (SELECT groupArray(concat(metric, ':', labels['route_type'], labels['snapshot_type'])) FROM datum.samples_recent
      WHERE resource_id = 'central' AND ts = snapshot AND metric IN (
          'central_site_domains_failed_last_5_minutes', 'central_vm_snapshots_failed_last_5_minutes', 'central_emails_failed_last_5_minutes')) AS recent
SELECT {region:String} AS resource_id,
       tupleElement(check_result, 1) AS alert_key,
       value,
       tupleElement(check_result, 2) AS detail,
       if(tupleElement(check_result, 1) = 'invoice-sync', 'Low', 'Medium') AS severity
FROM (
    SELECT multiIf(
               metric = 'central_billing_run_oldest_open_seconds' AND value > 86400,
                   ('billing-run-open-seconds', concat('oldest billing run open for ', toString(round(value / 3600)), ' h (limit 24 h)')),
               metric = 'central_site_domain_oldest_pending_seconds' AND value > 1800,
                   (concat('route-pending-seconds:', labels['route_type']), concat('oldest ', labels['route_type'], ' route pending for ', toString(round(value / 60)), ' min (limit 30 min)')),
               metric = 'central_site_domains_failed_last_hour' AND value >= 3
                   AND has(recent, concat('central_site_domains_failed_last_5_minutes:', labels['route_type'])),
                   (concat('routes-failed-in-1h:', labels['route_type']), concat(labels['route_type'], ' routes failed in 1 h: ', toString(round(value)), ' (limit 3)')),
               metric = 'central_vm_snapshots_failed_last_day' AND labels['snapshot_type'] = 'Automatic' AND value > 0
                   AND has(recent, 'central_vm_snapshots_failed_last_5_minutes:Automatic'),
                   ('automatic-snapshots-failed-today', concat('automatic snapshots failed today: ', toString(round(value)), ' (limit 1)')),
               metric = 'central_vm_snapshot_oldest_pending_seconds' AND value > 7200,
                   ('snapshot-pending-seconds', concat('oldest snapshot pending for ', toString(round(value / 3600)), ' h (limit 2 h)')),
               metric = 'central_emails_failed_last_hour' AND value >= 5 AND has(recent, 'central_emails_failed_last_5_minutes:'),
                   ('emails-failed-in-1h', concat('emails failed in 1 h: ', toString(round(value)), ' (limit 5)')),
               metric = 'central_email_oldest_unsent_seconds' AND value > 1800,
                   ('email-waiting-seconds', concat('oldest email waiting for ', toString(round(value / 60)), ' min (limit 30 min)')),
               metric = 'central_scheduled_job_late_seconds' AND value > 900,
                   (concat('job-late-seconds:', labels['job']), concat('scheduled job ', labels['job'], ' late by ', toString(round(value / 60)), ' min (limit 15 min)')),
               metric = 'central_job_queue_length' AND value >= 1000,
                   (concat('queued-jobs:', labels['queue']), concat('queued jobs in ', labels['queue'], ': ', toString(round(value)), ' (limit 1000)')),
               metric = 'central_invoices_sync_failed' AND value > 0,
                   ('invoice-sync', concat('invoices failed to sync: ', toString(round(value)))),
               ('', '')) AS check_result,
           value
    FROM datum.samples_recent
    WHERE resource_id = 'central' AND ts = snapshot AND metric IN (
        'central_billing_run_oldest_open_seconds', 'central_site_domain_oldest_pending_seconds', 'central_site_domains_failed_last_hour',
        'central_vm_snapshots_failed_last_day', 'central_vm_snapshot_oldest_pending_seconds', 'central_emails_failed_last_hour',
        'central_email_oldest_unsent_seconds', 'central_scheduled_job_late_seconds', 'central_job_queue_length', 'central_invoices_sync_failed')
)
WHERE alert_key != ''
