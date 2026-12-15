# Central signups failing or slow

A signup creates a trial site with a Site create Resource Action. The alert key names the problem.

- `failed` (Medium, High at 3): a team is left without a trial. Its trial site failed or timed out in the last hour, and it has no trial site that runs or succeeded 5 minutes later. The alert names the newest failed site of each team and its error code. A failed attempt that the team retried with success does not alert. The funnel chart shows it as a failed attempt.
- `waiting:<region>` (Medium, High at 15 minutes): a trial request of the last day has no ready site after 5 minutes.
- `slow:<region>` (Medium): the median time from request to ready site was over 2 minutes for 30 minutes.
- `app-install` (Medium): the product's app did not install on a trial site in the last 5 minutes.

1. For `failed`, open the Resource Action list in Central. Filter by Resource Type Site, Action create, and Failed or Timed Out. Read **Error Code** and **Error Message**. `REGION_AT_CAPACITY` means the region has no room for a trial server: add capacity in the region's Atlas. Then contact the team, because it did not get a trial.
2. For `waiting` and `slow`, check the Atlas of the region and its Beacon alerts. Then check the Central Job Queue and Central Oldest Open Work charts. A stopped worker or a full queue delays every trial.
3. For `app-install`, open the Error Log titled "Trial app install failed". It names the app, the site and the Pilot task. The Site has the same reason in a comment.
