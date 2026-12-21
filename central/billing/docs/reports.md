# Billing reports and dashboards

## Purpose

This page lists every billing report and Insights dashboard, and the question each one answers. Use it to find the right view when you monitor billing or investigate a problem.

## Where to find them

- Desk: the Billing sidebar has one section for each screen below. Each section starts with its dashboard, then the reports it opens. Open a report at `/desk/query-report/<Report Name>`. All reports need the System Manager role.
- Insights: the billing workspace and sidebar open the four [dashboards](#dashboards): Business, Customers and marketing, Collections and Capacity. The app ships them in `central/billing/insights_workbook/billing/billing.json`, and `bench migrate` installs them.

## Rules every report follows

- Money is shown per currency. A report never adds INR and USD in one column, total or card.
- Bare metal cost is in INR. USD revenue counts toward a margin at the rate the rate API gave for its month, kept in Monthly Exchange Rate. The monthly billing run keeps the closed month's rate. A month with no kept rate uses the nearest earlier month, or the earliest kept month. Billing Settings > Reports > USD to INR Rate for Reports overrides it when it is above 0, and a report filter can give another rate. With no rate at all, USD revenue is left out.
- A month filter reads one billed month. Empty reads the last closed month.
- The dashboards show money in INR. USD counts at the rate in Billing Settings > Reports > USD to INR Rate for Reports, or at the month's rate from the rate API when that is 0.
- Free credit is credit with `paid_in` off: welcome, beta and other promotional grants. Free credit that an invoice spent is `credit_applied` less `advance_applied`. A wallet spends credit that expires first, and only free credit expires, so the part of a balance up to the credit the team bought is bought credit and the rest is free credit.

## Data the reports need

| Data | Where to set it | Used by |
|---|---|---|
| Monthly cost and vCPUs of each machine | Metal Server (mandatory) | every capacity and profitability report |
| Atlas host ID of each machine | Metal Server > Link Atlas Host | per-machine reports |
| Host reserve and CPU overcommit | Metal Server > Sellable Capacity | Metal Capacity, Stranded Capacity, VM Packing Matrix, Capacity Forecast |
| Ownership, model, purchase, warranty, repairs | Metal Server > Lifecycle | Machine Profitability (Since in Service), VM Packing Matrix |
| Our cost per unit of a service | Resource Type > Our Cost per Unit | Service Profitability, Customer Profitability |
| Telemetry source of a region | Region > Telemetry Data Source | every column that says Used |

Used CPU, memory, disk and bandwidth come from the region's telemetry. Only servers that run the Pilot agent report guest usage. A report says how many servers it could not measure.

## Dashboards

There are four billing dashboards in Insights. Each section asks one question, and each tile's info icon says what it counts, what good looks like and what to do. A table can be downloaded.

| Dashboard | Use it to |
|---|---|
| Business | Check the pulse. Status; are we growing (MRR, growth, net revenue retention, revenue this year, the MRR bridge, a 6-month forecast, run rate and MRR by who pays); are we making money (gross profit and margin, cash collected, refunds, how each month's invoices were paid); money in and out (advance received and held, refunds, card disputes); what we give away (our own teams' waived invoices and bare metal, free credit used, the plan price that incident waivers took off); where the revenue comes from (customer sizes, run rate by size, new servers against upgrades). |
| Customers and marketing | Feed marketing and find trends. Where customers come from (sign-ups, trials and first payments by month, sign-ups by UTM source, trials and conversion by product); are trials becoming customers (days from sign-up to first payment, the trial day of first payment, the trial funnel and why trials are lost); what customers buy (best-selling plans); do new customers pay; how long customers stay (churn by reason, cohorts, lifetime value). |
| Collections | Run billing. Status; before the next run (what it will charge and what it will not collect, and why); the run (invoiced, paid, unpaid, failed); money owed (by age, and the teams that owe the most). |
| Capacity | See whether the machines earn their cost and when to buy more. Yield, profit or loss, the bare metal bill against MRR and run rate by month, how full each machine is, the servers, vCPUs, memory and disk each group holds (paying customers, customers not paying yet, free trials, our own teams), dedicated against burstable vCPUs on each machine, who uses the bare metal by month, and the date each region must order more vCPUs, memory and disk. |

| Window | Meaning |
|---|---|
| Now | The state when you open the dashboard, or as of last night for a figure the daily [snapshot](#monthly-snapshot) records. |
| Last month | The last calendar month that ended. Before the billing run on the 1st completes, it shows what the run has done so far. |
| By month | One point for each month the snapshot or the Customer Month job recorded. |

Business and Collections start with a **Status** table. It rates some figures OK, Watch or Act, with Act and Watch first. **Level** shows the limit the figure crossed, and **What to do** names the next step and the report to open. Set the levels in Billing Settings > Reports > Figure Status Levels. A figure with no levels, or with no value yet, shows No status.

| Figure | Window | Dashboard | First levels (Watch, Act) | What to do |
|---|---|---|---|---|
| Profit or Loss per Month | Now | Business | below 0, below -2,00,000 | Get unpaid teams to pay, and free idle machines. |
| Free Credit Expiring in 30 Days (Share) | Last night | Business | 50% or more, 80% or more | Contact the teams before their free credit ends. |
| Payment Success | Last 30 days | both | below 95%, below 85% | Check the decline reasons in Failed Payments. |
| Failed Invoices | Last closed month | Collections | 1 or more, 3 or more | Fix each reason in Billing Run Coverage. |
| Overdue Invoices | Now | Collections | 1 or more, 5 or more | Follow up on the largest in AR Collections Aging. |
| Stuck Webhooks | Now | Collections | 1 or more, 5 or more | Retry the Failed events in Webhook Event. |

On Capacity, a burstable server is a trial server on a plan with Trial Baseline vCPUs, or a server on a plan with Burst vCPUs. The region allocates its full size, but promises only its baseline, so vCPUs show twice: at full size and as promised. Central does not record a burst changed by hand on one server. The order date uses the rule of the Capacity Forecast report: growth of live servers in the last 90 days, and 45 days to buy and install.

On Customers and marketing, a first payment is money the team paid: a captured card or UPI payment, or a wallet top-up. Welcome credit does not count. A trial moves to a paid plan by itself when the team has an active payment method and the plan fits its spending limit. The team has not paid money until the first invoice is paid. A sign-up whose first page had no `utm_source` shows as Not tracked.

## Collections reports

These reports open from Collections.

| Report | Question it answers |
|---|---|
| Next Run Preview | What will the next billing run do with the bill of each team, from the dry run of 05:00 today? See [Next run preview](#next-run-preview). |
| Billing Run Coverage | Why does a month have fewer invoices than teams? Each team that existed by month end gets one result with its reason: Invoiced, Waiting, Needs Action, Waived (Internal), Below Minimum, Nothing to Bill or No Subscription. A team with a live invoice that ends in the month is Invoiced, also when the invoice is a cut. The Amount is the sum of these invoices, the latest invoice gives the result, and the reason names each cut. A failed month-end draft shows Needs Action, also after a cut. The results add up to the team count. With no Month filter, the report shows the month that just closed, the same month as the run on Collections. |
| Billing Activity | What happened to one team across profile, subscription, customer sync, invoice and payment steps, and which step failed? |
| Invoice Register | Which invoices were raised, for whom, for how much, and in which status? A paid invoice of 0, such as one that an incident waiver covers in full, counts as Nothing to Collect and not as Paid. |
| Billing Lookup | Can this team pay, how, what does it owe and cost a month, which methods failed and why, and what changed last? Cards show the profile, collection mode, the method charged first, the monthly cost, the amount owed and held, and the wallet. Owed is what is still to collect on the issued Billable invoices, so a Cost Report of a trial is not owed. The Show filter lists billing events (with what happened to any money), subscriptions with their monthly cost and a total, subscription changes marked as upgrade or downgrade, payment methods, or open invoices. Open it from **Billing Summary** on the Team form. Operators only. |
| Collection Outlook | Which teams are about to be suspended for non-payment, and on what date? |
| AR Collections Aging | How much is still to collect, and how many days past due is it? |
| Failed Payments | Which payment attempts failed, and why? |
| Dunning Recovery | Of the invoices that became overdue, how many were paid later? An overdue invoice is Recovered when the live invoice that bills its days is paid with a total above 0. That live invoice is the Billable invoice of the same team whose period holds the period of the overdue invoice. It can be the overdue invoice, the invoice that reissued it after a correction or an incident waiver, or the month-end invoice that bills the days of a cancelled cut again. It is Waived when that live invoice is waived for an internal team or paid with a total of 0, or when the invoice was cancelled and no live invoice bills its days. A cancelled cut that gave its days back is Still Owed until the run drafts the month-end invoice. A failed draft does not count, because the run drafts the month again. Other overdue invoices are Still Owed. The recovery rate is Recovered divided by Went Overdue less Waived. A month in which every overdue invoice is Waived has no recovery rate. |
| Payment Method Mix | Which payment methods do teams use, in which state, and how many need authorisation again? |
| Gateway Payment Success Ratio | What share of attempts succeed on each gateway, month by month? |
| Refunds Report | Which refunds were made, to where, and for how much? |
| Credit Book | How much credit does each wallet hold now, how much of it the team bought, how much is free, and how much free credit expires in 30 and 60 days? Internal teams are left out unless you select **Include internal teams**. The split uses the rule for free credit above, so its totals match the Business dashboard. |
| Credit Wallet Movements | What went in and out of each wallet, and why? |
| Monthly Usage vs Invoiced | Did every metered unit reach an invoice? |
| Billing Projection | What is a group of teams about to be billed, from the latest projection batch? |
| Billing Invariant Violations | Which billing rules are broken now? This covers money invariants and readiness checks. Use the Summary view for a count per check. |
| Webhook Lag | How late do gateway webhooks reach us, how long do we take to process them, and how many failed or were sent again? |

## Revenue reports

Revenue is the pre-tax amount of the Billable invoices of external teams. Cancelled and Waived invoices and the invoices of internal teams are not revenue. MRR and YTD Revenue, Services Revenue and Revenue by Region use this rule. Select **Include internal and waived** to add the waived and internal amounts back. The profitability reports and the Business and Collections dashboards use the same rule, except that the dashboards also take out what free credit paid. To see what internal teams used, open Internal Usage and Waivers.

| Report | Question it answers |
|---|---|
| MRR and YTD Revenue | What is the monthly recurring revenue, and the revenue for the year so far? The MRR card and the chart show closed months only, because a cut bills only part of the current month. The rows and the YTD card include the current month. |
| Services Revenue | How much revenue comes from metered services such as AI tokens, email and PDF? |
| Revenue by Region | How much revenue does each region earn, recurring and usage, and what share of its currency's total is that? |
| Service Profitability | Which services to push, fix, reprice or drop? Revenue, direct cost, gross profit, margin, customers and usage per service, with price and cost per unit. |
| Plan Performance | Which plans are best? Servers, customers, MRR, bare metal cost, margin and CPU used per plan, and revenue per unit of the resource the fleet runs out of first. |
| Metered Add-ons | What does each metered add-on include, and what does it charge above that, per currency? |

## Customer reports

These reports open from Customers and marketing and Business.

| Report | Question it answers |
|---|---|
| Customer Growth | How did each customer's MRR move in one month, and why: new servers, upgrades, downgrades or removed servers? Which customers are new, and which left and for what reason? The summary shows MRR at the start and the end, new and churned customers, and net revenue retention. |
| Customer Lifetime | What did each customer pay, cost and earn us over every month we recorded? It also shows the first month paid, the months paying, MRR and subscriptions now, active payment methods and the average days late. Customers that lose money come first. |
| Customer Profitability | Who makes us money? Revenue by VMs and services, direct cost, gross profit and margin per team, with allocated and used vCPUs and memory. Group by Server or Service, or filter one team, to drill down. |
| New Signups | Which teams signed up, and how far did each get: billing profile, payment method, first payment? A first payment is money the customer paid: an invoice paid by the gateway or by paid-in credit, or a credit top-up. Welcome credit alone does not count. |
| Involuntary Churn | Which teams were suspended for non-payment, and which came back? |
| Trial Sites | How many trial sites started per product and month, how did they end, and what did they cost? |

### How the first payment is tracked

A team tries to pay when it adds a card or mandate, orders credit, or pays an invoice. Do new customers pay? on Customers and marketing groups each team by its first try month and puts it in one outcome:

| Outcome | Rule |
|---|---|
| Paid first time | The team paid before any failure. |
| Method added, not billed yet | The team added a working method before any failure, and has not paid yet. |
| Abandoned setup | The team started a setup, never finished it, and had no failure. |
| Recovered | The team failed first, then paid within 30 days of the first failure. |
| Fixed method, not billed yet | The team failed first, then added a working method within 30 days. The dashboard counts it as recovered. |
| Window still open | The team failed first less than 30 days ago and has not recovered yet. |
| Lost | The team failed first and did not recover within 30 days. |
| Not billed directly | The team is internal (Billing Profile marked internal). |

A failure is any of these:

- A card setup that failed at the gateway. The Payment Method keeps the code and adds a `Payment Method Setup Failed` Billing Event.
- A card check or mandate confirmation that failed. The Payment Method moves to Failed with the code.
- A declined payment on a Top-up Order. The order keeps the last code and stays open, and each decline adds a `Top-up Order Declined` Billing Event with its code.
- A failed Payment Attempt on an invoice.

A payment is money the customer paid: an invoice paid by the gateway or by paid-in credit, or a credit top-up. Welcome credit does not count. An invoice payment is dated by the invoice's `paid_at`. A setup that the customer leaves is kept as a Cancelled Payment Method with the reason "setup abandoned".

A month is final 30 days after it ends. Every failure keeps the gateway's failure code and, where the bank gives one, its decline code. Open the Failed Payments report for the records.

## Capacity reports

These reports open from Capacity.

| Report | Question it answers |
|---|---|
| Unit Economics | Grouped by who pays, region or team: what is the bare metal cost, the list value, the cash revenue and the margin? The Idle Capacity row closes the total to the metal bill. |
| Free vs Paid Consumption | What do servers that pay nothing cost us? Servers, allocated and used resources, revenue and bare metal cost per machine and who pays. |
| Internal Usage and Waivers | What did our own teams use, and how much was waived? |
| Incident Waivers | Which days did incident waivers take off the invoices, and what plan price did those days not bill? Each row is one run of waived days of one subscription on a customer's invoice, with the waiver, the days and the plan price waived, before tax and per currency. The report reads only Billable invoices that are not cancelled or waived, of teams that are not internal. Plan Price Waived for Incidents in Billing Month Snapshot reads the same invoices, so for one month the two count the same plan price until the month freezes on the 10th of the next month. A waiver after that shows in the report only. The usage of a waived day is not billed and has no amount, so the report does not include it. The period filters read the period start of the invoice. |
| Bare Metal Yield | Of what the sellable bare metal could earn, how much does it earn? Potential revenue, cash revenue, yield and the gap to unsold capacity, servers used free and discounts, per region or per machine. Also what servers that pay nothing cost in bare metal. |
| Machine Profitability | Is each machine earning its cost? **This Month**: its whole monthly cost against what its servers pay, with allocated and used CPU and memory. **Since in Service**: purchase, running and repair cost to date, revenue earned, gross profit, payback months, ROI, age, downtime and warranty. |
| Metal Capacity | How full is the bare metal? **Group By Region**: the metal in each region, what Central's servers hold, and what the idle part costs. These numbers match Unit Economics. **Group By Machine**: physical, reserved, sellable, allocated (with Atlas's platform servers), used and remaining, per resource. Select the resource to chart in **Chart**. |
| Capacity Forecast | When do we buy the next machine, and what shape? Remaining capacity against recent growth, months left, run-out and buy-by dates, and the machine shape new demand needs. |
| Stranded Capacity | What stops us selling more? The resource each machine runs out of first, how much of the others it strands, and that stranded capacity priced at the component rate card. |
| VM Packing Matrix | How many servers of each plan fit on a machine of each model, and which resource limits it? |
| Allocation vs Usage | Who buys capacity they do not use? Allocated against measured CPU, memory, disk and bandwidth per server. |
| Server Inventory | Which servers are live, who owns and funds each one, what does it list at, what does it earn and what is its margin? |

### How cost, funding and capacity are worked out

- A region's monthly cost is the sum of `cost_per_month_inr` on its Active Metal Servers. A live server carries its vCPUs times the region's cost per vCPU.
- A metered line costs its quantity times its Resource Type's cost per unit. A service whose Resource Type has no cost shows cost 0.
- A server costs its vCPU share on each day its plan was held. A plan day that an incident waiver took off a server bills nothing, but the server still costs its vCPU share on that day. Customer Profitability, Service Profitability and Customer Month show these days as a line of the server with revenue 0, and Service Profitability counts them in the usage of VM Plans. A server waived for its whole month has only this line. The metered usage of a waived day makes no invoice line, so these reports show no cost for it.
- Who pays is checked in this order, and the first match wins: Our Own Team (Billing Profile marked internal), Free Trial (the server runs a free trial site), Paying Customer (the team's payer state is Paying, see [MRR and run rate](#mrr-and-run-rate)), Not Paying Yet (anything else). A Paying Customer's server earns its list rate times the money share of the team's latest invoices.
- Sellable capacity is physical less the host reserve. vCPUs are then multiplied by the CPU overcommit ratio.
- Potential revenue prices each sellable vCPU, GiB of memory and GiB of disk at the region's INR component rate card (Resource Types Compute, Memory and Disk). A resource with no INR rate counts at 0.
- Yield is cash revenue divided by potential revenue. Potential revenue is unsold plus used free plus discount plus cash revenue. Unsold is the rate card value that no Central server holds, so platform servers count in it. Used free is the rate card value of servers that do not pay. It is revenue we do not earn, not a loss: what those servers cost us is their vCPU share of the metal bill, shown as Cost of Servers That Pay Nothing. On a machine row that share is of the machine's own bill. Discount is the rate card value of paying servers less what they pay, and is below 0 when they pay more than the rate card.
- Allocated capacity is what Atlas reports for the host, its own platform servers included, when telemetry answers. Otherwise it is the sum of Central's servers placed on the host.
- A server belongs to a machine when the server's `atlas_host_id` matches the machine's. Atlas sends a server's host in its `vm.state` webhook: when it records the server, when the state changes and when the server moves.
- Readiness checks R1 (a region with servers but no priced metal) and R2 (a server on no known machine) feed the daily audit and the operator alerts.

## MRR and run rate

MRR is what external teams pay a month in money. `central.billing.report._mrr` owns the rule, and every report, dashboard figure and the Money Update read it from there.

| Term | Rule |
|---|---|
| Run rate | What a team's open subscriptions bill a month at list price, paid or not. |
| Money share | The part of the team's latest invoices that money paid: payment method, bought credit, the tax paid from bought credit, and TDS, divided by the total of these invoices. From 0 to 1. |
| MRR | Run rate times money share. Free credit counts as a discount, so a team that free credit pays for has MRR 0. |

The latest invoices are the team's Billable invoices with a total above 0 that are Outstanding, Overdue or Paid, and that start in the newest month that has such an invoice. Waived and Cancelled invoices are skipped. A cut and the month-end invoice after it are both latest invoices. For the end of a month, only invoices for a period that began in that month or before count.

Each team has one payer state. The first match wins:

| Payer state | Rule |
|---|---|
| Owing | One of the latest invoices is issued and unpaid, and money paid none of it. This is also true when money paid the other latest invoices. |
| Paying | Money paid part of the latest invoices. |
| Not Charged Yet | The team has an active payment method or bought credit, and money has not paid its latest invoices. |
| Free Credit Only | Anything else. |

The run rates of the four states add up to the run rate. Example: a team runs servers worth ₹10,000 a month. Its latest invoice of ₹5,000 was paid ₹1,500 by card and ₹3,500 by free credit. Its run rate is ₹10,000, its money share is 0.3, its MRR is ₹3,000, and its state is Paying.

Example with a cut: free credit paid a cut of ₹6,000 for 1 to 19 December, and a card paid the month-end invoice of ₹4,000 for 20 to 31 December. The money share is 0.4. When the cut is overdue instead, the team is Owing.

## Month figures

`central.billing.report._month_figures.month_figures(month)` gives the figures of one billed month as one dictionary. The monthly Money Update reads it. It reuses the code of the reports above, so its numbers match them.

| Section | What it contains | Read from |
|---|---|---|
| `headline`, `previous` | Billed revenue, cash collected, paid by free credit, held and waived, and the plan price that incident waivers took off, for the month and for the month before | The month's invoices and lines |
| `mrr` | MRR, the run rate, and the run rate and team count of each payer state | The Subscription Change ledger and each team's latest invoices, today |
| `customers` | Customers who paid cash, first payments, failed invoices, teams with a payment method, payment success rate, share of revenue from the 5 largest customers | Invoices, Billing Run Team, Payment Method, Payment Attempt |
| `credit` | Bought and free credit left, free credit that expires in 30 and 60 days, teams on free credit | The wallet lots, today |
| `collections` | Outstanding, overdue, invoices on hold, mandates to re-authorise | Owed invoices, today |
| `services` | Revenue, cost and customers per service, and bundled plans against metered usage | The month's lines |
| `margins` | Customers who pay, margin at list price against the actual margin, and the gap per funding class | Live servers, as a monthly run rate |

All money is INR at the report rate of the month. `headline.unpriced_usd` is true when a USD amount had no rate and counts as 0.

## Monthly snapshot

Billing Month Snapshot keeps the month figures, one row per month, so a dashboard can compare a month with the month before. A job writes it every day at 23:45 IST.

| Fields | When the job writes them |
|---|---|
| Month Figures: billed, cash collected, paid from bought credit, free credit, held, waived and the part our own teams used, plan price waived for incidents, customers, failed invoices, payment success, money in and out | For the last closed month, every day until the 10th of the next month. On the 10th the job sets Month Figures Frozen On, and the figures do not change after that. |
| Month End State: MRR, run rate, who pays, customer size limits, customers who pay, money owed, credit left, bare metal cost by who uses it, our own teams at list price, and margins | For the current month, every day. The last write in the month is the state at the month's end. MRR, run rate and who pays are written again from the [Customer Month](#customer-month) rows of the last closed month until the 10th of the next month, so they use the month's own invoices. |
| Money In and Out: advance received, refunded, disputes opened and lost with their amounts | With the month figures for the last closed month, and with the month end state for the current month, to today. |

Plan Price Waived for Incidents is the plan price that incident waivers took off the customers' live invoices of the month, before tax, in INR. The usage of a waived day is not billed and has no amount, so this figure does not include it. The Incident Waivers report lists each run of waived days.

Advance received is money customers paid into their wallets. It is an advance, not revenue: it becomes revenue only when an invoice uses it, as Paid From Bought Credit. Disputes come from [Payment Dispute](#payment-dispute).

The first migrate writes the month figures of every closed month that has invoices. It cannot rebuild the state at the end of a past month, so those fields are empty for months before the first migrate.

## Customer month

Customer Month keeps one row per external team per month: how its MRR and run rate moved and what it paid. Customers and marketing, Business and the Customer Growth and Customer Lifetime reports read it. The same 23:45 IST job writes it.

| Fields | Meaning | When the job writes them |
|---|---|---|
| MRR, MRR Last Month | What the team pays a month in money, in INR, at the end of the month and at the end of the month before. See [MRR and run rate](#mrr-and-run-rate). | For the current month, every day, from the latest invoices so far. For the last closed month, every day until the 10th of the next month, from the month's own invoices. Then Month Closed On is set and they do not change. |
| Run Rate, Run Rate Last Month, Subscriptions, Payer State | What the team's open subscriptions bill a month at list price, and how the team pays at the end of the month. | With the MRR. |
| From New Servers, From Removed Servers, From Upgrades, From Downgrades | The change in run rate, one subscription at a time. Run Rate minus Run Rate Last Month is new servers, minus removed servers, plus upgrades, minus downgrades. A pause counts as a removed server. | With the MRR. |
| Movement | New, Reactivated, Expansion, Contraction, Flat or Churned, by MRR. New is the first month a team pays with money. Reactivated is a team that had MRR in an earlier month. | With the MRR. |
| Churn Reason | Non-payment when we suspended the team in the month, or its servers run and its payer state is Owing. Free Credit when its servers run and free credit paid its latest invoices. Paused when every subscription that billed is paused. Else Cancelled. | With the MRR, for a churned team. |
| Billed, Cash Paid, Paid by Free Credit, Cost, Profit | The month's invoices, and what the team's servers and usage cost us. | For the last closed month, every day until the 10th of the next month. Then Month Closed On is set and they do not change. |
| First Paid Month | The cohort: the first month whose invoice the team paid in cash. | On every write. |
| Customer Size, Counted in Growth | Customer size: Small, Medium or Large by run rate, and whether the team reaches the minimum MRR for growth percentages. | With the MRR. |

Both ends of a month turn USD into INR at the rate of that month, so a USD team's run rate moves only when its price moves. Metered usage is in Billed, not in MRR.

Customer size follows the plans that customers buy, so it moves when a bigger plan sells. The job lists the distinct monthly prices, in INR, of the subscriptions external teams have at the month's end. Medium starts at the price one third up that list, and Large at the price two thirds up. With fewer than 3 prices, every customer is Small. The month snapshot records both limits.

| Example: prices customers buy | Medium from | Large from |
|---|---|---|
| ₹500, ₹2,000, ₹8,000 | ₹2,000 | ₹8,000 |
| ₹500, ₹2,000, ₹8,000, ₹40,000, ₹1,20,000, ₹2,00,000 | ₹8,000 | ₹1,20,000 |

The minimum MRR for growth figures is in Billing Settings > Reports. Its first value is ₹1,000.

The first migrate rebuilds every month from the first subscription change, because the Subscription Change history holds every price a team was on. For a closed month the job cannot tell when a subscription went live. It counts a subscription from its Created change, so a server that was ordered and provisioned later counts from the order. From the first migrate on, the current month counts only enabled subscriptions, the same as the MRR figure. A migrate that changes the MRR rule rewrites every month under the new rule, and sets the MRR, run rate and payer split of each closed month's snapshot from its Customer Month rows.

## Payment dispute

A Payment Dispute is a card dispute (chargeback) that a gateway reported. The dispute webhooks write it: one record per dispute, at the latest status. Open means the bank has not decided. Lost means the gateway took the money back. Closed means it ended another way, such as withdrawn. Only billing code writes it, and only a System Manager can read it. The first migrate fills it from the dispute webhooks already received.

## Next run preview

Every day at 05:00 IST, a job projects the current month for every team with a subscription. This is a dry run of the billing run on the 1st of the next month. It writes one Billing Projection Batch with Next Run Preview set, and one Billing Projection Summary row for each team. It does not write invoices, charge a payment method or send a notice. The job does not start while the monthly run still has teams to draft or collect, so the report then shows the dry run before it. When there are too many teams to project in the time budget, the job projects a sample, and the report says so.

The report gives each team the first outcome that the run reaches:

| Outcome | Meaning |
|---|---|
| Will Fail | The run cannot draft the invoice, for example because the team has no billing currency, or the run cannot charge it, for example because the team has no payment method or one charge is above the limit for a charge without the customer. The run charges each invoice on its own, so the limit applies to the largest charge, not to To Charge. The reason column tells which. A team that the projection could not rate is also here, with the error. |
| Held | The run drafts the invoice but holds it for Billing Details, Accounting Sync or GSTIN Check. |
| Will Charge | The run charges the amount in To Charge to the payment method in Pays With. When part of it pays invoices that are not issued yet, the reason column tells how much. |
| Credit Covers It | The wallet pays the full bill and every invoice that is not issued yet. |
| Below Minimum | The bill is below the minimum invoice amount, so the run skips it. |
| Nothing to Bill | The team has nothing billable, is an internal team, or gets a cost report only. This is also the outcome when invoices already bill or forgive the last day of the month, for example a cut on the last day. A team with an invoice that is not issued yet gets Will Charge or Credit Covers It for that invoice instead, unless it is an internal team. |

To Charge is what the payment method pays in the run, in the same order as the run. Invoices that are not issued yet, such as a reissued cut or a held draft, open before the bill and use credit first. To Charge is what the credit leaves of each of these invoices, and of the bill less withheld TDS. A team with no bill to charge, for example because the bill is below the minimum, still gets To Charge for these invoices. The bill starts on the first day that no invoice bills, which is the day after a cut. It uses the usage so far, scaled to the days of the bill that no incident waiver takes off. A reported total from a service has no days, so the bill scales it over the days from the first day of the month, and an incident waiver does not change it.


## Money update

The money update is a short monthly post for leadership. Central writes the text. A person copies it and posts it. Central does not send it to email, chat or any other place.

To get the text, open the Billing Month Snapshot of a month that has ended and click **Money Update**. The button shows only when the month has ended and has month figures. Only a System Manager can open it.

The text is Markdown and has these sections:

| Section | Source |
|---|---|
| The month | Billed, cash collected, paid by free credit, MRR, and bare metal cost from the snapshot, with the month before. |
| Needs attention | Each figure in Billing Settings that is at Act or Watch, Act first. The rule is the same as the Status tables. Stuck Webhooks has no month value, so the post does not show it. Payment Success shows only when the month had payment attempts. |
| Customers | New and churned customers, the 3 largest new customers and the 3 largest losses by MRR, and net revenue retention, from [Customer Month](#customer-month). |
| Credit | Free and bought credit left at the end of the month. |
| Next run | The outcomes of the latest [next run preview](#next-run-preview), in each currency. |

Money is in INR. USD counts at the rate of the month, the same as the dashboards. Before the 10th of the next month the dialog shows that the figures can change. From the 10th the month is frozen, and every section but Next run gives the same text each time.

## Metal Server Day

Metal Server Day keeps how full each Active Metal Server was on one day, one row per machine per day. A job writes it every day at 23:45 IST with the same figures as Metal Capacity grouped by machine. The Bare Metal Utilisation dashboard reads it, so it can show the trend over days.

| Fields | Meaning |
|---|---|
| Physical, Sellable | What the machine has, and that less the host reserve. Sellable vCPUs apply the CPU overcommit. |
| Allocated, Of Which Platform | What the servers on the machine hold, Atlas's platform servers included, and the platform part. |
| Used | CPU and memory measured on the host, the average of the last day. Disk use is not measured yet. |
| Has Usage | The region's telemetry answered for the machine. Without it, Used and Of Which Platform read 0 and the dashboard leaves Used out. |

The job writes a row again when it runs again on the same day. A day before the first run has no row.
