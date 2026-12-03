# Ledgerline lead pipeline

Takes every new lead through three steps: **describe** (what do we know about it), **categorize** (what is
it) and **process** (act on it). Integrations are HubSpot, Stripe, QuickBooks, Zendesk and Slack.

By default everything runs offline: the integrations use an in-memory fake backend and the LLM step uses a
local heuristic model.

## Quick start

```bash
uv sync
uv run pytest

# Dry run (describe + categorize only) on a CSV with the sales/leads.csv columns
uv run ledgerline classify source-data/sales/leads.csv --data-dir source-data --since 2026-08-01 --until 2026-10-31 -o outcomes.csv

# Also run step 3 (emails, tickets, Slack, HubSpot writes). Asks for confirmation against real APIs.
uv run ledgerline classify source-data/sales/leads.csv --data-dir source-data --limit 20 --execute

# One message, no actions
uv run ledgerline classify-message "SSO broke and nobody can log in" --email x@oakfielddigital.example --data-dir source-data

# One HubSpot lead, exactly as the webhook would process it
uv run ledgerline process-hubspot-lead 123456

# Webhook server on :8000 (OpenAPI docs at /docs)
uv run ledgerline serve
```

`LEDGERLINE_DATA_DIR` (or `--data-dir`) points at the data room, kept in `source-data/` (not in git). It enables the CSV sources (customers,
contacts, lead history, tickets) and seeds the mock integrations, so matching behaves like production.

## Before going live

Everything runs on mocks until `.env` says otherwise. Work through these in order. The steps marked
**check** are assumptions made without access to the real accounts.

### 1. HubSpot

- [ ] Create a private app and put its token in `LEDGERLINE_HUBSPOT_TOKEN`. It needs:
  - read/write on leads,
  - read on contacts and companies,
  - write on meetings,
  - transactional email.
