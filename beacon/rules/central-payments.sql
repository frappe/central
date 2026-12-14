-- title: Central payments failing
-- description: Payments fail or a gateway webhook waits too long. Customers cannot pay or get their credit.
-- severity: High
-- resource_type: Region
-- runbook_url: https://github.com/frappe/central/blob/develop/beacon/runbooks/central-payments.md
-- interval: 60
-- pending_for: 120
-- resolve_after: 300
-- 5 failed payments that are half of the attempts of a gateway in 1 h page. A gateway webhook waiting for 15 min pages, because the money arrived but the credit is not applied. A failed webhook is Medium. Central charges invoices once a month, so a day without a capture is normal.
-- Central sends all gauges of one collection with one timestamp. The rule reads only the newest collection, so a series that Central stopped sending, because its problem cleared, does not keep the alert. A count of the last hour or day alerts only while failures still come: Central sends the failures of the last 5 min as *_last_5_minutes, so the alert resolves soon after the last one.
WITH (SELECT max(ts) FROM datum.samples_recent WHERE metric = 'central_job_queue_length' AND resource_id = 'central' AND ts > now() - INTERVAL 10 MINUTE) AS snapshot
SELECT {region:String} AS resource_id, alert_key, toFloat64(failed) AS value, detail, severity
FROM (
    SELECT concat('attempts:', gateway) AS alert_key, failed,
           concat(toString(failed), ' of ', toString(attempts), ' payments through ', gateway, ' failed in 1 h, ', toString(recent), ' in the last 5 min (limit 50%)') AS detail,
           'High' AS severity
    FROM (
        SELECT labels['gateway'] AS gateway,
               sumIf(value, metric = 'central_payment_attempts_last_hour' AND labels['status'] = 'Failed') AS failed,
               sumIf(value, metric = 'central_payment_attempts_last_hour') AS attempts,
               sumIf(value, metric = 'central_payments_failed_last_5_minutes') AS recent
        FROM datum.samples_recent
        WHERE metric IN ('central_payment_attempts_last_hour', 'central_payments_failed_last_5_minutes') AND resource_id = 'central' AND ts = snapshot
        GROUP BY gateway
    )
    WHERE failed >= 5 AND failed >= 0.5 * attempts AND recent >= 1
    UNION ALL
    SELECT concat('webhooks-waiting:', gateway), oldest, concat(toString(waiting), ' ', gateway, ' webhooks wait, oldest for ', toString(round(oldest / 60)), ' min (limit 15 min)'), 'High'
    FROM (
        SELECT labels['gateway'] AS gateway,
               maxIf(value, metric = 'central_gateway_webhook_oldest_unprocessed_seconds') AS oldest,
               maxIf(value, metric = 'central_gateway_webhooks_unprocessed') AS waiting
        FROM datum.samples_recent
        WHERE metric IN ('central_gateway_webhook_oldest_unprocessed_seconds', 'central_gateway_webhooks_unprocessed') AND resource_id = 'central' AND ts = snapshot
        GROUP BY gateway
    )
    WHERE oldest > 900
    UNION ALL
    SELECT concat('webhooks-failed:', gateway), failed, concat(toString(failed), ' ', gateway, ' webhook failures in 1 h, ', toString(recent), ' in the last 5 min'), 'Medium'
    FROM (
        SELECT labels['gateway'] AS gateway,
               sumIf(value, metric = 'central_gateway_webhooks_failed_last_hour') AS failed,
               sumIf(value, metric = 'central_gateway_webhooks_failed_last_5_minutes') AS recent
        FROM datum.samples_recent
        WHERE metric IN ('central_gateway_webhooks_failed_last_hour', 'central_gateway_webhooks_failed_last_5_minutes') AND resource_id = 'central' AND ts = snapshot
        GROUP BY gateway
    )
    WHERE failed > 0 AND recent >= 1
)
