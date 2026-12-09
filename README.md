# Santa's Magical Mail — working Flask starter

## Run locally

Install Python 3.10+ and run:

```bash
python -m venv .venv
source .venv/bin/activate  # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python app.py
```

Open http://127.0.0.1:5000. The **sample PDF** works immediately. Checkout requires Stripe configuration.

## Packages and hosted checkout

| Package | Price | PDF contents |
| --- | --- | --- |
| Magical PDF Letter | $6.99 | One personalized letter |
| Deluxe Santa Letter | $9.99 | Premium letter with favorite activity and encouragement, plus Nice List certificate |
| Family Christmas Bundle | $17.99 | One to three individual letters in one PDF |

The site currently runs in test mode. A Payment Link is configured for each package; server API keys are not used. Adults supply the personalization on the website. Its opaque order reference is passed to Stripe as `client_reference_id`.

Runtime configuration, stored privately in Render:

- `STRIPE_MODE`: `test` or `live`; must match the links and webhook.
- `STRIPE_WEBHOOK_SECRET`: endpoint signing secret.
- Basic: `STRIPE_PAYMENT_LINK_URL`, `STRIPE_PAYMENT_LINK_ID`.
- Deluxe: `STRIPE_PAYMENT_LINK_DELUXE_URL`, `STRIPE_PAYMENT_LINK_DELUXE_ID`.
- Family: `STRIPE_PAYMENT_LINK_FAMILY_URL`, `STRIPE_PAYMENT_LINK_FAMILY_ID`.

Each link redirects after completion to `/success?session_id={CHECKOUT_SESSION_ID}`. Signed `checkout.session.completed` and `checkout.session.async_payment_succeeded` notifications unlock downloads only after the paid status, package link ID, fixed USD amount, and environment match the saved order. Duplicate events are safe. The success page waits for notification delivery and never grants access based solely on URL parameters.

Before real sales, configure corresponding live-mode links and a live webhook, verify the completed card-payment flow, and provide durable order storage. Render's free local filesystem does not preserve SQLite orders across deployments or instance replacement. Do not switch mode until those launch requirements are addressed.

## Validation

```
pip install -r requirements-dev.txt
python -m unittest -v test_checkout
```

Tests cover package previews and page counts, price tampering, signed fulfillment, delayed payment, wrong-link rejection, and migration of existing basic-letter orders. Bundled DejaVu fonts ensure consistent PDF rendering; their license is in `fonts/LICENSE.txt`.

## Important launch notes

- This is a runnable **starter**, not a fully hosted production business. You must supply accounts, hosting, domain, and keys. Hosting, processing, and advertising may incur costs.
- PDF delivery is immediate after verified payment. No postal fulfillment, email automation, admin dashboard, taxes, or refunds automation are implemented.
- The address field is stored but **not printed** on the PDF; it is optional and unnecessary for digital delivery. Remove it if you do not offer mailed letters.
- Children’s data: obtain details from adults, collect the minimum needed, publish a privacy policy, and implement retention/deletion controls. Consult legal guidance on COPPA and applicable privacy laws before launch.
- SQLite needs a persistent volume and is appropriate for modest traffic; for national scale migrate to hosted PostgreSQL, use a secure object store, rate limits, backups, email receipts, and monitoring.
- Ensure a domain name and product branding do not infringe third-party trademarks.
- Use `gunicorn app:app` behind HTTPS. Do not use Flask debug mode on a public server.

## National marketing launch checklist

1. Create a landing page with example (watermarked) PDFs and clear pricing.
2. Publish SEO pages such as "personalized Santa letter printable", "letter from Santa PDF", and "Santa letter for siblings".
3. Share short original videos showing the printable result on Pinterest, Instagram Reels, and TikTok, aimed at adults.
4. Offer a parent referral coupon and a 3-letter family bundle after implementing coupon logic.
5. Partner with parent newsletters, local holiday fairs, and family bloggers. Never directly target children with marketing or collect data from children.
6. Measure conversion, refunds, customer support response time, and ad acquisition cost before spending on national ads.