- [ ] Create the custom lead properties listed under [HubSpot setup](#hubspot-setup). Without them every
  lead update fails.
- [ ] **Check** the lead status property and its values. The pipeline now **writes** statuses (Working,
  Disqualified, Duplicate, Nurture, and the new **Routed to account manager** and **Routed to support**), so every
  one it uses must exist. Add the two new ones to the lead status options (or pipeline stages). Map pipeline stages with
  `LEDGERLINE_HUBSPOT_STATUS_MAP` and set `LEDGERLINE_HUBSPOT_LEAD_REASON_PROPERTY` if the portal already has a
  disqualification reason property. The defaults assume the status is in
  `hs_pipeline_stage`, with `Working` and `Nurture` as values. For a pipeline stage, HubSpot stores the stage's
  internal ID, not its label. Set `LEDGERLINE_HUBSPOT_LEAD_STATUS_PROPERTY`,
  `LEDGERLINE_HUBSPOT_LEAD_WORKING_STATUS` and `LEDGERLINE_HUBSPOT_LEAD_NURTURE_STATUS`.
- [ ] **Check** that the lead object type is `0-136` in your portal. The webhook handler filters on it.
- [ ] Make sure the account has the transactional email add-on. Then create four transactional emails:
  - the invitation, from "Reply to demo request" in `source-data/docs/templates/sdr.md` → `LEDGERLINE_HUBSPOT_INVITE_EMAIL_ID`;
  - the three follow-ups in `docs/followup_emails.md` → `LEDGERLINE_HUBSPOT_FOLLOWUP_EMAIL_IDS` (in order).
- [ ] Subscribe the app's webhook to:
  - lead `object.creation`;
  - lead `object.propertyChange` on the status property and `hubspot_owner_id`.

  Point it at `https://<your host>/webhooks/hubspot` and put the app's client secret in
  `LEDGERLINE_HUBSPOT_CLIENT_SECRET`.
- [ ] **Decide** whether to keep each form message on the lead too (a lead property, set by the form or a workflow),
  and put its name in `LEDGERLINE_HUBSPOT_LEAD_MESSAGE_PROPERTY`. HubSpot overwrites the contact's `message` with
  every form fill, so without it, the repeat-submission rule categorizes a person's earlier leads without their
  messages.
- [ ] Connect each AE's inbox to HubSpot. If you don't, replies aren't logged, and the follow-ups won't stop
  when a lead replies.
- [ ] Give each AE a HubSpot Meetings booking link.

### 2. Team and content files

- [ ] Copy `src/ledgerline_pipeline/data/team.toml` and fill in the **real HubSpot owner IDs**, emails and
  booking links. The bundled ones are placeholders. Point `LEDGERLINE_TEAM_FILE` at the copy.
- [ ] Check that account manager names match the `account_manager` column in `customers.csv`. Leads from a
  customer whose AM isn't listed go to the default (Daniel Banerjee).
- [ ] Copy `src/ledgerline_pipeline/data/followups.toml` and replace the placeholder blog URLs with the live
  ones. Point `LEDGERLINE_FOLLOWUPS_FILE` at the copy.
- [ ] Set `LEDGERLINE_HOLIDAYS` for the coming year.

### 3. Other integrations

- [ ] **Stripe:** a restricted key that can read customers and subscriptions goes in
  `LEDGERLINE_STRIPE_API_KEY`. For the webhook, also set `LEDGERLINE_STRIPE_WEBHOOK_SECRET`.
- [ ] **QuickBooks:** set the production base URL (`https://quickbooks.api.intuit.com`), the realm ID and an
  OAuth access token. QuickBooks access tokens expire after an hour, and **this project doesn't refresh them
  yet**. Until a refresh step is added, either keep the token fresh from outside or remove `quickbooks` from
  `LEDGERLINE_CUSTOMER_MATCHERS`.
- [ ] **Zendesk:** set the subdomain URL, an agent email and an API token. The agent must be able to create
  tickets and search them.
- [ ] **Slack:** create a bot with `chat:write`, set `LEDGERLINE_SLACK_BOT_TOKEN`, and invite the bot to
  `#inbound-leads`, `#account-management` and `#support-escalations` (or the channels you set).
- [ ] **Customer CSV matcher:** `customers.csv` is an export, so it goes stale. Either refresh the mounted data
  room regularly, or remove `csv` from `LEDGERLINE_CUSTOMER_MATCHERS` and rely on HubSpot, Stripe and QuickBooks.

### 4. LLM

- [ ] Set `LEDGERLINE_LLM_MODE=anthropic` and `LEDGERLINE_LLM_API_KEY`.
- [ ] Check the classification on a sample before trusting it:
  `uv run ledgerline classify source-data/sales/leads.csv --data-dir source-data --with-message --limit 20 --llm anthropic`.
  Compare the categories with what a person would decide.

### 5. Web service

- [ ] Set all three webhook secrets: `LEDGERLINE_HUBSPOT_CLIENT_SECRET`, `LEDGERLINE_STRIPE_WEBHOOK_SECRET` and
  `LEDGERLINE_FORM_WEBHOOK_TOKEN`. While one is unset, that check is skipped.
- [ ] Serve it over HTTPS behind a proxy. Make sure the request URL the app sees is the public URL, or
  HubSpot signature checks fail.
- [ ] Set `LEDGERLINE_WEB_PORT` if 8000 is taken on the host.

### 6. Switch on, carefully

- [ ] Set `LEDGERLINE_TRANSPORT_MODE=http`.
- [ ] Dry runs first. These read from the real APIs but send nothing:
  - `uv run ledgerline classify ... --limit 20` (no `--execute`)
  - `uv run ledgerline follow-ups` (no `--execute`)
- [ ] Run one test lead end to end: create it in HubSpot with your own email address, then run
  `uv run ledgerline process-hubspot-lead <id>`. Check:
  - the lead's properties,
  - the email you receive,
  - the Slack post,
  - for a support message, the Zendesk ticket.
- [ ] Start the web service: `docker compose up -d --build`. Then watch the first few real leads in the logs.

### 7. Frontend (only for local demo of categorization engine)

- [ ] Set `LEDGERLINE_FRONTEND_PORT`, and `LEDGERLINE_FRONTEND_BACKEND_URL` if the backend isn't the `web` service.

### 8. Scheduled jobs

- [ ] Edit `LEDGERLINE_DIR` in `docker/crontab` to the project's path on the server.
- [ ] Decide on sending hours. `0 */4 * * *` also runs at midnight and 4am. For working hours only, use
  `0 8-20/4 * * 1-5`. Times are the server's time zone.
- [ ] Create `reports/` next to `compose.yaml` for the weekly review CSV, and decide who receives it.
- [ ] Install both jobs: `(crontab -l 2>/dev/null; cat docker/crontab) | crontab -`. After the first run, check
  `followups.log`.

## Frontend (`frontend/`)

A small Vue app for trying the classifier on a file.
1. Choose a CSV file or paste CSV text in the `leads.csv` format.
2. Click **Start processing**. The rows are sent to the backend's `POST /classify`, and the input section
   collapses to a one-line header showing the source, the row count and the status (processing time, done,
   failed). Click **Input** to expand it again; choosing a new file or clearing the input also expands it.
3. The resulting `outcomes.csv` appears as a table, with a summary by category and a download button.

The table has dropdown filters:
- **category**, **initial status** and **final status** (`new_status`), each listing the values present with
  counts;
- **two disqualified reason filters**, because `outcomes.csv` has a `disqualified_reason` column in both parts:
  - **disqualified_reason (source)** is the uploaded file's own column, the rep's original reason ("Too small",
    "Vendor pitch", "Spam or test"...);
  - **Disqualified reason (pipeline)** is the pipeline's NO-GO reason (`spam`, `vendor pitch`, `student`,
    `duplicate`...);
- **status match** and **reason match**, each "matches" or "changed" (from `status_changed` / `reason_changed`).
- **call invitation**, "yes" or "no" (from `call_invitation`). A "true" cell is highlighted in the table.

Each filter is a checkbox dropdown, so you can pick **several values**. 

Values within one filter are alternatives: Category = ICP-LEAD + NON-ICP LEAD shows both. 
Different filters must all match. They also combine with a free-text search. Counts update to reflect the other filters, so
you can see the effect of a combination before choosing it. 

**Layout.** The page fits the window: the results table takes the remaining height and scrolls inside, in both
directions, with its header row fixed. On screens under 500px tall the page scrolls instead, and the table is
one screen tall, scrolling vertically inside.

Clicking a category chip in the summary adds or removes that category, and there's a toggle to hide the source columns.

**No actions are taken.** `/classify` only describes and categorizes: no emails, tickets, Slack posts or HubSpot
writes. It is limited to `LEDGERLINE_WEB_CLASSIFY_MAX_ROWS` rows (5000).

