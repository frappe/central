# Billing reports and dashboards

## Purpose

This page lists every billing report and Insights dashboard, and the question each one answers. Use it to find the right view when you monitor billing or investigate a problem.

## Where to find them

- Desk: the Billing sidebar has one section for each screen below. Each section starts with its dashboard, then the reports it opens. Open a report at `/desk/query-report/<Report Name>`. All reports need the System Manager role.
- Insights: the sidebar opens the dashboards of each screen. Billing Health, Billing Day, Cloud Overview and First Payment are not in the sidebar. Billing Ops and Business Summary replace them, and they stay in Insights for now. The app ships them in `central/billing/insights_workbook/billing/billing.json`, and `bench migrate` installs them. Each dashboard has a Detail line that links the reports behind its tiles.

## Rules every report follows

- Money is shown per currency. A report never adds INR and USD in one column, total or card.
- Bare metal cost is in INR. USD revenue counts toward a margin at the rate the rate API gave for its month, kept in Monthly Exchange Rate. The monthly billing run keeps the closed month's rate. A month with no kept rate uses the nearest earlier month, or the earliest kept month. Billing Settings > Reports > USD to INR Rate for Reports overrides it when it is above 0, and a report filter can give another rate. With no rate at all, USD revenue is left out.
- A month filter reads one billed month. Empty reads the last closed month.
- Business Summary and Billing Ops show money in INR. USD counts at the rate in Billing Settings > Reports > USD to INR Rate for Reports, or at the month's rate from the rate API when that is 0.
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

There are two home dashboards, one for each reader. Customers & Growth is the leadership deep dive on customers. Each section title starts with its time window and opens the dashboard or report behind it. A click on a tile shows the rows behind its number.

