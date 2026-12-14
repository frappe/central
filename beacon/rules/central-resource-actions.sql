-- title: Central server and site actions failing
-- description: Server and site actions fail or do not finish. Customers cannot create, start or resize their resources.
-- severity: High
-- resource_type: Region
-- runbook_url: https://github.com/frappe/central/blob/develop/beacon/runbooks/central-resource-actions.md
-- charts: central-resource-actions, central-oldest-work
-- interval: 60
-- pending_for: 60
-- resolve_after: 300
-- Resource actions create, start, stop, resize and terminate customer servers and sites. One alert for each region, resource type and action.
-- 3 failed or timed out actions that are 20% of the finished ones in 1 h page. An action open for 30 min is Medium, for 2 h it pages.
-- affected names the newest failed resources with their error code, from central_resource_action_failed.
-- Central sends all gauges of one collection with one timestamp. The rule reads only the newest collection, so a series that Central stopped sending, because its problem cleared, does not keep the alert. A count of the last hour or day alerts only while failures still come: Central sends the failures of the last 5 min as *_last_5_minutes, so the alert resolves soon after the last one.
WITH (SELECT max(ts) FROM datum.samples_recent WHERE metric = 'central_job_queue_length' AND resource_id = 'central' AND ts > now() - INTERVAL 10 MINUTE) AS snapshot
SELECT {region:String} AS resource_id, a.alert_key AS alert_key, toFloat64(failed) AS value, detail, severity, f.affected AS affected
FROM (
    SELECT concat('failing:', region, ':', resource_type, ':', action) AS alert_key, failed,
           concat(toString(failed), ' of ', toString(finished), ' ', resource_type, ' ', action, ' actions in ', region, ' failed in 1 h, ', toString(recent), ' in the last 5 min (limit 20%)') AS detail,
           'High' AS severity
    FROM (
        SELECT labels['region'] AS region, labels['resource_type'] AS resource_type, labels['action'] AS action,
               sumIf(value, metric = 'central_resource_actions_finished_last_hour' AND labels['status'] != 'Succeeded') AS failed,
               sumIf(value, metric = 'central_resource_actions_finished_last_hour') AS finished,
               sumIf(value, metric = 'central_resource_actions_failed_last_5_minutes') AS recent
        FROM datum.samples_recent
        WHERE metric IN ('central_resource_actions_finished_last_hour', 'central_resource_actions_failed_last_5_minutes') AND resource_id = 'central' AND ts = snapshot
        GROUP BY region, resource_type, action
    )
    WHERE failed >= 3 AND failed >= 0.2 * finished AND recent >= 1
    UNION ALL
    SELECT concat('stuck:', labels['region'], ':', labels['resource_type'], ':', labels['action']), value,
           concat('a ', labels['resource_type'], ' ', labels['action'], ' action in ', labels['region'], ' is open for ', toString(round(value / 60)), ' min (limit 30 min)'),
           if(value > 7200, 'High', 'Medium')
    FROM datum.samples_recent
    WHERE metric = 'central_resource_action_oldest_open_seconds' AND resource_id = 'central' AND ts = snapshot AND value > 1800
) AS a
LEFT JOIN (
    SELECT concat('failing:', labels['region'], ':', labels['resource_type'], ':', labels['action']) AS alert_key,
           mapFromArrays(groupArray(20)(labels['resource']), groupArray(20)(labels['error'])) AS affected
    FROM datum.samples_recent
    WHERE metric = 'central_resource_action_failed' AND resource_id = 'central' AND ts = snapshot
    GROUP BY alert_key
) AS f ON f.alert_key = a.alert_key