**Running it**

Unpack files from data room into `source-data/` directory and run docker compose:

```bash
docker compose up -d --build        # frontend on http://localhost:8080, backend as `web`
LEDGERLINE_FRONTEND_PORT=18080 LEDGERLINE_WEB_PORT=18000 docker compose up -d --build   # other host ports
```

**Development**

```bash
cd frontend && npm install && npm run dev                   # Vite dev server, /api -> http://localhost:8000
BACKEND_URL=http://localhost:18000 npm run dev              # another backend
npm test                                                    # CSV parser tests
```

**Backend address.** The browser only talks to the frontend. nginx forwards `/api/*` to `BACKEND_URL`, so no
CORS setup is needed. `BACKEND_URL` defaults to `http://web:8000`, the Compose service, and is read when the
container starts:
- in Compose: `LEDGERLINE_FRONTEND_BACKEND_URL=http://other-host:8000 docker compose up -d frontend`;
- standalone: `docker run -e BACKEND_URL=... -p 8080:8080 ledgerline-frontend`.

**Cost and privacy.**
- With `LEDGERLINE_LLM_MODE=anthropic`, every row with a message is one LLM call.
- The UI has **no login**. Anyone who can reach it can upload leads and spend tokens.
- Uploaded files contain personal data.

Keep it on an internal network, or put it behind your SSO proxy.

## `classify` output

One row per lead, in three parts:

1. **Source:** every column of the input CSV, exactly as read.
2. **An empty column**, separating input from output.
3. **Outcome:** the category and reasons, then the status comparison, the describe-step fields, the company
   lookup, token usage, actions and errors. `category_matches_initial` is the last column.

**Status comparison.** Each category implies a CRM status and reason, using the wording of `sales/leads.csv`:

| Category | `new_status` | `new_disqualification_reason` |
|---|---|---|
| ICP-LEAD, NON-ICP LEAD, REVIEW | Working | (none) |
| EX-SALES | **Routed to account manager** | Existing customer |
| EX-SUPPORT | **Routed to support** | Existing customer |
| NO-GO (duplicate) | Duplicate | Repeat submission |
| NO-GO (unresponsive) | Unresponsive (kept) | (none) |
| REVIEW (repeat, no reply) | Nurture | (none) |
| NO-GO (spam / vendor pitch / student / competition) | Disqualified | Spam or test / Vendor pitch / Student or researcher / Suspected competitor |
| NO-GO (no company) | Disqualified | No company information (a new value: add it to the reason property in HubSpot) |

The comparison columns:
- `initial_status` / `initial_disqualification_reason`: the lead's values before the pipeline.
- `status_changed` / `reason_changed`: a literal comparison with the new values.
- `status_locked`: `true` when the status was **not** changed because the lead's owner isn't an SDR. The
  `LEDGERLINE_SDR_OWNERS` setting is a JSON list of owner names (as in the `owner` column) and/or HubSpot
  owner IDs, for example `["Jules Tan", "1005"]`. CSV leads match on the name. Leads loaded from HubSpot match
  on their `hubspot_owner_id`, which the webhook and `process-hubspot-lead` now read. Add or remove people as the team changes. Leads with no owner yet count as the SDR queue,
  and an empty list means no restriction. A locked lead keeps its status and reason, but
  `category_matches_initial` still shows whether the category agrees with what its owner decided.
- `status_protected`: `true` when the status was **not** changed because the lead's current status is protected.
  `LEDGERLINE_PROTECTED_STATUSES` is a JSON list, default `["Nurture", "Unresponsive", "Converted to opportunity"]`. This applies to SDR-owned leads too.
  The status and reason are kept. The category's actions still run, apart from the ICP invitation.
- `call_invitation`: `true` when processing the lead sends the call (demo) invitation email.
  `call_invitation_reason` names the AE who sends it, or says why not (not ICP-LEAD, owner is not an SDR, status
  stays Nurture, no HubSpot lead to transfer, already invited...). The ICP handler applies the same check before
  sending. When the lead was processed, it reports what actually happened. In a dry run (`classify`, the
  frontend) it predicts the outcome: a CSV lead is judged as if it were a HubSpot lead, and a HubSpot lead's earlier
  invitations are not read. Also logged as `call_invitation` in `lead.done`.
- `category_matches_initial`:
  - `true` when the category agrees with the earlier status and reason. A `Working` lead that later became
    `Unresponsive` or `Converted to opportunity` still agrees.
  - `false` when they disagree.

The same fields are logged in each lead's `categorize.done` event.

## The pipeline

### 1. Describe (`pipeline/steps/describe.py`)

All sources run concurrently. A source that fails is recorded in `profile.errors`, and the lead is still
described from the others.

