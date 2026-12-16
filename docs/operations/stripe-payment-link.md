# Stripe checkout and email delivery

The release candidate uses a single A$49 AUD payment and a 14-day full refund on request. Confirm those launch terms before activating the live link. Keep `site/checkout.json` empty at `url` until a test-mode order arrives with all files. Only `site/` is published by Pages. The repo is public and ignores the paid customer files. Keep a private backup and transfer the six files listed in `server/email_automation.py` to the lead VM over authorised SSH or private storage.

## Set up email on the lead VM

Use an existing authenticated SMTP relay for hello@fitsek.com when available. Otherwise use an approved provider with a suitable free allowance. Verify your sending domain and configure the provider’s SPF and DKIM records. Set up DMARC in line with your domain policy. The API and worker share the existing Fitsek service user and /var/lib/fitsek.

1. Release the site PDF and VM code. Install the six customer files under `/home/ubuntu/fitsek/products/paid-recomp-system/` on the VM, readable by the service user. Do not add them to the Pages artifact or public repository. Open the free PDF from `https://fitsek.com/downloads/7-day-desk-worker-recomp-reset.pdf`.
2. Create `/etc/fitsek/email.conf` owned by root with mode 0600. Add the names below and set values through your secret-management process. Quote values containing spaces. Use SMTP STARTTLS on 587 or implicit TLS on 465.
3. Configure your edge protections for signup abuse before enabling email. The API checks the allowed Origin, explicit consent and the existing honeypot, and queues one sequence per address. Origin can be forged by a bot. Use edge rate limiting or an equivalent signup abuse control and keep an eye on SMTP quotas. Exclude unsubscribe paths and webhook request bodies from access logs so tokens and order details stay private.
4. Start with `FITSEK_EMAIL_ENABLED=0` while installing the units. Use the commands below on the deployed checkout. Set it to 1 once the sender and edge protections are ready, then restart the lead service. The timer picks up new deliveries within about 15 seconds when idle. Existing entries in `leads.jsonl` are untouched and receive no automatic backfill.
5. Submit one owned test email through the free signup form and confirm the PDF link, sender and reply address. Verify the day-1, 3, 7 and 14 schedule against the outbox in staging. Open unsubscribe and submit the confirmation before a later scheduled message. For an opt-out received by email, process it in the same outbox by setting the corresponding subscriber’s `unsubscribed` flag. Honour opted-out addresses across any other Fitsek mail tools. [ACMA email consent and unsubscribe guidance](https://www.acma.gov.au/avoid-sending-spam).

```text
FITSEK_EMAIL_ENABLED=0
FITSEK_SMTP_HOST=
FITSEK_SMTP_PORT=587
FITSEK_SMTP_USER=
FITSEK_SMTP_PASSWORD=
FITSEK_EMAIL_FROM="Fitsek <hello@fitsek.com>"
FITSEK_STRIPE_WEBHOOK_SECRET=
FITSEK_STRIPE_PAYMENT_LINK_ID=
FITSEK_STRIPE_LIVE=0
```

```sh
sudo install -m 644 server/ops/fitsek-email.service server/ops/fitsek-email.timer /etc/systemd/system/
sudo install -D -m 644 server/ops/fitsek-leads-email.conf /etc/systemd/system/fitsek-leads.service.d/email.conf
sudo systemctl daemon-reload
sudo systemctl restart fitsek-leads
sudo systemctl enable --now fitsek-email.timer
```

## Create and test the Stripe link

1. In Stripe Dashboard test mode, create **Fitsek 12-Week Recomp System** with a fixed, one-time **A$49.00 AUD** price and quantity one. Keep discounts and price adjustments off. If tax applies, configure inclusive pricing so the charged total stays A$49.
2. Create a [Stripe Payment Link](https://docs.stripe.com/payment-links/create) for that price. Ensure Stripe collects the delivery email, shows the product inclusions and links to the [Fitsek terms](https://fitsek.com/terms.html). Enable Stripe receipts. Use Stripe’s confirmation page or redirect to `https://fitsek.com/product.html?checkout=success`. The redirect has no delivery capability.
3. In Stripe Workbench, add an event destination to `https://leads.fitsek.com/stripe/webhook` for `checkout.session.completed` and `checkout.session.async_payment_succeeded`. Use Stripe’s full Checkout Session event payload. Copy the endpoint’s signing secret and the Payment Link’s internal ID into `email.conf`. Keep live mode off for testing and restart `fitsek-leads` after changing settings. [Stripe fulfilment docs](https://docs.stripe.com/checkout/fulfillment.md?ui=full-page) · [Stripe signature docs](https://docs.stripe.com/webhooks/signature)
4. Buy once with Stripe test payment details and an owned test email. Confirm the webhook response, the worker's delivery and the ZIP contents. Replay the same event and confirm it queues no extra email. Test the asynchronous success path if offering delayed methods. An unsigned request, pending payment or event for another Payment Link cannot release files. A matching paid session with the wrong amount or currency returns 422 so the mismatch can be investigated.
5. Repeat setup in live mode with the live signing secret and link ID. Set `FITSEK_STRIPE_LIVE=1`, restart the API and verify the timer. Set `url` in `site/checkout.json` to the public `https://buy.stripe.com/…` link, then deploy Pages. Keep secret values off the static site and out of Git. Confirm the CTA goes to the intended Stripe price. A paid live smoke test requires an authorised purchase.

## Support, recovery and rollback

- For a missing order, verify payment status, email and session ID in Stripe Dashboard. Review `journalctl -u fitsek-email.service` for delivery failures. The journal reports the template, exception class and attempt, without dumping recipients or provider responses.
- A Stripe 204 means the event was processed or skipped. Check the outbox and inbox for actual delivery. The worker retries SMTP failures with backoff up to eight attempts. Once resolved, reset `attempts` and set `due` to the current Unix time for the verified pending row, or send the ZIP manually after verifying payment. Confirm the inbox before requeueing an ambiguous send. A process failure after relay acceptance can retry the same stable Message-ID.
- Protect `email-outbox.sqlite` and its backups as customer data. Keep purchase and subscription records only as long as you need them, and reconcile support and deletion requests across logs, the outbox and the relay.
- To stop taking orders, deactivate the Payment Link in Stripe and redeploy with `url` empty. To pause SMTP, disable the timer and stop the worker service. To pause enrolment and webhook intake, set `FITSEK_EMAIL_ENABLED=0` and restart the lead service. Preserve the outbox so pending items can be reconciled before restarting.
- Add the Notion duplicate URL to `notion-template-link.txt` once the duplicate flow works from a signed-out account. The shipped tracker works independently of Notion. The paid guide ships as Markdown. Export it to PDF in a follow-up release if desired.
