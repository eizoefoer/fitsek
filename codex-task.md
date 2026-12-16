# Fitsek Monetization & Product Delivery Task

## Context
- Static site on GitHub Pages (`site/`), deployed to fitsek.com
- Free lead magnet: 7-Day Desk Worker Recomp Reset (`lead-magnet.html`)
- Paid product: 12-Week Recomp System (`product.html`) - currently no checkout
- Lead capture posts to `https://leads.fitsek.com/signup`
- Stripe Payment Link is the chosen checkout (no monthly fees)
- `checkout.json` currently empty: `{"url": ""}`

## Requirements

### 1. Product Delivery System
Create digital product files under `products/paid-recomp-system/`:
- `12-week-recomp-system.md` (comprehensive guide in Markdown, convert to PDF later)
- `tracker-template.xlsx` (Google Sheets/Excel tracker - create as CSV + instructions)
- `meal-template-pack.md` (protein anchors, meal templates)
- `notion-template-link.txt` (Notion duplicate link placeholder)
- `README-delivery.md` (delivery instructions)

### 2. Email Automation
Create `server/email_automation.py`:
- Lead magnet delivery email (immediate, with PDF download)
- Nurture sequence (Day 1, 3, 7, 14) - value emails, no hard sell
- Product delivery email (post-purchase, with all files)
- Use existing leads.fitsek.com infrastructure or add SendGrid/Mailgun free tier
- Templates in `server/email_templates/`

### 3. Affiliate/Partner Monetization
Create `content/affiliate-links.md`:
- Curated fitness equipment (resistance bands, dumbbells, walking pad)
- Supplement recommendations (protein, creatine - evidence-based only)
- Tracking tools (apps, wearables)
- Course/platform affiliates (if relevant)
- Disclosure compliance

### 4. Improve product.html
Enhance with:
- Clear pricing (AUD)
- What's included (visual breakdown)
- Social proof structure (placeholder for testimonials)
- FAQ expansion
- Money-back guarantee terms
- Better checkout CTA

### 5. Update checkout.json
Document Stripe Payment Link creation steps

### 6. Add Blog/Content for SEO
Create `site/blog/` with:
- `desk-worker-recomp-guide.md`
- `protein-anchors-explained.md`
- `walking-for-fat-loss.md`
- `weekly-review-template.md`

## Constraints (from AGENTS.md)
- Free resources first
- No secrets in git
- Faceless brand
- No medical claims
- General fitness/wellness only

## Validation
Run: `python3 scripts/validate_site.py`