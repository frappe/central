-- title: Central API returns 5xx errors
-- description: The Central API returns 5xx errors to many requests. Customers cannot sign in or manage their sites.
-- severity: High
-- resource_type: Region
-- runbook_url: https://github.com/frappe/central/blob/develop/beacon/runbooks/central-api-errors.md
-- charts: central-requests
-- interval: 60
-- pending_for: 120
-- resolve_after: 300
-- Customers use the Central API and dashboard. More than 5% 5xx in 10 min (at least 50 requests) pages. More than 1% in 1 h is Medium while 5xx errors still come in the last 5 min. One group with 10 errors and more than 10% of its requests is Medium.
SELECT {region:String} AS resource_id, alert_key, value, detail, severity
FROM (
    SELECT 'all' AS alert_key, errors_10m / requests_10m AS value,
           concat(toString(errors_10m), ' of ', toString(requests_10m), ' API requests failed in 10 min (limit 5%)') AS detail,
           'High' AS severity
    FROM (
        SELECT sumIf(value, ts > now() - INTERVAL 10 MINUTE AND labels['status_class'] = '5xx') AS errors_10m,
               sumIf(value, ts > now() - INTERVAL 10 MINUTE) AS requests_10m
        FROM datum.samples_recent
        WHERE resource_id = 'central' AND metric = 'central_requests' AND ts > now() - INTERVAL 10 MINUTE
    )
    WHERE requests_10m >= 50 AND errors_10m > 0.05 * requests_10m
    UNION ALL
    SELECT 'hourly', errors / requests, concat(toString(errors), ' of ', toString(requests), ' API requests failed in 1 h (limit 1%)'), 'Medium'
    FROM (
        SELECT sumIf(value, labels['status_class'] = '5xx') AS errors, sum(value) AS requests,
               sumIf(value, labels['status_class'] = '5xx' AND ts > now() - INTERVAL 5 MINUTE) AS recent_errors
        FROM datum.samples_recent
        WHERE resource_id = 'central' AND metric = 'central_requests' AND ts > now() - INTERVAL 1 HOUR
    )
    WHERE requests >= 200 AND errors > 0.01 * requests AND recent_errors >= 1
    UNION ALL
    SELECT concat('group:', api_group), errors / requests, concat(toString(errors), ' of ', toString(requests), ' requests to ', api_group, ' failed in 10 min (limit 10%)'), 'Medium'
    FROM (
        SELECT labels['group'] AS api_group, sumIf(value, labels['status_class'] = '5xx') AS errors, sum(value) AS requests
        FROM datum.samples_recent
        WHERE resource_id = 'central' AND metric = 'central_requests' AND ts > now() - INTERVAL 10 MINUTE
        GROUP BY api_group
    )
    WHERE errors >= 10 AND errors > 0.1 * requests
)