| Window | Meaning |
|---|---|
| Now | The state when you open the dashboard. A monthly figure, such as MRR or the run rate, is read from the servers and subscriptions that run now. See [MRR and run rate](#mrr-and-run-rate). |
| Last closed month | The invoices of the last calendar month that ended. Before the billing run on the 1st completes, it shows what the run has done so far. |
| Trend · 12 closed months | One point for each of the last 12 calendar months that ended. |

Business Summary reads its tiles from [Billing Month Snapshot](#monthly-snapshot), so a tile is up to one day old. Each tile shows its change from the month before, and a line of the last months. A month without snapshot figures shows no change. Billing Ops tiles read live data.

Each home starts with a **Status** table. It rates some figures OK, Watch or Act, with Act and Watch first. Set the levels in Billing Settings > Reports > Figure Status Levels. A figure with no levels, or with no value yet, shows No status.

| Figure | Window | Home | First levels (Watch, Act) |
|---|---|---|---|
| Profit or Loss per Month | Now | Business Summary | below 0, below -2,00,000 |
| Free Credit Expiring in 30 Days (Share) | Now | Business Summary | 50% or more, 80% or more |
| Payment Success | Last closed month | both | below 95%, below 85% |
| Failed Invoices | Last closed month | Billing Ops | 1 or more, 3 or more |
| Overdue Invoices | Now | Billing Ops | 1 or more, 5 or more |
| Stuck Webhooks | Now | Billing Ops | 1 or more, 5 or more |

| Dashboard | Use it to |
|---|---|
| Business Summary | Leadership home. Status, then last closed month: billed, cash collected, what free credit paid, what our own teams used, and customers who paid. Last closed month: new customers, churned customers and net revenue retention. Now: MRR, profit or loss per month, bare metal and idle bare metal per month, customers who pay, teams with a payment method, and free credit left, free credit that expires in 30 days and bought credit left. |
| Billing Ops | Billing operations home. Status, then next run: from the dry run of 05:00 today, the teams that are ready, will fail or are held, and what the run will charge in INR and USD. See [Next run preview](#next-run-preview). Last closed month: the billing run, with invoiced, waiting and failed invoices, invoices held for billing details, and failed payments. Now: money still to collect, overdue invoices, past due subscriptions, stuck webhooks, accounting sync failures and invoices on hold. |
| Customers & Growth | See where MRR growth comes from. Last closed month: customers who paid, new customers, churned customers and net revenue retention. Trend of the last 12 closed months: the MRR bridge (new customers, expansion, contraction, churn), new servers against upgrades, churn by reason, MRR by segment, and the share of MRR each cohort keeps. It reads [Customer Month](#customer-month). |
| Cloud Overview | See the whole business on one page: MRR, revenue, gross profit, growth, customers who pay, servers that pay nothing, machines, capacity used and idle cost. |
| Billing Health | See the state of billing: run rate, money still to collect, payment success, failed and stuck payments, stuck webhooks, accounting sync failures, held invoices and past due subscriptions. |
| Billing Day | Watch the monthly run for the month that just closed. The top section explains the invoice count: teams by month end, active subscriptions, teams with a subscription, and each team counted once as Invoiced, Waiting, Needs Action, Waived (Internal), Below Minimum, Nothing to Bill or No Subscription. Below it: invoices drafted and settled, how each settled, failed invoices, stall signal, run time, time to sync, and run history. |
| P&L | See revenue, bare metal cost, gross profit and margin by month, growth, a 6-month forecast, money against credit, and refunds and disputes. |
| Unit Economics | See bare metal cost against what servers earn, by region, with a drill-down per machine and per team. |
| Bare Metal Yield | See what the sellable bare metal could earn at the rate card, what it earns, and how much is not earned because of unsold capacity, servers used free and discounts, and what servers that pay nothing cost in bare metal. |
| Bare Metal Utilisation | See, per machine, what each machine has, what is allocated and what is used, for vCPU, memory and disk, and how that changed over the last 90 days. It reads [Metal Server Day](#metal-server-day). |
| First Payment | See how many teams try to pay for the first time, how many fail, why they fail, how many recover and how, and which teams are lost. It also shows how invoice payment retries succeed. See [How the first payment is tracked](#how-the-first-payment-is-tracked). |

## Billing Ops

These reports open from Billing Ops.

| Report | Question it answers |
|---|---|
| Next Run Preview | What will the next billing run do with the bill of each team, from the dry run of 05:00 today? See [Next run preview](#next-run-preview). |
| Billing Run Coverage | Why does a month have fewer invoices than teams? Each team that existed by month end gets one result with its reason: Invoiced, Waiting, Needs Action, Waived (Internal), Below Minimum, Nothing to Bill or No Subscription. The results add up to the team count. With no Month filter, the report shows the month that just closed, the same month as the Billing Day dashboard. |
| Billing Activity | What happened to one team across profile, subscription, customer sync, invoice and payment steps, and which step failed? |
| Invoice Register | Which invoices were raised, for whom, for how much, and in which status? |
| Billing Lookup | Can this team pay, how, what does it owe and cost a month, which methods failed and why, and what changed last? Cards show the profile, collection mode, the method charged first, the monthly cost, the amount owed and held, and the wallet. The Show filter lists billing events (with what happened to any money), subscriptions with their monthly cost and a total, subscription changes marked as upgrade or downgrade, payment methods, or open invoices. Open it from **Billing Summary** on the Team form. Operators only. |
| Collection Outlook | Which teams are about to be suspended for non-payment, and on what date? |
| AR Collections Aging | How much is still to collect, and how many days past due is it? |
| Failed Payments | Which payment attempts failed, and why? |
| Dunning Recovery | Of the invoices that became overdue, how many were paid later? |
| Payment Method Mix | Which payment methods do teams use, in which state, and how many need authorisation again? |
| Gateway Payment Success Ratio | What share of attempts succeed on each gateway, month by month? |
| Refunds Report | Which refunds were made, to where, and for how much? |
| Credit Book | How much credit does each wallet hold now, how much of it the team bought, how much is free, and how much free credit expires in 30 and 60 days? Internal teams are left out unless you select **Include internal teams**. The split uses the rule for free credit above, so its totals match Business Summary. |
| Credit Wallet Movements | What went in and out of each wallet, and why? |
| Monthly Usage vs Invoiced | Did every metered unit reach an invoice? |
| Billing Projection | What is a group of teams about to be billed, from the latest projection batch? |
| Billing Invariant Violations | Which billing rules are broken now? This covers money invariants and readiness checks. Use the Summary view for a count per check. |
| Webhook Lag | How late do gateway webhooks reach us, how long do we take to process them, and how many failed or were sent again? |

## Revenue & Margin

Revenue is the pre-tax amount of the Billable invoices of external teams. Cancelled and Waived invoices and the invoices of internal teams are not revenue. MRR and YTD Revenue, Services Revenue and Revenue by Region use this rule. Select **Include internal and waived** to add the waived and internal amounts back. The profitability reports, the P&L and Cloud Overview dashboards, and the Invoiced vs collected charts on Billing Health use the same rule. To see what internal teams used, open Internal Usage and Waivers.

| Report | Question it answers |
|---|---|
| MRR and YTD Revenue | What is the monthly recurring revenue, and the revenue for the year so far? |
| Services Revenue | How much revenue comes from metered services such as AI tokens, email and PDF? |
| Revenue by Region | How much revenue does each region earn, recurring and usage, and what share of its currency's total is that? |
| Service Profitability | Which services to push, fix, reprice or drop? Revenue, direct cost, gross profit, margin, customers and usage per service, with price and cost per unit. |
| Plan Performance | Which plans are best? Servers, customers, MRR, bare metal cost, margin and CPU used per plan, and revenue per unit of the resource the fleet runs out of first. |
| Metered Add-ons | What does each metered add-on include, and what does it charge above that, per currency? |

## Customers & Growth

These reports open from Customers & Growth and Business Summary.

| Report | Question it answers |
|---|---|
| Customer Growth | How did each customer's MRR move in one month, and why: new servers, upgrades, downgrades or removed servers? Which customers are new, and which left and for what reason? The summary shows MRR at the start and the end, new and churned customers, and net revenue retention. |
| Customer Lifetime | What did each customer pay, cost and earn us over every month we recorded? It also shows the first month paid, the months paying, MRR and subscriptions now, active payment methods and the average days late. Customers that lose money come first. |
| Customer Profitability | Who makes us money? Revenue by VMs and services, direct cost, gross profit and margin per team, with allocated and used vCPUs and memory. Group by Server or Service, or filter one team, to drill down. |
| New Signups | Which teams signed up, and how far did each get: billing profile, payment method, first payment? A first payment is money the customer paid: an invoice paid by the gateway or by paid-in credit, or a credit top-up. Welcome credit alone does not count. |
| Involuntary Churn | Which teams were suspended for non-payment, and which came back? |
| Trial Sites | How many trial sites started per product and month, how did they end, and what did they cost? |

### How the first payment is tracked

A team tries to pay when it adds a card or mandate, orders credit, or pays an invoice. The First Payment dashboard groups each team by its first try month and puts it in one outcome:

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

A month is final 30 days after it ends. Every failure keeps the gateway's failure code and, where the bank gives one, its decline code. Use **Payment methods that failed** and **Declined top-ups** in the dashboard's Detail line to open the records.

## Capacity & Unit Economics

These reports open from Unit Economics and Bare Metal Yield.

| Report | Question it answers |
|---|---|
| Unit Economics | Grouped by who pays, region or team: what is the bare metal cost, the list value, the cash revenue and the margin? The Idle Capacity row closes the total to the metal bill. |
| Free vs Paid Consumption | What do servers that pay nothing cost us? Servers, allocated and used resources, revenue and bare metal cost per machine and who pays. |
| Internal Usage and Waivers | What did our own teams use, and how much was waived? |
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
- Who pays is checked in this order, and the first match wins: Our Own Team (Billing Profile marked internal), Free Trial (the server runs a free trial site), Paying Customer (the team's payer state is Paying, see [MRR and run rate](#mrr-and-run-rate)), Not Paying Yet (anything else). A Paying Customer's server earns its list rate times the money share of the team's latest invoice.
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
| Money share | The part of the team's latest invoice that money paid: payment method, bought credit, the tax paid from bought credit, and TDS, divided by the invoice total. From 0 to 1. |
| MRR | Run rate times money share. Free credit counts as a discount, so a team that free credit pays for has MRR 0. |

The latest invoice is the team's newest Billable invoice with a total above 0 that is Outstanding, Overdue or Paid. Waived and Cancelled invoices are skipped. For the end of a month, it is the newest invoice for a period that began in that month or before.

Each team has one payer state. The first match wins:

| Payer state | Rule |
|---|---|
| Paying | Money paid part of the latest invoice. |
| Owing | The latest invoice is issued and unpaid. |
| Not Charged Yet | The team has an active payment method or bought credit, and money has not paid its latest invoice. |
| Free Credit Only | Anything else. |

The run rates of the four states add up to the run rate. Example: a team runs servers worth ₹10,000 a month. Its latest invoice of ₹5,000 was paid ₹1,500 by card and ₹3,500 by free credit. Its run rate is ₹10,000, its money share is 0.3, its MRR is ₹3,000, and its state is Paying.

## Month figures

`central.billing.report._month_figures.month_figures(month)` gives the figures of one billed month as one dictionary. The monthly Money Update reads it. It reuses the code of the reports above, so its numbers match them.

| Section | What it contains | Read from |
|---|---|---|
| `headline`, `previous` | Billed revenue, cash collected, paid by free credit, held and waived, for the month and for the month before | The month's invoices and lines |
| `mrr` | MRR, the run rate, and the run rate and team count of each payer state | The Subscription Change ledger and each team's latest invoice, today |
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
| Month Figures: billed, cash collected, paid from bought credit, free credit, held, waived and the part our own teams used, customers, failed invoices, payment success, money in and out | For the last closed month, every day until the 10th of the next month. On the 10th the job sets Month Figures Frozen On, and the figures do not change after that. |
| Month End State: MRR, run rate, who pays, customer size limits, customers who pay, money owed, credit left, bare metal cost by who uses it, our own teams at list price, and margins | For the current month, every day. The last write in the month is the state at the month's end. |
| Money In and Out: advance received, refunded, disputes opened and lost with their amounts | With the month figures for the last closed month, and with the month end state for the current month, to today. |

Advance received is money customers paid into their wallets. It is an advance, not revenue: it becomes revenue only when an invoice uses it, as Paid From Bought Credit. Disputes come from [Payment Dispute](#payment-dispute).

The first migrate writes the month figures of every closed month that has invoices. It cannot rebuild the state at the end of a past month, so those fields are empty for months before the first migrate.

## Customer month

Customer Month keeps one row per external team per month: how its MRR and run rate moved and what it paid. Customers & Growth and the Customer Growth and Customer Lifetime reports read it. The same 23:45 IST job writes it.

| Fields | Meaning | When the job writes them |
|---|---|---|
| MRR, MRR Last Month | What the team pays a month in money, in INR, at the end of the month and at the end of the month before. See [MRR and run rate](#mrr-and-run-rate). | For the current month, every day. The last write in the month is the month's end. |
| Run Rate, Run Rate Last Month, Subscriptions, Payer State | What the team's open subscriptions bill a month at list price, and how the team pays at the end of the month. | With the MRR. |
| From New Servers, From Removed Servers, From Upgrades, From Downgrades | The change in run rate, one subscription at a time. Run Rate minus Run Rate Last Month is new servers, minus removed servers, plus upgrades, minus downgrades. A pause counts as a removed server. | With the MRR. |
| Movement | New, Reactivated, Expansion, Contraction, Flat or Churned, by MRR. New is the first month a team pays with money. Reactivated is a team that had MRR in an earlier month. | With the MRR. |
| Churn Reason | Non-payment when we suspended the team in the month, or its servers run and its latest invoice is unpaid. Free Credit when its servers run and free credit paid its latest invoice. Paused when every subscription that billed is paused. Else Cancelled. | With the MRR, for a churned team. |
| Billed, Cash Paid, Paid by Free Credit, Cost, Profit | The month's invoices, and what the team's servers and usage cost us. | For the last closed month, every day until the 10th of the next month. Then Month Closed On is set and they do not change. |
| First Paid Month | The cohort: the first month whose invoice the team paid in cash. | On every write. |
| Segment, Counted in Growth | Customer size: Small, Medium or Large by run rate, and whether the team reaches the minimum MRR for growth percentages. | With the MRR. |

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
| Will Fail | The run cannot draft the invoice, for example because the team has no billing currency, or the run cannot charge it, for example because the team has no payment method or the amount is above the limit for a charge without the customer. The reason column tells which. A team that the projection could not rate is also here, with the error. |
| Held | The run drafts the invoice but holds it for Billing Details, Accounting Sync or GSTIN Check. |
| Will Charge | The run charges the amount in To Charge to the payment method in Pays With. |
| Credit Covers It | The wallet pays the full bill. |
| Below Minimum | The bill is below the minimum invoice amount, so the run skips it. |
| Nothing to Bill | The team has nothing billable, is an internal team, or gets a cost report only. |

To Charge is the bill less withheld TDS and less the credit that the run draws first, in the same order as the run. The bill uses the usage of the month so far, scaled to the full month.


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

Money is in INR. USD counts at the rate of the month, the same as Business Summary. Before the 10th of the next month the dialog shows that the figures can change. From the 10th the month is frozen, and every section but Next run gives the same text each time.

## Metal Server Day

Metal Server Day keeps how full each Active Metal Server was on one day, one row per machine per day. A job writes it every day at 23:45 IST with the same figures as Metal Capacity grouped by machine. The Bare Metal Utilisation dashboard reads it, so it can show the trend over days.

| Fields | Meaning |
|---|---|
| Physical, Sellable | What the machine has, and that less the host reserve. Sellable vCPUs apply the CPU overcommit. |
| Allocated, Of Which Platform | What the servers on the machine hold, Atlas's platform servers included, and the platform part. |
| Used | CPU and memory measured on the host, the average of the last day. Disk use is not measured yet. |
| Has Usage | The region's telemetry answered for the machine. Without it, Used and Of Which Platform read 0 and the dashboard leaves Used out. |

The job writes a row again when it runs again on the same day. A day before the first run has no row.
