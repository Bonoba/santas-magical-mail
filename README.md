# Senior Hustle

A friendly, mobile-responsive marketplace for adults 55 and older to post work they need done and find paid tasks. Membership, searching, messages, and basic job listings are free. Optional featured listings cost **$3 for seven days** through Stripe Checkout, paid once with no subscription. Boosts appear before ordinary listings only in matching searches, and do not promise views or responses.

## Included

- Warm green, cream, and peach design with friendly task emojis, readable text, large buttons, keyboard focus styles, and mobile layouts.
- Self-confirmed 55+ membership, password hashing, signed sessions, CSRF protection, and basic authentication throttling.
- Search shared job listings by keyword, city/neighborhood, category, minimum pay, and pay basis; filter for flexible hours and no vehicle required.
- Post free listings and close/reopen your own jobs.
- Private in-site messages and replies. Member email addresses are never displayed on job listings.
- Stripe-hosted checkout for optional boosts, signed webhook verification, amount/currency/owner checks, and duplicate-event protection.
- SQLite local database and PostgreSQL hosted database support. The hosted app uses an isolated `senior_hustle` schema, with row level security enabled and no client access policies. For managed deployment, apply the schema separately, grant a dedicated server login access only to this schema through server-only RLS policies, and set DATABASE_MANAGED=1. Local automatic initialization requires schema/table owner privileges.
- Free Meet & Connect invitations for friendship, activities, and dating, with private replies and community report/block controls.
- No fabricated jobs, customers, reviews, or income claims.

## Run locally

Requires Python 3.11 or newer.

```sh
python -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
python app.py
```

Visit http://127.0.0.1:8000. The local database is created automatically in `instance/`. Keep this folder private and back it up if using it for real data. The local server is for development only; Render runs Gunicorn.

```sh
python -m unittest discover -s tests -v
```

## Render with no monthly software charge

The included Blueprint selects Render's **free** web plan and provisions **no paid resources**. Use a separate free Supabase PostgreSQL database for saved accounts, jobs, and messages. Render's free local filesystem is temporary; the app deliberately refuses to start on Render with a local SQLite database. Do not use Render's 30-day-expiring free PostgreSQL for permanent job data.

Free services have limits: Render may sleep when idle and take time to wake up; Supabase may pause after a week of low activity. Free plans cannot promise always-on service or unlimited growth. No paid upgrade is automatic in this code. Check plan choices and account settings before deployment.

Deployment needs a GitHub/GitLab/Bitbucket repository connected to Render and a persistent database. No repository or live service has been created by this bundle.

1. Push these files to a new repository, without `instance/`, `.env`, or any passwords.
2. Create or recover a **free** Supabase project. Use its PostgreSQL session-pooler connection string (IPv4 compatible) and add `sslmode=require`. Keep the credential server-side, never in the HTML.
3. Create a Render Blueprint from that repository using `render.yaml`. Supply `DATABASE_URL`. Render generates `SECRET_KEY`; the Blueprint sets secure cookies. Start without Stripe; free jobs and messages work immediately.
4. Open the resulting HTTPS site. Register two test accounts; post, search, and exchange messages. Confirm `/health` returns `{"status":"ok"}` and restart to verify database persistence.
5. Connect Stripe as below, then repeat with test-mode payment before switching to live mode.

Build command: `pip install -r requirements.txt`

Start command: `gunicorn 'app:create_app()' --bind 0.0.0.0:$PORT --workers 1 --threads 4 --timeout 60`

Health check: `/health`

The Blueprint is checked against Render's published JSON schema. Render CLI validation and a hosted PostgreSQL integration test still need to run in the deployment environment.

## Stripe setup

Set these **server environment variables** on the new Senior Hustle service. Do not change the Santa website's variables.

| Variable | Purpose |
| --- | --- |
| `STRIPE_SECRET_KEY` | Your Stripe secret key. Start in test mode. Use live credentials only after account activation and testing. |
| `PUBLIC_BASE_URL` | The exact public HTTPS URL of this Senior Hustle site, with no path or query. |
| `STRIPE_WEBHOOK_SECRET` | Signing secret for this site's `/stripe/webhook` endpoint. Each endpoint has its own secret. |

Subscribe the Stripe endpoint to `checkout.session.completed` and `checkout.session.async_payment_succeeded`. The signed webhook activates boosts even if a buyer closes their browser; the success page also retrieves the Checkout Session directly as a fallback. Only verified $3 USD payments activate a seven-day boost. Test payments never pay out real money. Card details stay on Stripe's checkout page. The app requires a webhook signing secret before enabling boost checkout.

Using your standard Stripe account means boost revenue goes to that account; no Stripe Connect marketplace subscription or payout integration is required. Members arrange payment for actual work directly; the platform does not collect job wages.

Stripe processing fees are deducted from successful boost payments. Standard US domestic-card pricing was 2.9% + 30 cents when checked December 11, 2026, leaving about **$2.61** from a $3 boost before taxes or other applicable fees. International cards, currency conversion, disputes, and optional services may cost extra. See https://stripe.com/pricing for current terms. This project contains no paid ads or recurring charges.

## Current limits and launch work

This is a working first version, not an already published public service. Age is self-reported, not identity verified. Password recovery, email verification, email message alerts, and a moderation dashboard are not included. Community reporting/blocking is included; job-level reporting is not. Complete those and operator contact/privacy/terms information before promoting broadly. Login throttling is basic and should be tuned for the deployed proxy; no claim of a completed security audit is made. Hosted PostgreSQL and real Stripe delivery must be verified during deployment. Never load test user data into the public site.

See `LAUNCH_PLAN.md` for zero-budget outreach copy and a realistic path to the first local members.

## References checked

- Render free hosting: https://render.com/docs/free
- Render Blueprint spec: https://render.com/docs/blueprint-spec
- Supabase free plan: https://supabase.com/pricing
- Stripe pricing: https://stripe.com/pricing
