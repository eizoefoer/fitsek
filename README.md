# Fitsek

Faceless, low-friction body recomposition funnel for busy desk workers.

## Repo structure

- `site/` — GitHub Pages static landing site.
- `content/social/` — 30-day social calendar and post drafts for Instagram/Facebook approval-mode scheduling.
- `content/email/` — email/nurture copy.
- `products/free-lead-magnet/` — free lead magnet source.
- `products/paid-recomp-system/` — roadmap and local private customer files. The public repository excludes the paid delivery bundle.
- `products/paid-recomp-system/` — minimum viable paid product files.
- `assets/social/` — generated faceless social visuals/templates.
- `automation/` — reporting/check scripts; no secrets.
- `analytics/` — schema, manual metrics template, generated reports.
- `docs/operations/analytics-heatmap-plan.md` — privacy-light traffic, first-party events, and heatmap-style reporting plan.
- `docs/` — strategy, compliance, operations.
- `server/` — optional VM lead/event API.

## Checkout and email delivery

Fitsek’s release candidate uses a one-time A$49 Stripe Payment Link. The product page shows the free reset while the checkout URL is empty. The existing leads API can queue the PDF email and follow-ups for new signups and deliver the private product bundle after a signed, paid Stripe event. See the [Stripe and email activation runbook](docs/operations/stripe-payment-link.md) for VM setup, test checkout and rollback.

The blog is served as static HTML. After editing a Markdown article under `site/blog/`, run `python3 scripts/build_blog.py` with the Python Markdown package installed and include the generated HTML in the same change. Add new article URLs to `site/sitemap.xml`.

## Local checks

```bash
python3 scripts/validate_site.py
python3 automation/social_copy.py audit --days 21
python3 automation/business_review.py --period daily --write
python3 automation/heatmap_report.py --write
~/.hermes/scripts/project_agent_sdlc.py detect --repo . --format text
python3 -m http.server 8080 -d site
```

## Release

GitHub Pages deploys `site/` after `scripts/validate_site.py` passes. Pull requests targeting `main` run the validation job without deploying; pushes/workflow dispatches to `main` deploy after validation.

## Meta automation

Meta/Facebook/Instagram automation remains approval-first. See `docs/operations/meta-api-workflow.md` for the current Graph API path, required App Review permissions, token refresh commands, social-copy polish gate, Instagram due-post publisher, profile-refresh renderer/publisher (`automation/render_profile_social_refresh.py`, `automation/meta_profile_refresh.py`), and verification watchdog.

### VM browser login bridge

The Oracle VM runs a visible Hermes browser session for Meta login and approval work. It reuses Hermes' local Chrome CDP endpoint, so after a human logs in through noVNC, Hermes can control the same browser profile through CDP.

From this repo on the local workstation, open an SSH tunnel:

```bash
ssh -i ../oracle_instance/ssh-key-2026-05-01.key \
  -L 6082:127.0.0.1:6082 \
  -L 9222:127.0.0.1:9222 \
  ubuntu@192.9.160.136
```

Keep that SSH session open, then open:

```text
http://127.0.0.1:6082/vnc.html?host=127.0.0.1&port=6082&autoconnect=true&resize=remote
```

Log in to Meta Business Suite or the Meta Developer Dashboard in that browser. After login, ask Hermes to continue through the VM browser; it uses `http://127.0.0.1:9222` internally.

Important limitation: the Instagram Graph `IG User` object is read-only (`Creating/Updating/Deleting` are unsupported). Fitsek can publish feed/reels/stories by API, and the Facebook Page profile picture can be changed by API, but the Instagram profile avatar still requires an authenticated manual UI step if `has_profile_pic` is `false`.

To check or restart the browser bridge on the VM:

```bash
systemctl --user status hermes-browser-cdp.service hermes-browser-novnc.service --no-pager
systemctl --user restart hermes-browser-cdp.service hermes-browser-novnc.service
```

Do not expose ports `6082`, `5902`, or `9222` publicly. They are intentionally loopback-only and should be accessed through the SSH tunnel.

## Security

Never commit `.env`, API keys, lead exports, logs with emails, Meta tokens, Stripe/payment keys, or email provider credentials.

## Agent workflow

Agentic work in this repository is governed by [`AGENTS.md`](AGENTS.md). Before meaningful repo edits, run the SDLC preflight helper, use a feature/fix/agent branch or worktree, and record handoff/job-ledger state. Agents should keep `.agents/project-memory.json`, `.agents/task-log.jsonl`, `.agents/handoff-capsules/`, and relevant README/setup docs updated before considering work complete.