| Field | How |
|---|---|
| `existing_customer_id` | Every enabled **customer matcher** runs in parallel. All hits are kept, as `backend/customer_id`, `;`-separated (e.g. `hubspot/C1051;stripe/cus_C1051;quickbooks/1051;csv/C1051`). |
| `previous_leads_count` | Earlier leads in `sales/leads.csv` with the same email, business email domain or company name. |
| duplicate | An earlier lead from the same email within `LEDGERLINE_DUPLICATE_WINDOW_DAYS` (30). |
| `company_data` | Only if **not** an existing customer: HubSpot company record by domain, then by name (name, domain, city, country, industry, employees). |
| `is_no_company` | No company lookup result and no real company name on the form. |
| `is_personal_email` | Email domain is on the personal list (gmail, outlook, disposable...) **and** the address has no support tickets. |
| `is_competition` | Company or domain matches a competitor from `team.toml` (from the battlecards), or the message reads as competitor research with certainty ≥ 0.8. |
| `is_student` | The email address or company name contains "school" or "university", or the job title contains "Research assistant", "MBA candidate" or "Student" (case-insensitive). |
| `message_with_support` | The LLM check (Claude Haiku by default) of the message: `support:0.85` or `vendor_pitch:0.90` when it reads that way. The full intent (purchase, spam, student, competitor, unclear) and certainty are kept too. |
| ICP | The `source-data/docs/icp.md` criteria, using company lookup data first and form data second. |

Customer matchers are pluggable (`pipeline/sources/customers.py`): `hubspot` (company with lifecycle stage
customer), `stripe` (active subscription, by email then domain), `quickbooks` (active customer by name) and
`csv` (`customers.csv` + `contacts.csv`). Pick them with `LEDGERLINE_CUSTOMER_MATCHERS`. To add one, register a
factory with `@register_matcher("name")`.

### 2. Categorize (`pipeline/steps/categorize.py`)

These are pure rules with no I/O, checked in this order. The first rule that matches decides.

| # | Category | When |
|---|---|---|
| 1 | **NO-GO LEAD** (kept) | the lead's reason is **Vendor pitch** or **Suspected competitor** (or "suspected competition"), **whatever its status**: NO-GO with that reason |
| 2 | **NO-GO LEAD** (unresponsive) | the lead's initial status is **Unresponsive**: NO-GO with reason `unresponsive`. Its status stays Unresponsive (not Disqualified). |
| 3 | **NO-GO LEAD** (junk, competition, student, message) | in this order: junk (`spam`), `is_competition` (`competition`), `is_student` (`student`), or the message is spam / vendor pitch / student / competitor with certainty ≥ 0.7. `disqualified_reason` says which. These come before every rule below, so a duplicate student is `student`, not `duplicate`. |
| 4 | **NO-GO LEAD** (no company) | a **personal email** **or** **no company information** (either one is enough): NO-GO, reason `no company`, status Disqualified / **No company information** (a value to add in HubSpot). Runs before the duplicate and existing-customer rules, so it also applies to existing customers flagged with a personal email (rare: an address with support tickets is never flagged as personal) and to Duplicate leads that want to buy. |
| 5 | **NO-GO LEAD** (disqualified by a non-SDR) | the lead's initial status is **Disqualified** and its owner (name or HubSpot owner ID) is **not** in `LEDGERLINE_SDR_OWNERS` (e.g. an AE disqualified it): NO-GO, status and reason kept as they are. Needs `LEDGERLINE_SDR_OWNERS` set; a lead with no owner doesn't count. Rules 1–4 can claim such a lead first; its status stays locked either way. |
| 6 | **REVIEW** (repeat, no reply) | the lead's initial status is **Duplicate**, its previous lead from the same email was **ICP-LEAD** or **NON-ICP LEAD**, and the message says it's another attempt because nobody got back to them (`is_repeat_no_reply`): REVIEW with status **Nurture**. A 3rd attempt is treated like the 2nd. In a batch (`classify`, the frontend), the earlier lead is categorized in the same run. For a single HubSpot lead (webhook, `process-hubspot-lead`), the contact's earlier leads are fetched from HubSpot, at most `LEDGERLINE_PREVIOUS_LEADS_LOOKUP` (3) of the most recent, and categorized as a dry run, with no lookup of their own, so it never recurses. |
| 7 | **REVIEW** (duplicate that wants to buy) | the lead's initial status is **Duplicate**, it has a message, and the message intent is **purchase** with certainty **above 0.7**: REVIEW with status **Nurture**. Not for existing customers (rule 8 routes them to EX-SALES). |
| 8 | **NO-GO LEAD** (duplicate) / EX-SALES / EX-SUPPORT | a repeat submission from the same email in the last `LEDGERLINE_DUPLICATE_WINDOW_DAYS` (30): NO-GO `duplicate`, unless it's from an **existing customer** whose message is a **purchase** or **support** enquiry with certainty **above 0.7**, which becomes **EX-SALES** or **EX-SUPPORT**. |
| 9 | **EX-SUPPORT** | existing customer and the message is a support request (certainty ≥ 0.6); below 0.6 it's REVIEW |
| 10 | **EX-SALES** | existing customer, anything else (upgrade, downgrade, seats, features, or no message) |
| 11 | **REVIEW** | a support request with no matching customer, or a vague message (unclear, or certainty < 0.6) |
| 12 | **ICP-LEAD** | matches the ICP, and the message wants to buy (or there is no message) |
| 13 | **NON-ICP LEAD** | outside the ICP, and the message wants to buy |
| 14 | **REVIEW** | everything else (e.g. outside the ICP with no message) |

### 3. Process (`pipeline/steps/process.py`)

