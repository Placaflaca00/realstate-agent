# Connecting a CRM later (GoHighLevel or another)

Decided 28/10/2026: no CRM yet. The system is ready for one, so connecting it later is a connector, not a rewrite.
The bot, the taste profiles, the matches and the messages stay here as the brain. A CRM gets the clients, their
stage, what we learned about them and the messages, and can show our panel views inside it.

## What is already in place

1. **Events.** Every important change writes an event to `outbox_events`, in the same transaction as the change
   (`services/events.py`). A connector reads the pending events in order, pushes them to the CRM and marks them done.
   Events are kept 90 days.

   | event | when | payload (besides `tenant_id`) |
   |---|---|---|
   | `lead.created` | a new client writes for the first time | channel, name, language |
   | `lead.consent` | they accept or refuse being written to, or say "no me escriban más" | consent, at, words |
   | `profile.updated` | their taste notes changed (note taker or an agent) | version, summary |
   | `match.suggested` | the AI judge rated a listing ≥ `JUDGE_MIN_SCORE` for them | lead_id, property_id, judge_score, for_agent |
   | `opportunity.created` | a message for a quiet client was prepared | lead_id, kind, property_id, created_by, text |
   | `opportunity.sent` | it was sent | lead_id, kind, property_id, sent_by, text |
   | `opportunity.outcome` | what happened: answered, asked photos or a visit, opted out, no answer, blocked | lead_id, outcome |

   Adding an event is one `emit(...)` call plus a line in `events.CATALOG`.
2. **Channels behind an interface.**
   - The messages to quiet clients go through `outreach.Sender` (`channel`, `send(lead, text)`); today it is
     `TelegramSender` in `workers/recommender.py`.
   - A WhatsApp sender, or one that sends through the CRM's own inbox, is another class with the same two members.
3. **An API for everything the panel does.** `/api/v1/admin/*` (key in `X-API-Key`) covers clients, profiles, notes,
   matches, opportunities and rules. A CRM can call it, or show the panel pages inside it.

## How it would connect to GoHighLevel

Checked 28/10/2026; verify against their developer docs (marketplace.gohighlevel.com/docs) when building it.

| Ours | GoHighLevel | How |
|---|---|---|
| client (`leads`) | Contact | API v2: upsert the contact on `lead.created`; set a tag or custom field on `lead.consent` |
| stage (`leads.stage`) | Opportunity in a pipeline | move the opportunity's stage |
| taste summary + notes | Contact note / custom fields | on `profile.updated`, write the summary as a note (or one field per category) |
| matches | Opportunity notes or a custom object | on `match.suggested`, add "PROP-012 92/100: why" |
| listings | Custom object "Property" (they have a real estate case study) | copy once, then on listing changes |
| messages to quiet clients | Conversations | log what we sent; or send through their WhatsApp with a `Sender` for their API |
| our panel views | Custom menu link, opened in an iframe | "Clientes" and "Oportunidades" inside GoHighLevel |

**What stays here, and why:**
- the conversation logic: our facts come from SQL, the AI only understands;
- the search, with PostGIS and pgvector;
- the note taker with verified quotes;
- the judge;
- the sending rules.

GoHighLevel's own AI bot cannot do these, so it should not answer clients for us.

**Cost and limits to plan for:**
- plans cost USD 97–497 a month, with messaging billed by use (WhatsApp is an add-on plus Meta's fees);
- the API allows about 100 requests every 10 s per sub-account;
- Telegram is not a native channel there.

## Building the connector (when the time comes)

1. A private app or a Private Integration Token for the agency's sub-account; secrets in `.env`, never in the repo.
2. **Initial copy:** existing clients, notes and listings.
3. **A worker** that reads `outbox_events` with status `pending` (oldest first, `FOR UPDATE SKIP LOCKED`), maps each
   one as in the table, calls their API with retries, and marks it `published`. After 5 failures it marks it
   `failed` and the panel shows it.
4. **Inbound** (optional): their webhooks (an agent changed a stage, wrote a note) call a new endpoint here that
   updates our side.
