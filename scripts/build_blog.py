#!/usr/bin/env python3
"""Render the Fitsek blog source articles as the static Pages output."""
from html import escape
from pathlib import Path

import markdown

BLOG = Path(__file__).resolve().parents[1] / "site" / "blog"


def page(title, slug, description, body):
    return f"""<!doctype html>
<html lang="en-AU">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{escape(title)} — Fitsek</title>
  <meta name="description" content="{escape(description)}">
  <link rel="canonical" href="https://fitsek.com/blog/{slug}">
  <link rel="icon" href="/assets/brand/favicon.svg" type="image/svg+xml">
  <link rel="stylesheet" href="/styles.css">
  <script defer src="https://static.cloudflareinsights.com/beacon.min.js" data-cf-beacon='{{"token":"8db9f27461f9485aa8b7223ecf528865"}}'></script>
  <script defer src="/app.js"></script>
</head>
<body class="page">
  <header class="site-header">
    <a class="brand" href="/"><img class="brand-mark brand-mark-image" src="/assets/brand/fitsek-instagram-avatar.png" alt=""><span>Fitsek</span></a>
    <nav aria-label="Main"><a href="/">Home</a><a href="/#signup">Free reset</a><a href="/blog/">Blog</a></nav>
  </header>
  <main class="content-page narrow">
{body}
    <p class="microcopy">General fitness education. See our <a href="/disclaimer.html">fitness disclaimer</a>.</p>
  </main>
  <footer class="site-footer"><nav aria-label="Legal"><a href="/privacy.html">Privacy</a><a href="/terms.html">Terms</a><a href="/disclaimer.html">Disclaimer</a></nav></footer>
</body>
</html>
"""


def build():
    cards = []
    for source in sorted(BLOG.glob("*.md")):
        text = source.read_text(encoding="utf-8")
        heading, intro, _ = text.split("\n\n", 2)
        title = heading.removeprefix("# ")
        slug = source.with_suffix(".html").name
        (BLOG / slug).write_text(page(title, slug, intro, markdown.markdown(text)), encoding="utf-8")
        cards.append(f'<article><h2><a href="{slug}">{escape(title)}</a></h2><p>{escape(intro)}</p></article>')
    body = '<h1>Fitsek Blog</h1>\n<div class="grid two">\n' + "\n".join(cards) + "\n</div>"
    (BLOG / "index.html").write_text(page("Fitness for desk workers", "", "Strength, walking, meal and weekly review guides for desk workers.", body), encoding="utf-8")


if __name__ == "__main__":
    build()
