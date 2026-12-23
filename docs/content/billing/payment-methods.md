---
title: Payment methods
description: Add a card so that Frappe Cloud can collect each invoice automatically.
sidebar_position: 2
---

Add a card so that Frappe Cloud can collect each invoice automatically. You can add more than one payment method and set the order in which they are charged. When you pay each invoice yourself, your payment methods are not charged automatically. See [How you pay](#how-you-pay).

:::note
You need the Owner, Admin, or Billing role to add, order, or remove payment methods.
:::

## Before you begin

Add your billing details first. Frappe Cloud needs your currency, legal name, and address before you can add a payment method or credit. A billing address in India also needs its state, because the GST on your bills depends on it. Until you add the state, GST is charged as IGST. **Billing > Overview** shows **Your bills carry IGST 18% until you add your state.** with your GST rate. Click **Add state** to add it. When they are missing, **Billing > Payments** shows **Add your billing details**. Click **Add billing details**. If the legal name is empty, the form fills in the team owner's name. Your invoices show this name, so if a company pays, change it to the company's registered name. Complete the form, and click **Save**. The **Add payment method** dialog then opens, so you can add a card at once.

## How payment methods are used

The **Payment methods** card on **Billing > Payments** lists your prepaid credits and your payment methods in the order they are used.

<picture>
  <source srcset="../media/dark/billing/payment-methods.webp" media="(prefers-color-scheme: dark)">
  <img src="../media/light/billing/payment-methods.webp" alt="The Payment methods card with prepaid credits, a Visa card marked Primary, and Add another card">
</picture>

- An invoice uses your prepaid credits first.
- When you pay automatically, Frappe Cloud then charges the payment method marked **Primary**. See [How you pay](#how-you-pay).
- When a charge fails, the next method, marked **Fallback 1**, **Fallback 2**, and so on, is charged.

While your wallet has a balance, the wallet is the primary and every card is a fallback.

A payment method that is not active, for example one that waits for your bank, shows after the active methods. It has no **Primary** or **Fallback** label and is not charged.

## How you pay

The **How you pay** card on **Billing > Payments** shows how your invoices are paid. Your wallet always pays first. Then:

- **You pay automatically**: when your wallet is short, Frappe Cloud charges your **Primary** payment method. In INR, your card or UPI pays only amounts up to its limit, at most ₹15,000. With no active payment method, add one, or add credit, to pay the rest. Until then, the rest stays open on the invoice.
- **You pay each invoice yourself**: INR billing only. Frappe Cloud emails you each invoice, and you pay what your wallet does not cover. Your payment methods are not charged automatically, even for a debit you were notified of before you switched.

Teams billed in INR can switch between the two. Other teams pay automatically; a team that is paused can switch back to it. Click **Change**, select **Pay automatically** or **Pay each invoice yourself**, and click **Confirm**. The change applies to every unpaid invoice, from its next payment. Only the Owner, Admin, or Billing role sees **Change**. Making a payment method **Primary**, or adding one, does not change how you pay.

When **Automatic payments are paused** shows, an INR bill was more than your card or UPI can pay automatically, or your mandate stopped working. Click **Choose how to pay**. Your services keep running.

## Add a card

1. Go to **Billing > Payments**.
2. On the **Methods** card, click **Add another card**. When you have no payment method, click **Add card** in the summary panel.
3. Select **Card**. Click **Continue**.
4. Billed in INR: complete the card on the Razorpay page that opens. Other currencies: type the card details in the secure card field, then click **Add card**.

<picture>
  <source srcset="../media/dark/billing/add-method.webp" media="(prefers-color-scheme: dark)">
  <img src="../media/light/billing/add-method.webp" alt="The Add payment method dialog with the Card option, Visa and Mastercard marks, and a Continue button">
</picture>

In the secure card field, Frappe Cloud validates the card with a small temporary charge, and refunds it at once. Do not close the dialog while it shows **Validating…**. Frappe Cloud never sees your full card number.

The dialog can ask for a phone number. A phone number is required to set up automatic card payments, and it is saved to your billing profile.

The options in the dialog depend on your billing currency. Teams billed in INR see **Card** (Visa, Mastercard, or RuPay) and **UPI**, for UPI Autopay. Razorpay processes both, and you authorise them on your bank's page. A card you add in INR is saved as a Razorpay card mandate. It is authorised for a higher amount, but Frappe Cloud charges it automatically only up to ₹15,000 at a time. A card saved through Stripe keeps working, and you do not need to add it again. That card and a UPI Autopay mandate are authorised for a maximum amount per debit: your spend limit plus GST, but not more than ₹15,000. UPI Autopay is not available when your spend limit plus GST is ₹1,00,000 or more.

When you add UPI Autopay, the UPI tile shows this maximum, and the mandate is registered for it.

Some banks and UPI apps allow less for Autopay. If Frappe Cloud lets your team choose a limit, the dialog shows the **Mandate limit** field with the maximum filled in. Enter a lower limit in whole rupees. If your last invoice was more than the limit you enter, the dialog tells you. A bill above the limit is paid from credits or from another payment method. If your team cannot choose a limit, the dialog shows no **Mandate limit** field. To ask for a lower limit, contact support.

Your bank can also set a lower limit than the one you asked for. When your bank confirms the mandate, or later lowers its limit, Frappe Cloud keeps the bank's limit, and you get an email and an in-app notice: "Your bank set a lower UPI Autopay limit".

When your spend limit goes up, a UPI Autopay mandate below the new amount shows **Re-auth needed**, and you get a notice to authorise it again. A mandate with a limit that you or your bank set below the maximum does not show **Re-auth needed**. To raise its limit, remove it and add UPI Autopay again. Frappe Cloud also checked each UPI Autopay mandate once when GST was added to the maximum. A mandate below your spend limit plus GST shows **Re-auth needed** even if your spend limit did not change. Until you do, it is still charged, up to its old maximum.

A card you saved earlier keeps the maximum it was authorised for. A bill above that maximum is charged to your next payment method. If no payment method can take the bill, your account shows **Action Required** and you pay the bill by hand. To raise the maximum, remove the card and add it again. To authorise automatic payments, Razorpay charges ₹1. Frappe Cloud refunds it after the authorisation succeeds. Amex and Diners cards cannot be charged automatically. Add credit instead.

### When a card network has its own option

Sometimes a payment provider cannot save one card network for automatic payments. Then the dialog shows that network as a separate option, for example **Mastercard**, and the **Card** option lists the other networks. Pick the option that shows your card's network. The card is saved through a different provider, and it keeps working there. For a team billed in USD, that provider can be Razorpay. It charges US$1 to authorise the card and refunds it. A card issued in India cannot pay in USD.

If you see "This card can't be saved for auto-pay right now" or "This UPI ID can't be saved for auto-pay right now", choose another option, or add credit instead. If Razorpay charged ₹1 or US$1 to authorise it, Frappe Cloud refunds that charge. Otherwise, you are not charged. Saved methods and one-time payments are not affected.

### When you see "Too many failed attempts"

After 5 failed attempts in a row, you must wait before you try again. The message tells you how long, for example "Too many failed attempts. Try again in 28 minutes." The wait gets longer with each failure, to 24 hours after the 10th. Only a card or account that your bank declines, or a bank verification that fails, counts as a failed attempt. If you close the bank's window or cancel, you can try again at once. Failed top-ups count too. A bank that is down or asks you to try again later does not count.

When the wait starts, a card setup or card top-up that is still open in another window is closed. If you try a card in it, the dialog shows the wait. A UPI or netbanking window that is already open is not closed, but you cannot open a new one until the wait ends.

Your failed attempts in all your teams count together. The count goes back to zero when you add a payment method, when a top-up you make is paid, or after 7 days with no failed attempt. To try again sooner, contact support. When support clears the wait for a team, you can try again in that team only. In your other teams, you must still wait.

### When your bank must confirm a card or UPI Autopay

Razorpay charges a card or UPI Autopay automatically only after your bank confirms the authorisation. Until your bank confirms it, the method shows **Waiting for your bank** in **Billing**, and Frappe Cloud does not charge it. When the bank confirms it, the method becomes active. If the bank does not approve it, the method shows **Failed**. Add another card or UPI ID, or add credit. Frappe Cloud refunds the ₹1 authorisation charge in both cases.

If you pause a UPI Autopay mandate or a card authorisation in your bank or UPI app, the method shows **Paused** and Frappe Cloud does not charge it. Frappe Cloud checks each authorisation with Razorpay every day, so after you resume it the method becomes active again within a day. If you cancel it, Frappe Cloud removes the method from **Billing**. If your bank stops approving it, the method shows **Failed**. In both cases, Frappe Cloud charges your other active payment method, if you have one. If you do not, your account shows **Action Required** until you add another payment method or add credit.

## If you do not finish adding a method

You can close the bank's page or the dialog at any time. Start again at once: an unfinished setup does not block a new one. When you start a new card setup, Frappe Cloud cancels the unfinished card setup. About 30 minutes to 1.5 hours later, it refunds any ₹1 authorisation charge the setup took and removes any card or UPI authorisation it saved at the gateway. If you used the same card or UPI account again, it keeps that authorisation for your new payment method.

When you close the UPI Autopay window, or start a new UPI Autopay setup, Frappe Cloud ends the unfinished UPI setup at once. If a try failed, the setup shows **Failed**. If you made no try, it is not saved. If Razorpay shows that you approved it, it is saved. If Razorpay is still processing a payment for the setup, Frappe Cloud does not end the setup then, so an approval in progress is still saved.

A card or UPI setup that is not finished in 24 hours is not saved. If a UPI Autopay try failed, the setup shows **Failed**. Otherwise, Frappe Cloud sends an email and an in-app notice: "Your card or UPI setup was not finished, so it was not saved. Add it again from Billing." If you add a payment method after you start that setup, you do not get the notice. You get at most one such notice a day.

You can close the window after you authorise a card or UPI Autopay on the bank's page. Frappe Cloud still saves it when Razorpay confirms the payment. The method shows in Billing, and the ₹1 authorisation charge is refunded. If you then added the same card again and that setup finished first, the earlier setup is not saved a second time. Its ₹1 authorisation charge is refunded. If you set up a second UPI Autopay mandate, the newer mandate stays. The earlier one is not saved, and its ₹1 authorisation charge is refunded.

You can close the window after you add a card in the secure card field or on the card page. Frappe Cloud still saves it when Stripe confirms the card. Frappe Cloud makes the same small check charge and refunds it at once. The card shows in Billing.

A setup that is still not finished after 7 days is not saved, whatever its state at the gateway. Frappe Cloud refunds any ₹1 authorisation charge and removes any card or UPI authorisation at the gateway. It does not send the notice for a setup this old.

If you finish a setup after it expired, Frappe Cloud does not save it. It refunds the ₹1 authorisation charge and removes the card or UPI authorisation at the gateway.

Frappe Cloud gives back the ₹1 and removes the authorisation through the payment gateway. If the gateway cannot be reached, Frappe Cloud tries again every hour for 7 days. After that, the support team completes it by hand.

## Change the order

1. On the **Methods** card, click the **⋯** menu on a payment method.
2. Click **Move up** or **Move down**.

To charge a method first, click **Primary payment method** in the same menu. This option is not available while your wallet has a balance, because credits pay first.

## Remove a payment method

1. On the **Methods** card, click the **⋯** menu on the payment method.
2. Click **Remove**.
3. Click **Remove** to confirm.

Invoices then use your other methods, if any. With no payment method and no credit, you cannot create a server.

## Payment method states

| Label | Meaning |
| --- | --- |
| **Primary** | Charged first after credits, when you pay automatically. |
| **Fallback 1**, **Fallback 2** | Charged in this order when the methods above fail, when you pay automatically. |
| **Re-auth needed** | The mandate's maximum is below your spend limit plus GST. It is still charged, up to that maximum. Authorise it again to cover larger bills. |
| Any other status | The method is not active and is not charged. |

## See also

- [How billing works](/billing/overview)
- [Invoices](/billing/invoices)
- [Credits and spend limits](/billing/limits)
- [Troubleshooting](/help/troubleshooting)