| Category | Action |
|---|---|
| ICP-LEAD | The AE is picked by company size, following the sales playbook: under 200 staff goes to Nick or Leila, 200 and over to Owen or Grace. The same lead always gets the same AE. The AE sends the demo invitation (`sdr.md` "Reply to demo request") through the HubSpot transactional email API. The lead is assigned to that AE, the invitation fields are set, and a post goes to Slack `#inbound-leads`. It is never sent twice to the same lead. |
| NON-ICP LEAD | Manual review, high priority; Slack `#inbound-leads` |
| EX-SALES | Status **Routed to account manager**. Owner: the account manager set in `LEDGERLINE_EX_SALES_ACCOUNT_MANAGER` (a name or HubSpot owner ID from the team file; empty = the team file's default account manager). Slack `#account-management`, naming the customer's own account manager too. |
| EX-SUPPORT | Status **Routed to support**. A Zendesk ticket is created and its ID written to the lead. Owner: the account manager who manages the customer (from `customers.csv` or the HubSpot company owner; the default account manager if unknown). Slack `#support-escalations`. |
| REVIEW | Manual review, normal priority; Slack `#inbound-leads` |
| NO-GO LEAD | Disqualified with the reason |

**When the ICP invitation is sent.** Only when the lead really ends up with the AE as a Working lead:
- it is a HubSpot lead, so the new owner can be written;
- the chosen AE is an account executive in the team file;
- its resulting status is Working. A protected Nurture or Unresponsive lead keeps its status, so it isn't invited.

Otherwise the reason is recorded under `skipped`. The lead is still assigned to the AE when it's in HubSpot.

Every category also writes the describe/categorize results to the HubSpot lead. A failed Slack post or
email is recorded in `result.errors` and doesn't stop the HubSpot update. Handlers are registered per
category with `@handles(Category.X)`.

**Lead status.** After the category's action, the processor writes the status that category implies (see
[`classify` output](#classify-output)) to the HubSpot lead, with its reason:
- the status goes to `LEDGERLINE_HUBSPOT_LEAD_STATUS_PROPERTY`;
- the reason goes to `LEDGERLINE_HUBSPOT_LEAD_REASON_PROPERTY` (default `ledgerline_disqualified_reason`), in the
  CRM's own wording, for example "Spam or test";
- `ledgerline_disqualified` is set to true for Disqualified and Duplicate.

It is written only when the status or reason actually changes, and never when the lead's current status is in
`LEDGERLINE_PROTECTED_STATUSES` (default `["Nurture", "Unresponsive", "Converted to opportunity"]`). For a protected status, the rest of step 3
still runs, except the ICP invitation, which needs the lead to end up as Working. The lead's current values are read from HubSpot
when it is loaded.

**Leads not owned by an SDR are left alone.** If the owner isn't on `LEDGERLINE_SDR_OWNERS` (and the lead has an
owner), step 3 does nothing for it:
- no action (no reassignment, email, Zendesk ticket or Slack post);
- no HubSpot property write, not even the analysis fields.

The lead is still described and categorized, so it appears in the `classify` output and in the logs. The log
event is `process.skipped` instead of `process.done`.

This applies to the new-lead pipeline only. The lead-update rule and the follow-up job are about leads an AE has
taken, so they still act on AE-owned leads.

**Status values.** If HubSpot stores the status as a pipeline stage, map each status name to its stage ID with
`LEDGERLINE_HUBSPOT_STATUS_MAP`, for example `{"Disqualified": "1234567", "Duplicate": "1234568"}`. Working and
Nurture use `LEDGERLINE_HUBSPOT_LEAD_WORKING_STATUS` and `..._NURTURE_STATUS`. The same map translates values back
when a lead is read.

Setting a lead to Working doesn't send an invitation by itself. The lead-update rule also needs an account
executive as the owner and no earlier invitation.

### Lead updates (`pipeline/steps/lead_updates.py`)

When an AE picks up a lead in HubSpot, the update webhook checks three conditions:
- The lead's status is **Working**.
- Its owner is one of the **account executives** in `team.toml`.
- **None of the invitation fields is set** (`call_invited`, `last_invitation_email_sent_at`,
  `invitation_emails_sent`).

If all three hold, the pipeline runs the ICP invitation workflow for that AE:
1. It sends the demo invitation email from the owner (the AE isn't re-picked by size).
2. It creates a HubSpot **meeting** owned by the AE, with the booking link, linked to the lead and its contact.
3. It sets the invitation fields and `ledgerline_meeting_id`.
4. It posts to Slack.

Notes:
- The meeting is created only after the email succeeds, so a failed send leaves no orphan meeting.
- The pipeline's own HubSpot writes also trigger update events. They do nothing, because the invitation
  fields are already set.
- HubSpot sends one event per changed property. A per-lead lock stops a status change and an owner change
  that arrive together from both inviting, and the email's `sendId` blocks a repeat send across instances.
- The status property and its Working value are settings: `LEDGERLINE_HUBSPOT_LEAD_STATUS_PROPERTY`
  (default `hs_pipeline_stage`) and `LEDGERLINE_HUBSPOT_LEAD_WORKING_STATUS` (default `Working`). For a
  pipeline stage, use the stage's internal ID.

To run the check for one lead by hand: `uv run ledgerline handle-lead-update <lead id>`.

### Invitation follow-ups (`pipeline/followups.py`)

`uv run ledgerline follow-ups` is a dry run that lists what is due. Add `--execute` to send. Run it once a
day, from cron or a scheduler. It picks up every lead that is **Working**, has an invitation date
(`ledgerline_last_invitation_email_sent_at`) and hasn't had its sequence stopped.

| Step | When | Email |
|---|---|---|
| Follow-up 1 | 2 working days after the invitation | A published customer story for their firm type (from `data/followups.toml`) |
| Follow-up 2 | 3 working days after follow-up 1 | Another time, or a recorded walkthrough instead of a call |
| Follow-up 3 | On or after day 10 (and at least 2 working days after follow-up 2) | A short open-door note |
| Nurture | 3 working days after follow-up 3 | None. Status set to nurture, `ledgerline_nurture_reason = no response`. Not disqualified. |

The copy is in `docs/followup_emails.md`. It has no deadlines, no "last chance" and no prices. Each email is
sent from the lead's AE, with replies going to the AE.

**Stopping.** Before each step, the sequence stops for good (`ledgerline_followup_stopped_reason`) if, since
the invitation:
- the contact **replied**: a date in `hs_sales_email_last_replied`;
- the contact **booked**: a date in `engagements_last_meeting_booked`, or `ledgerline_call_scheduled_at` /
  `call_happened_at` set on the lead;
- the contact **opened a support ticket**: a Zendesk search by requester email.

The lead's AE gets a Slack note. The contact properties checked are settings, so you can add other reply or
booking signals.

**Pacing:**
- At most one step per lead per run, so a job that didn't run for a week doesn't send a burst.
- Nothing is sent at weekends or on `LEDGERLINE_HOLIDAYS`.
- Each send has a `sendId` of `followup<n>-<lead id>`, so HubSpot rejects a repeat.
- `--today YYYY-MM-DD` simulates a date.

### Weekly review of NO-GO leads (`pipeline/weekly_review.py`)

`uv run ledgerline weekly-review` picks up to **15** NO-GO leads for a person to check. It's a dry run by
default; add `--execute` to mark the leads in HubSpot. It considers leads that:
- were created in the last 7 days, or with `--date YYYY-MM-DD` in the 7 days **ending with that date**. The whole
  day is included, in UTC, so `--date 2026-11-09` covers 3 Nov 00:00 to 10 Nov 00:00. Leads created later are
  left out, which makes it possible to re-run any past week;
- haven't been in a sample yet (`ledgerline_weekly_review` empty or false);
- are NO-GO: categorized NO-GO by the pipeline, or disqualified in HubSpot. The second part includes reps' own
  "Too small" disqualifications, which the pipeline never makes.

It fills the 15 slots in this order, at most 3 per group. A lead counts in the first group it matches:

| Group | Lead |
|---|---|
| `too_small` | disqualified as "Too small" |
| `billing_match` | matched a Stripe or QuickBooks customer |
| `buying_language` | message mentions seats, pricing, a quote, a demo, a plan, an upgrade, a new office... |
| `low_certainty` | message read with certainty below 0.8 |
| `random` | the remaining slots: a random sample of the other NO-GO leads |

**How the sample is drawn.** The random choices use the ISO week of the window's last day as the seed, so a re-run in the same week gives
the same sample. Use `--seed` to override it.

**Marking.** With `--execute`, each selected lead gets `ledgerline_weekly_review = true`, which also keeps it out
of later samples.

**The output** is `weekly_review.csv` (or `--out`), with the group, the lead's details, its status, reason and
category, and the message. The empty `reviewer_agreed` column is for the reviewer's notes. Record the verdict
on the lead in HubSpot in `ledgerline_reviewer_agreed`.

**Settings:** `LEDGERLINE_WEEKLY_REVIEW_SIZE` (15), `..._PER_GROUP` (3), `..._DAYS` (7) and `..._LOW_CERTAINTY` (0.8).

The CSV contains names, email addresses and messages. `reports/` and `weekly_review*.csv` are in `.gitignore`.

## HubSpot setup

**Lead properties.** Create these custom properties on the **lead** object. The names are in
`integrations/hubspot_props.py`.

| Property | Type | Written by |
|---|---|---|
| `ledgerline_category`, `ledgerline_category_reasons` | text | pipeline |
| `ledgerline_existing_customer_id` | text | pipeline |
| `ledgerline_stripe_customer_id`, `ledgerline_quickbooks_customer_id` | text | pipeline |
| `ledgerline_icp_match`, `ledgerline_high_priority`, `ledgerline_manual_review`, `ledgerline_disqualified` | bool | pipeline |
| `ledgerline_disqualified_reason`, `ledgerline_message_intent` | text | pipeline |
| `ledgerline_message_certainty`, `ledgerline_previous_leads_count` | number | pipeline |
| `ledgerline_call_invited` | bool | pipeline |
| `ledgerline_invitation_emails_sent` | number | pipeline |
| `ledgerline_last_invitation_email_sent_at` | datetime | pipeline |
| `ledgerline_booking_url` | text | pipeline |
| `ledgerline_zendesk_ticket_id` | text | pipeline |
| `ledgerline_meeting_id` | text | pipeline (lead updates) |
| `ledgerline_followups_sent` | number | follow-ups |
| `ledgerline_last_followup_sent_at`, `ledgerline_followup_stopped_at` | datetime | follow-ups |
| `ledgerline_followup_stopped_reason` | text: replied / booked / support ticket / no response | follow-ups |
| `ledgerline_nurture_reason` | text | follow-ups |
| `ledgerline_weekly_review` | bool, default false | pipeline sets false; `weekly-review` sets true |
| `ledgerline_reviewer_agreed` | bool, default false | pipeline sets false; the reviewer sets it |
| `ledgerline_call_scheduled_at`, `ledgerline_call_happened_at`, `ledgerline_call_successful` | datetime / bool | meetings / call tracking (not this pipeline) |

**Invitation email.** Build a transactional email from "Reply to demo request" in
`source-data/docs/templates/sdr.md`. It uses the custom properties `first_name`, `company`, `sender_name` and
`calendar_link`. Put its ID in `LEDGERLINE_HUBSPOT_INVITE_EMAIL_ID`. Each send has a `sendId` of
`invite-<lead id>`, so HubSpot rejects a repeat send.

**Webhook.** Point the app's webhook at `/webhooks/hubspot` and subscribe it to two events on the lead
object (type `0-136`):
- `object.creation`: loads the lead and its primary contact and runs all three steps in the background.
- `object.propertyChange` for the status property and `hubspot_owner_id`: runs the lead-update rule above.
  Other property changes are ignored.

**Team.** The bundled `src/ledgerline_pipeline/data/team.toml` lists the AEs, AMs, support agents and
competitors. Its owner IDs and booking URLs are placeholders: copy the file, fill in the real values, and set
`LEDGERLINE_TEAM_FILE`.

## LLM

The message check runs through a pluggable backend in `pipeline/llm_backends.py`. Each setting can be given in
the environment or, for one run, as a CLI option. The `classify`, `classify-message` and
`process-hubspot-lead` commands accept all three options.

| Setting | CLI option | Default | Meaning |
|---|---|---|---|
| `LEDGERLINE_LLM_MODE` | `--llm` | `mock` | Backend: `mock` (offline keyword heuristics) or `anthropic` |
| `LEDGERLINE_LLM_MODEL` | `--model` | the backend's own default: `claude-haiku-5-5` for `anthropic` | Model ID |
| `LEDGERLINE_LLM_EFFORT` | `--effort` | `low` | `low`, `medium`, `high`, `xhigh`, `max`, or `default` to send nothing and use the model's own default |
| `LEDGERLINE_LLM_API_KEY` | | unset | Provider API key; if unset, falls back to `ANTHROPIC_API_KEY` or an `ant auth login` profile |
| `LEDGERLINE_LLM_SERVER_FALLBACK` | | `false` | Retry on a fallback model when a safety classifier declines (Opus, Sonnet and Fable models; never sent for Haiku) |
| `LEDGERLINE_LLM_CONCURRENCY` | | `4` | Message checks running at once |
| `LEDGERLINE_LLM_PROMPT_CACHE` | | `5m` | Prompt caching of the classifier's system prompt: `5m`, `1h` or `off`. See below. |

```bash
# Try a bigger model and more reasoning on a sample, without changing .env
uv run ledgerline classify source-data/sales/leads.csv --data-dir source-data --with-message --limit 20 \
    --llm anthropic --model claude-sonnet-5-5 --effort medium -o sample.csv
```

`low` effort is enough for this short classification task. Raise it only if a sample shows the model
getting cases wrong. Invalid values are rejected when the settings load, so a bad CLI option or env var stops
the run before any request is made. `GET /health` reports the backend, model and effort the web service is
using.

Output is native structured outputs into `MessageCheck`. Only leads with a message are sent; junk is filtered
out first. The prompt treats the message as untrusted data, and the sender can't close its `<message>` tag.

**Prompt caching.** Every check sends the same system prompt (the instructions plus worked examples), so it is
cached: after the first request it is read from the cache at about a tenth of the input price, and requests are
a little faster. The lead's own details go in the user message, after the cached part.
- **Minimum length.** Claude Haiku 5.5 caches nothing under 512 tokens, and says nothing about it. The system
  prompt is about 800 tokens, and a test keeps it above that. If you shorten the instructions or switch to a model
  with a higher minimum, check that `cache_read_tokens` still appears in the `llm.classify` log.
- **Keep it static.** Don't put per-lead or per-day values (dates, names) into `INSTRUCTIONS`; that would change
  the cached prefix on every request.
- **Warm-up.** When the cache is cold, one check runs first and the others wait for it, because a cache entry only
  exists once a response has started. Without this, a batch would pay the cache write once per concurrent check.
  It costs one request's latency at the start of a batch.
- **Lifetime.** `5m` (default) suits batches (`classify`, the frontend), where checks follow each other closely;
  each check refreshes it. Webhooks arriving minutes apart mostly miss it, and each miss writes the cache at 1.25×
  the input price for the prompt part, a few hundred tokens. `1h` keeps it across quieter periods at a 2× write
  price. `off` disables it.

**Adding a provider.** Subclass `LLMBackend`, set `default_model`, implement `build_model()`, and decorate it
with `@register_backend("name")`. If the provider has fewer effort levels, narrow `supported_efforts`;
unsupported values are then rejected at start-up.

## Logging

Each step logs one event per lead, keyed by `lead_id` (and `hubspot_lead_id` where there is one):

| Event | Logged by | Key fields |
|---|---|---|
| `describe.source` (DEBUG) | each source in step 1 | `source`, `result`, `duration_ms` |
| `describe.source.failed` (WARNING) | a source that failed | `source`, `error` |
| `llm.classify` | the message check | `model` (the one that answered), `effort`, `intent`, `certainty`, `input_tokens`, `output_tokens`, `cache_read_tokens`, `cache_write_tokens`, `total_tokens`, `requests`, `duration_ms` |
| `llm.classify.failed` (WARNING) | a message check that failed | `model`, `error`, `duration_ms` |
| `describe.done` | step 1 | existing customer, previous leads, flags, message result, ICP tier, `llm_tokens` |
| `categorize.done` | step 2 | `category`, `disqualified_reason`, `reasons` |
| `process.done` | step 3 (WARNING if anything failed) | `actions`, `skipped`, `errors`, `invited_by`, `zendesk_ticket_id` |
| `process.skipped` | step 3, lead not owned by an SDR: nothing done | `category`, `owner`, `hubspot_owner_id` |
| `previous_leads.lookup` / `..._failed` | repeat-submission rule, single HubSpot lead | `found`, `categorized`, `previous` (lead:category) |
| `lead.done` | the whole run of one lead | `category`, `llm_tokens`, `duration_ms` |
| `lead_update.done` | lead update rule | `acted`, `reason`, `invited_by`, `meeting_id` |
| `followup.lead`, `followup.done` | follow-up job | per-lead `action` / `step` / `reason`, then counts |

**Format and level.** Set `LEDGERLINE_LOG_FORMAT=json` for one JSON object per line, with every field as a
top-level key, ready for a log platform. The default `text` format writes `event key=value ...`. Set the level
with `LEDGERLINE_LOG_LEVEL`; `DEBUG` adds one line per source. On the CLI, both are global options:
`ledgerline --log-level DEBUG --log-format json classify ...`.

**What's not logged.** Email addresses and message text stay out of the logs; use the lead ID to look a lead
up in HubSpot.

**Token usage** is also kept per lead (`profile.llm_usage`, and the `llm_model` / `llm_input_tokens` /
`llm_output_tokens` columns of `classify` output). `classify` prints a run total at the end, and `GET /health`
reports `llm_calls` and `llm_tokens` since the web service started.

## Transports

Every client talks to a `Transport` (`async send(TransportRequest) -> TransportResponse`):

- `mock` (default): `FakeBackend` serves HubSpot, Stripe, QuickBooks, Zendesk and Slack from one shared
  state. It records sent emails, tickets, Slack messages and lead property writes.
- `http`: `HttpxTransport` calls the real APIs.

To add another transport, implement the two-method protocol and pass it to `Integrations.build(...)`.

## Docker

```bash
docker compose up --build                             # web service on http://localhost:8000
LEDGERLINE_WEB_PORT=18000 docker compose up --build   # if 8000 is taken on the host
```

**Weekly review job.** `weekly_disqualified` runs `ledgerline weekly-review --execute --yes` once and writes
`reports/weekly_review.csv`. It runs as your host user, so the file is yours; pass your IDs:

```bash
mkdir -p reports
LEDGERLINE_UID=$(id -u) LEDGERLINE_GID=$(id -g) docker compose --profile jobs run --rm weekly_disqualified
```

`docker/crontab` runs it every Monday at 07:00, appending to `weekly_review.log`.

**Follow-up job.** The `followups` service runs `ledgerline follow-ups --execute --yes` once and exits. It is
in the `jobs` profile, so `docker compose up` doesn't start it. `docker/crontab` runs it every 4 hours:

```bash
docker compose --profile jobs run --rm followups              # run it by hand
(crontab -l 2>/dev/null; cat docker/crontab) | crontab -      # install the schedule (edit LEDGERLINE_DIR first)
```

Output is appended to `followups.log`, and `flock` stops overlapping runs.

The image is a multi-stage uv build on `python:3.13-slim`. It runs as a non-root user and has a `/health`
healthcheck. Compose mounts the data room (`source-data/`) read-only at `/data` and reads `.env` if present; otherwise
it runs on mocks.

## Layout

```
src/ledgerline_pipeline/
  config.py, models.py, team.py, data/team.toml
  transport/           Transport protocol, HttpxTransport, MockTransport
  integrations/        HubSpot, Stripe, QuickBooks, Zendesk, Slack clients; hubspot_props; FakeBackend
  pipeline/
    sources/           customer matchers, lead/ticket history, company lookup
    steps/             describe.py, categorize.py, process.py
    pipeline.py        LeadPipeline: describe -> categorize -> process
    hubspot_intake.py  HubSpot lead + contact -> Lead
    llm.py, llm_backends.py, heuristics.py, rules.py, ingest.py
  web/                 /webhooks/hubspot, /webhooks/leads, /webhooks/stripe, /classify, /health
frontend/              Vue app (upload/paste leads.csv -> outcomes table), nginx image, /api -> backend
  cli.py               `ledgerline` command
```

## Webhook security

- `/webhooks/hubspot` checks `X-HubSpot-Signature-v3` when `LEDGERLINE_HUBSPOT_CLIENT_SECRET` is set. Behind a
  proxy, make sure the request URL the app sees is the public URL HubSpot called.
- `/webhooks/stripe` checks `Stripe-Signature` when `LEDGERLINE_STRIPE_WEBHOOK_SECRET` is set.
- `/webhooks/leads` checks `X-Ledgerline-Token` when `LEDGERLINE_FORM_WEBHOOK_TOKEN` is set.

With a secret unset, that check is skipped. That's fine locally, but set all three in production.
