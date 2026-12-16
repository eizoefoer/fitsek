#!/usr/bin/env python3
"""Regression tests for the public Stripe checkout bridge."""
from __future__ import annotations

import json
import unittest
from pathlib import Path
from html import unescape
from urllib.parse import parse_qs, urlsplit

ROOT = Path(__file__).resolve().parents[1]
SITE = ROOT / "site"


class FirstSaleFunnelTests(unittest.TestCase):
    def test_product_page_has_a_tracked_stripe_checkout_cta(self) -> None:
        product = (SITE / "product.html").read_text(encoding="utf-8")
        self.assertIn('data-track="checkout_start"', product)
        self.assertIn('data-checkout-link', product)
        self.assertIn('/checkout.js', product)
        self.assertNotIn('Checkout is not open yet', product)

    def test_checkout_config_is_safe_by_default_and_runtime_script_rejects_non_stripe_urls(self) -> None:
        config = json.loads((SITE / "checkout.json").read_text(encoding="utf-8"))
        url = config["url"]
        self.assertIsInstance(url, str)
        if url:
            parsed = urlsplit(url)
            self.assertEqual(("https", "buy.stripe.com"), (parsed.scheme, parsed.netloc))
            self.assertNotIn(parsed.path, {"", "/"})
        self.assertTrue(config["setup_guide"].endswith("/docs/operations/stripe-payment-link.md"))
        script = (SITE / "checkout.js").read_text(encoding="utf-8")
        self.assertIn('https://buy.stripe.com/', script)
        self.assertIn('checkout_start', script)
        self.assertIn('checkout_unavailable', script)

    def test_fallback_opens_signup_and_preserves_campaign_query(self) -> None:
        product = (SITE / "product.html").read_text(encoding="utf-8")
        fallback = product.split("data-checkout-fallback", 1)[1]
        url = urlsplit(unescape(fallback.split('href="', 1)[1].split('"', 1)[0]))
        self.assertEqual((url.path, url.fragment), ("/", "signup"))
        self.assertIn('id="signup"', (SITE / "index.html").read_text(encoding="utf-8"))
        self.assertEqual(parse_qs(url.query), {
            "utm_source": ["site"],
            "utm_medium": ["product"],
            "utm_campaign": ["fitsek_12_week_waitlist"],
        })

    def test_weekly_review_reports_checkout_intent_and_sales(self) -> None:
        review = (ROOT / "automation/business_review.py").read_text(encoding="utf-8")
        self.assertIn('Checkout-start events', review)
        self.assertIn('Completed-sale events', review)
        self.assertIn('No checkout starts', review)


if __name__ == "__main__":
    unittest.main()
