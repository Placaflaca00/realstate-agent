# Recommender: client taste profiles, matches in the panel, messages to quiet clients

Plan written 28/10/2026, not built yet. This file describes the whole system and how it grows. Build it in the phases
at the end.

## What it does

1. **Learns each client's taste.** While and after each chat, an AI takes notes: what they said ("quiero sacada con
   vista"), what they did (asked for photos, booked a visit, discarded one because it was far), and what that reveals
   ("says up to USD 100.000 but looked twice at one of 115.000"). The notes make up the client's profile, which agents
   can read and correct in the panel.
2. **Matches clients and listings.** Whenever a listing comes in or changes, or a profile changes, the system computes
   who might like what, using embeddings and SQL and then an AI judge. It leaves the options in the panel:
   - **"For this client":** the listings to offer them, with the reasons.
   - **"For this listing":** the clients it may suit.
3. **Writes to clients who went quiet**, with one useful message:
   - a listing they liked got cheaper;
   - or a new listing has what they liked, at a better price than the one they saw;
   - or, if nothing new fits, a reminder of what they saw or asked for.
4. **Agent in control.** The panel shows the messages ready to send, each with **Send / Edit / Dismiss** buttons, and
   an **Automatic** switch. With the switch on, the system sends by itself within the rules below.

Rule kept from the rest of the bot: the AI understands the client and judges taste. Code owns the facts (prices,
availability, stage), decides when a message may go out, and writes the numbers in it. The AI never invents a listing,
a price or a client's taste: every note quotes the client, and code checks the quote is really in the chat.

## Why this design

- Instagram finds about 1,500 candidates, ranks them twice (top 100, then the final order), then applies variety and
  fatigue rules. It learns from billions of interactions ([Meta: Explore](https://transparency.meta.com/features/explaining-ranking/ig-explore/),
  [Instagram ranking explained](https://about.instagram.com/blog/announcements/instagram-ranking-explained)). We copy
  the structure: signals, candidates, ranking stages, rules and learning from reactions. Until we have that much data,
  the "brain" is an LLM reading a written profile instead of a trained model.
- Profiles written in plain language that people can read and edit work as well as classic recommenders and are
  editable ([Radlinski 2022](https://liner.com/review/on-natural-language-user-profiles-for-transparent-and-scrutable-recommendation),
  [Ramos, ACL 2024](https://aclanthology.org/2024.acl-long.753.pdf)).
- LLMs rank well with no training, but they are swayed by the position of items in a list
  ([Hou 2023](https://arxiv.org/abs/2305.08845v2)). So the judge sees **one listing at a time**.
- One vector per user blurs different tastes together. Pinterest keeps several vectors per user
  ([PinnerSage](https://arxiv.org/abs/2007.03634)). We keep **one vector per taste note**, and a listing gets several
  vectors (description, amenities, each photo's description).
- Memory: new facts are added, merged, replaced or deleted against the existing ones
  ([Mem0](https://www.emergentmind.com/papers/2504.19413)). Periodic "reflections" turn many notes into higher-level
  conclusions ([Generative Agents](https://www.emergentmind.com/papers/2304.03442)).
- Embeddings from day one, so the system holds up with thousands of listings and clients: the LLM only judges the few
  best candidates, which keeps cost flat as the catalog grows.

## How it works

```
 chat ends ─► [1 Note taker, AI] ─► notes + profile ─► embed notes ─┐
                                                                    ├─► [3 Candidates: SQL + pgvector]
 listing in/changed ─► listing text + photo descriptions ─► embed ──┘         │
                                                                   [4 Score, code: similarity, behaviour, price, place]
                                                                              │ top N only
                                                                   [5 Judge, AI: one listing vs every note]
                                                                              │
                                                                   [6 Verify, code] ─► matches table
                                                                              │
 client quiet N days ─► [7 Opportunity builder] ─► panel (Send/Edit/Dismiss) or automatic send (rules)
                                                                              │
                                                     reply / photos / visit / "no" / silence ─► back into the profile
```

Everything runs in a **separate recommender worker**, never inside the chat turn, so the bot never gets slower.

### 1. Note taker (profile builder)

- **When:** a conversation is considered over after 45 minutes with no client message (configurable). Long
  conversations are also processed every 40 client messages. Each run reads only the messages since the last one it
  processed, plus the current profile.
- **Model:** the most detailed one available, Claude Opus 5.5 at high effort (configurable). It runs after the chat, so
  speed does not matter.
- **Output:** a structured list of changes to the notes. It is never free text sent to the client. Each change is one
  of: add, reinforce, replace, remove. Each note has:

  | field | example |
  |---|---|
  | category | must / strong / like / dislike / dealbreaker / context / behaviour |
  | topic | outdoor space, view, location, building amenities, style, layout, budget, timing, financing, purpose… |
  | text | "sacada con vista al río" |
  | evidence | the client's own words + message id + date ("quiero ver el río desde la sacada", 03/11) |
  | origin | said / did / inferred / agent |
  | confidence | 0–1 (inferred < said; agent-written = 1) |
  | status | active / replaced (with a link to the new note) / removed |

- **Code checks before saving:**
  - the evidence quote must appear in that message;
  - ids must exist;
  - a "replace" must point to an active note.

  Anything that fails is dropped and logged.
- **Behaviour signals** need no AI; code reads them from existing tables. Weights:

  | signal | weight |
  |---|---|
  | visit | 3 |
  | asked again about the same listing | 2 |
  | photos | 2 |
  | details | 1 |
  | shown, no reaction | 0 |
  | discarded | −2 (with its reason when the client gave one) |

  Recent signals count more (half-life 60 days).
- **Reflection:** after every 10 new notes, the AI writes conclusions marked as inferred, with their evidence. Example:
  "values outdoor space more than location: discarded two central flats without a balcony and asked about a patio three
  times".
- **Sensitive data:** the note records the housing need ("necesita planta baja sin escaleras"), never the health,
  religion or similar reason behind it.
- **Profile summary:** a short readable paragraph regenerated from the active notes. It is shown at the top of the
  client's page in the panel.

Tables (built in phase 1, migration 013):
- **`lead_notes`** replaces the unused `lead_preferences`. Columns: category, topic, text, quote, message_id, origin,
  confidence, status, replaced_by_id, times_confirmed, created_at, last_confirmed_at.
- **`lead_signals`:** one row each time a client does something with a listing. Recorded by the chat code for these
  kinds: shown, details, photos, question (with the question), similar, visit, discarded (with their words), web,
  client photo.
- **`lead_profiles`:** summary (written by code), processed_until (the time of the last client message read),
  notes_since_reflection, version, model.
- The note taker reads client messages (`inbound_messages`) and the bot's replies (`outbound_messages`), in time order.

### 2. Listing text for matching

For each listing, code builds one canonical text in Spanish and splits it into **chunks**:
- the facts sentence (type, stage, zone, rooms, m², price band);
- the description;
- amenities;
- one chunk per photo description.

The photo descriptions are produced once per photo by the vision model (`ai/vision.py` already describes photos). They
add words like "cocina moderna", "mucha luz" and "vista al río". A hash of each chunk tells us when something changed
and must be embedded again.

### 3. Embeddings and candidates (pgvector)

- **Extension:** pgvector in the same Postgres.
  - Homebrew: `brew install pgvector`.
  - Docker: a Postgres + PostGIS + pgvector image. Align it to Postgres 17, the version used locally.
  - Use pgvector ≥ 0.8 for iterative index scans, so filtered searches (tenant, available, operation) still return
    enough rows ([pgvector 0.8.0](https://www.postgresql.org/about/news/pgvector-0.8.0-released-2952/)).
- **One table per owner:** `listing_embeddings` (built in phase 0: property_id, chunk, content, content_hash, model,
  vector) and later `lead_note_embeddings`.
  - Each table has a foreign key with ON DELETE CASCADE, so deleting a listing or a client deletes its vectors.
  - Every row says which model made it ("voyage-4:1024"). Each model gets its own HNSW index: a partial index on
    `vector::vector(N)` for that model's rows (`services/listing_vectors.ensure_index`).
  - Changing model is therefore a background re-embed followed by switching `EMBEDDING_MODEL`, with no schema change
    and no downtime.
- **Model:** behind an `Embedder` interface, so changing provider is configuration.
  - Candidates: voyage-4 (hosted, about USD 0.06 per million tokens, 200M free tokens), and local models
    (Qwen3-Embedding-0.6B, BGE-M3) on our own server.
  - No public benchmark gives Spanish or Portuguese real-estate numbers, so **phase 0 picks the model by measuring on
    our own data**: about 60 Spanish and Portuguese taste phrases against the listings, judged by us.
  - **Chosen (measured 28/10/2026, see "Phase 0 result"): Qwen3-Embedding-0.6B on our own server.** It is free, no
    data leaves the machine, and no new account is needed. voyage-4 was not measured (no key); the script can measure
    it with one command if a key is added.
- **Both directions:**
  - **Listing → clients** (a new listing, or a price or photo change): each listing chunk searches the positive notes of
    active clients that gave permission, and SQL removes clients whose must-haves clash (operation, stage rule,
    budget + 15%, excluded zones). Result: candidate clients.
  - **Client → listings** (profile changed, or the silence scan): each positive note searches the chunks of available
    listings. Same SQL rules. Result: candidate listings.

### 4. Score in code (cheap, explainable, for every candidate)

```
score = 0.40·taste       best similarity of each positive note against the listing's chunks, averaged over notes
                         by importance (must 3, strong 2, like 1)
      − 0.25·dislike     best similarity to dislike/dealbreaker notes
      + 0.15·behaviour   similarity to listings the client engaged with, weighted by signal and recency
      + 0.10·price_fit   1 inside budget, falling to 0 at +20%
      + 0.10·place_fit   distance to their zones / named places (PostGIS)
      + 0.10·crowd       what clients with a similar taste did with it (phase 5)
      + 0.10·style       how much its photos look like those of the listings they engaged with (phase 5)
```

- Starting weights are hand-set and stored in configuration.
- Phase 5 adds a model trained on real outcomes that replaces them once it proves better (see the phase 5 result).
- The per-note similarities already give a first "why" before any AI runs.

### 5. AI judge (only the top N)

- **Scope:** only the best 5 listings per client, or the best 20 clients per listing, go to the judge, one listing per
  call.
- **Input:** the profile summary, every active note with its id, the listing's facts and chunks, and the photo
  descriptions.
- **Output:**
  - a verdict per note: meets / does not meet / unknown, plus the field or photo that proves it;
  - any dealbreaker hit;
  - a score from 0 to 100;
  - one line for the client and a short paragraph for the agent.
- **Code verification:**
  - note ids must exist;
  - the cited fields must exist, with values from the database;
  - any dealbreaker hit removes the match;
  - prices and distances are never taken from the AI.
- **Caching:** results are keyed by (profile version, listing version, judge prompt version) and only recomputed when
  one of them changes. Nightly re-judging goes through the Batch API at half price.

New table `matches`: lead_id, listing_id, similarity, code_score, judge_score, per-note verdicts (JSON), the three
versions, status (candidate / suggested / sent / dismissed / expired), computed_at.

### 6. Opportunities: what to say to a quiet client

**When the scan runs:** an hourly scan looks for clients who meet all of these:
- gave permission;
- last client message (`leads.last_contact_at`) ≥ **N days ago** (panel setting, default 30). Our own messages do
  not reset the clock; only the client writing does.
- no visit pending, no open conversation with an agent, not bought/rented, not paused.

**What it builds:** at most **one** opportunity per client, by priority:
1. **Price drop on a listing they engaged with** (`property_price_history`): "La PROP-004 que viste el 03/10 bajó a
   USD 89.000 (antes 95.000)."
2. **A new listing like what they liked, at a better price.**
   - Code picks the reference: the listing they engaged with most that is most similar to the new one.
   - Code computes what the two share: same rooms and stage, common amenities, notes both meet.
   - Code computes the price difference. The message mentions price only when the new listing is cheaper; otherwise it
     says what is better ("tiene cochera, que preguntaste").
   - The message reads: "Entró una con lo que te gustó de la PROP-004 (sacada con vista, piscina, 2 dormitorios en
     CDE) y cuesta USD 13.000 menos." This needs a judge score ≥ 85.
3. **Reminder** when nothing new fits:
   - if something they liked is still available: "¿Seguís buscando depto para invertir en CDE? La PROP-004 que te
     gustó sigue disponible, ¿querés coordinar una visita?";
   - if not: "¿Seguís buscando…? Si cambió algo (zona, presupuesto), decime y te busco."

**How the message is written:**
- Messages are templates (Spanish and Portuguese) whose blanks are filled by code with verified facts.
- The "por qué" phrase comes from the verified note verdicts.
- The agent can edit the text before sending.
- Every message ends with how to stop: "si preferís que no te escriba más, decime «no más mensajes»".

New table `opportunities`: lead_id, kind, listing_id, reference_listing_id, text, facts (JSON), status (pending /
sent / dismissed / expired), created_by (system/agent), sent_at, sent_by, outcome, expires_at.

### 7. Panel and sending rules

**"Oportunidades" tab:**
- one row per client: kind, listing, reason, message preview, **Send / Edit / Dismiss**;
- filters by agent and kind;
- the **Automático** switch for the agency;
- each client's page has its own switch: default / always automatic / never automatic.

**Client page:**
- profile summary;
- notes, with evidence and edit/delete. Notes written by an agent count most.
- the "Para este cliente" list;
- the history of messages sent and how the client reacted.

**Listing page:** "Le puede gustar a…" with the score, the reasons and a button to create an opportunity for that
client.

**Rules (automatic sends; manual sends follow the first and last items too):**
- Permission given; stop immediately on "no más mensajes", and the client is marked opted out.
- Silence ≥ N days. At most one message per 30 days (configurable). One listing per message.
- If unanswered, the next message waits at least 60 days. **After 2 unanswered in a row, stop** and mark the client
  "frío" for the agent.
- Only 9:00–20:00 in the agency's time zone.
- Nothing while a visit is pending, an agent is handling them, or they bought or rented.
- A daily cap per agency, so a big catalog import never sends a burst.

**Reply handling:** a reply to our message continues as a normal chat, with that listing as the current one, so "sí,
mandame fotos" works. The reaction goes back into the notes ("no le interesó PROP-012: muy lejos").

### Permission (first conversation)

- **When (built):** asked once per client, at a natural pause after they looked for something: a goodbye ("gracias",
  "lo voy a pensar") or a booked visit. Never in the greeting, and never next to another question in the same
  message, because then "sí" would be ambiguous. It is added as a note, so the AI never rewords it. Clients who leave
  without a goodbye are not asked, and nothing is ever sent to them on our own.
- **What it says:** "¿Te gustaría que, si más adelante entra una propiedad que vaya con lo que buscás, te la mande?
  Sería una sola, de vez en cuando, y me podés pedir que pare cuando quieras." The Portuguese version mirrors it.
- **What is stored (built):** the answer, the date and the exact words: `leads.marketing_consent`,
  `consent_asked_at`, `consent_at` and `consent_evidence`. This is evidence for Paraguay's Ley 7593/2025, Brazil's LGPD and Meta's opt-in rule if WhatsApp
  comes later.
- **If they say no:** never asked again, unless they later say "avisame si entra algo" (phase 3: today that request
  goes to an agent).
- **"No me escriban más"** (intent `no_escribir_mas`, built) opts out at any time, even after a yes. "No me mandes más
  fotos" is not an opt-out.

## Growth: what keeps working when it gets big

- **Volume:** pgvector with HNSW handles millions of vectors in one Postgres. Partition the embeddings by tenant when
  several agencies share the database. Every table is keyed by tenant already.
- **AI cost stays flat.** Embeddings are cheap. The judge only sees the top N, results are cached by version, and
  nightly work goes through the Batch API. There is a daily budget per agency with an alert.
  - Estimate with Opus 5.5 (USD 4 / 20 per million input/output tokens): about USD 0.05–0.10 per finished
    conversation for notes and about USD 0.03 per judged pair. That is roughly USD 20–60 a month for a few hundred
    clients and about 50 new listings a month. Measure it in phase 4.
- **Processes:**
  - **Events:** the panel and the bot write durable events to the existing `outbox_events` table (listing created,
    price changed, status changed, conversation ended).
  - **Workers:** a recommender worker consumes them. Its jobs are idempotent and keyed by (type, id, version), and it
    takes work with `FOR UPDATE SKIP LOCKED`, so more workers can run in parallel. Retries go to a dead-letter queue.
- **Model and prompt changes:** every embedding stores its model, and every judgment its prompt version. Changing either
  re-processes in the background.
- **Learning path:**
  - **Phase 4:** log every suggestion and its outcome (sent, replied, photos, visit, "no", opt-out, silence), plus
    agent 👍/👎 on suggestions.
  - **Phase 5:** a ranker trained on the decision log replaces the hand weights once it proves better, with
    collaborative signals ("clients like you") and photo vectors for style. Built 28/10/2026, in the shadow until
    there are enough real labels. This is the path toward an Instagram-like system.
- **Evaluation:**
  - a golden set from agent 👍/👎 and from scenario chats;
  - metrics: suggestions accepted by agents, reply rate, visit rate, opt-out rate, cost per visit;
  - every prompt or model change is checked against the golden set before release.
- **Channels:** Telegram can message clients who already started the bot, for free. On WhatsApp, anything 24 h after the
  client's last message needs a pre-approved, paid template (marketing category), and Meta caps marketing messages per
  person. Messages are templates with blanks from day one, so moving to WhatsApp is registering them.
- **Privacy:**
  - Deleting a client deletes their notes, embeddings, matches and opportunities.
  - Notes of clients inactive for 24 months are deleted.
  - Only agents see profiles.
  - Clients can ask what we keep about them (Ley 7593 / LGPD).

## Phases

| Phase | Builds | Done when |
|---|---|---|
| 0. Base ✅ 28/10 | pgvector (local + Docker), `listing_embeddings` + `Embedder`, listing pieces + photo descriptions, recommender worker, model chosen by measurement, permission question in the bot, consent fields (silence uses the existing `last_contact_at`) | 227 tests; 57/57 scenarios with the real AI; measurement below |
| 1. Profile ✅ 28/10 | note taker + code checks + consolidation + behaviour signals + reflections; profile and notes in the client page (edit/delete) | 243 tests; `scripts/profile_scenarios.py` 7/7 with Opus 5.5; chat scenarios 57/57; on the 4 real test chats: 33 notes, all proven |
| 2. Matches ✅ 28/10 | embeddings of notes, candidates in both directions, code score, AI judge + verification, `matches`; "Para este cliente" and "Le puede gustar a…" in the panel; triggers on listing created/price/status/profile | 258 tests; real run on the test data: 34 pairs, 19 judged by Opus; panel checked in Chrome |
| 3. Messages ✅ 28/10 | opportunity builder (price drop / similar and better / reminder), templates ES/PT, Oportunidades tab with Send/Edit/Dismiss, Automático switches, sending rules, silence scan, "no más mensajes", replies continue the chat | 270 tests; chat scenarios 57/57; real run on the test data with a fake channel; panel checked in Chrome |
| 4. Measure ✅ 28/10 | decision log with snapshots and labels, agents' 👍/👎 with reasons, metrics in the panel (Resultados), AI cost per call with a daily budget and alert, the judge at night through the Batch API, the agents' cases as the judge's examples, exploration, the judge's exam and the calibration scripts | 284 tests; a real batch through the API; panel checked in Chrome; the pilot week comes with real clients |
| 5. Learn ✅ 28/10 | photos as vectors (SigLIP 2, chosen by measurement), "clients like you", the trained ranker (shadow until it proves better, then it orders; retired if it stops being better), daily rescoring, "Lo que aprendió el sistema" in Resultados | 303 tests; photo models measured on our photos; real run on the test data; panel checked in Chrome. Left for later on purpose: WhatsApp and partitioning (steps below) |

Each phase ships with tests (pytest) and scenario chats (`scripts/scenarios.py`), restoring the test backup first.

## Phase 5 result: learn

- **Photos as vectors** (`ai/image_embeddings.py`, `services/listing_images.py`):
  - Chosen by measurement on our own photos (`scripts/measure_photo_embeddings.py`, 84 photos, 65 of them real from
    6 listings), against today's way of comparing photos (the vision model's description, embedded as text):

    | | descriptions (Qwen3-Embedding) | Qwen3-VL-Embedding-2B | **SigLIP 2 base** |
    |---|---|---|---|
    | same house, other room (style; chance 17%) | 34/64 | 41/64 | **55/64** |
    | same room, other house | **59/62** | 48/62 | 48/62 |
    | Spanish words → photos (top 5) | 0.87 | 0.88 | **0.94** |
    | Portuguese words → photos (top 5) | 0.73 | 0.88 | **0.92** |
    | time per photo (laptop) | — | 0.96 s | **0.05 s** |

  - SigLIP 2 base (`google/siglip2-base-patch16-256`, 768 numbers, Apache 2.0) won on style and on words, at a fifth
    of the size. Its words must be lowercase and padded to 64 tokens, as it was trained: sentence-transformers pads
    them otherwise and gets different vectors (0.63 similar to the right ones), so it is run through transformers.
  - The descriptions are still better at telling which room a photo shows (they name it), so photo vectors are added
    to them, not instead of them.
  - Each photo is embedded once (piece `imagen:<id>` of `listing_embeddings`, under the image model's name), and
    again only if the file changes.
  - **Style** (in the score): each photo of the listing against the closest photo of a listing the client engaged
    with, averaged; weighted like behaviour (a discarded listing counts against). Scale measured on the real photos:
    two different houses resemble each other 0.75 (median; p90 0.81), two halves of the same house's photos 0.88. So
    0.75 counts 0 and 0.88 counts 1 (`STYLE_SIM_FLOOR`, `STYLE_SIM_CEILING`). The panel says "por las fotos se
    parece a PROP-003, que le gustó" only from halfway up that scale. The demo illustrations all resemble each other
    (0.95): re-measure with the official photos.
  - **Look** (only for the ranker): the client's notes against the photos themselves. Many notes are not about looks,
    so it needs learning when it counts.
- **Clients like you** (`services/crowd.py`):
  - Each client's taste is the average vector of their positive notes, minus the agency's average taste. Without
    that, every client looks like every other one: four very different test clients scored 0.76–0.88; without the
    common part, −0.60 … 0.05.
  - Neighbours: the 20 most similar clients, from 0.30 (provisional: re-measure with the pilot's clients). Only from
    10 clients with notes.
  - What the neighbours did with a listing (a visit +1 … a discard −1, fading like the signals) counts when at least 2
    of them reacted to it. Also "who liked what you liked also liked this", from shared history.
  - Agents see only counts ("3 clientes con gustos parecidos se interesaron"), never another client's name or chat.
    The judge does not see it: it judges the listing against this client's notes.
- **The trained ranker** (`services/ranker.py`):
  - **Learns from** the decision log: agents' 👍/👎 and clients' answers as real labels, and the judge's verdicts at
    0.3 of a real label (many more of them; they teach it what the judge would say before paying for it).
  - **Reads** the hand-set score's parts, crowd, style, look, and what is known of the client and the listing (notes,
    musts, how far over the budget, photos, days listed…). Never the judge's score: it orders pairs before the judge.
    Inputs that never vary yet (no similar clients, no photo model) are left out until they do.
  - **Two kinds are tried**: a linear one and small boosted trees whose taste, dislike, price… can only push in the
    sensible direction (with few labels a model must not learn that a worse price is better). Cross-validation keeps
    each client's cases together, so it must work for clients it has not seen.
  - **Trust**: tested on the newest quarter of the cases, which it did not learn from. It replaces the hand weights
    only when it orders the real labels clearly better there (`RANKER_MIN_GAIN`=0.03 in AUC, with at least
    `RANKER_MIN_TEST`=30 cases and 8 of each kind). Otherwise it stays in the shadow: it scores every pair and is
    measured, but nothing uses its order. An active ranker that stops being better on newer cases is retired and the
    hand weights come back.
  - **Uses**: which pairs go to the judge, and the order of equal judge scores in messages.
  - **Retrained** daily when there are 10 or more new labels; every client is then scored again. Every client is also
    scored again once a day anyway: what similar clients did changes without their own notes changing (judgments are
    kept while the client's profile and the listing stay the same).
  - Stored in `ranker_models` with its metrics and the reason for its status; loaded only with the same scikit-learn
    version (otherwise retrained).
- **Panel → Resultados → "Lo que aprendió el sistema"**: what orders the suggestions, why, what weighs most in the
  trained ranker, how many labels it has, and "Entrenar ahora". `scripts/train_ranker.py [--dry-run]` shows the same
  with the numbers.
- **Real run on the test data** (28/10/2026): 84 photos embedded; 34 pairs rescored. The illustrations scored 0 style
  against the real houses a client liked, and no false "se parece a" was shown. Crowd: 4 clients (fewer than 10), so
  none yet. The ranker: 3 decisions with a result, so nothing to train yet: it starts learning with the pilot.

### Left for later on purpose

- **WhatsApp** (decided 28/10/2026: when the agency has its WhatsApp Business number). Sending recommendations there
  without the bot also receiving the replies there would break the "the reply continues the chat" rule. Steps:
  1. Meta Business verification and a number for the Cloud API (the agency does this).
  2. An inbound webhook (`api/webhooks/whatsapp.py`): verify the signature, dedupe, buffer and queue like Telegram;
     text, audio and photos into the same conversation code.
  3. A `WhatsAppSender` with the two members of `outreach.Sender`.
  4. Register the message kinds as marketing templates (they are already templates with blanks, in Spanish and
     Portuguese), and send outside the 24-hour window only with them. Respect Meta's per-person marketing limits:
     the daily cap and the gap between messages already do.
- **Partitioning** (decided 28/10/2026: when a second agency shares the database). With one agency it only adds work;
  pgvector's filtered index search (`hnsw.iterative_scan`) already keeps the agency filter fast. Steps that day:
  1. In a migration, create `listing_embeddings_new` and `lead_note_embeddings_new` `PARTITION BY LIST (tenant_id)`,
     with the primary key `(tenant_id, id)` and the same unique keys plus `tenant_id`.
  2. One partition per agency (`CREATE TABLE … PARTITION OF … FOR VALUES IN ('<tenant id>')`), created with the agency
     from then on, and a default partition.
  3. Copy the rows, swap the names, drop the old tables; `ensure_index` then creates the per-model HNSW index on each
     partition.
  4. The recommender worker can then run one agency per process.

## Phase 4 result: measure and learn

- **The decision log** (`recommendation_log`, `services/learning.py`):
  - one row per decision: each pair the judge rates, and each message sent;
  - each row has a snapshot of everything the decision used at that moment (the score's parts, the judge's score, the
    verdicts counted by kind of note, the listing, the client) and exactly what the judge saw;
  - the labels arrive later: an agent's 👍/👎 with their reason, and what the client did with the message.
- **The agents' 👍/👎** (on "Para este cliente" and "Le puede gustar a…"; a dismissed message about a suggested
  listing counts as 👎):
  - a 👎 never offers that listing to that client again, and its reason becomes an agent's note in their profile
    ("le queda lejos del trabajo (sobre PROP-012)"), so the next judgments already know it;
  - a 👍 lets the listing be offered even below the judge's bar, and it goes first.
- **What the system learns from the labels today (level 2 of the plan):**
  - **The judge's examples:** it is shown the agents' latest decisions on other clients, the same kind of listing first
    (`JUDGE_EXAMPLES`=4), as the agency's own criteria. `JUDGE_VERSION`=2.
  - **The exam** (`scripts/judge_exam.py`): replays the judge on every labeled pair with exactly what it saw then, and
    says how often it agrees with the agents now versus at the time. Run it before changing the prompt or the model.
  - **Calibration** (`scripts/calibrate_matching.py`): with 20 or more labels, measures how well the code score and the
    judge separate liked from disliked cases. It searches the 5 weights that separate them best and shows the answer
    rate by judge score, then prints the settings to put in `.env`. It changes nothing on its own.
- **Exploration:** 10% of the messages (`OUTREACH_EXPLORE`) offer the second best listing, marked as such. Without
  trying it, we would never know whether the ranking is right.
- **Cost** (`ai_usage`, `services/usage.py`):
  - every AI call is recorded with its purpose (chat, client photos, listing photos, notes, judge), model and tokens,
    priced at list prices, half for batches;
  - the background work has a daily budget (`RECOMMENDER_DAILY_BUDGET_USD`=10). Over it, photos, notes and the judge
    pause until the next day and the agent is told once by Telegram;
  - the chat never pauses.
- **The judge at night** (`services/judge_batch.py`): between `JUDGE_BATCH_START_HOUR` and `JUDGE_BATCH_END_HOUR`
  (0–6), pending judgments go in one batch through the Message Batches API, at half price. A pair that changed while
  it waited is judged again instead of getting the old verdict.
- **Resultados in the panel:**
  - messages sent and what clients did, by kind of message;
  - the agents' 👍/👎, and whether they agree with the judge (share of 👍 above and below its bar);
  - the work done;
  - the AI cost by purpose and today's background spend against the budget.
- **Still needs real clients:** the plan's "a week of pilot data". All of this was checked with tests and the test
  data; the numbers mean something once real clients answer.

## Phase 3 result: messages to quiet clients

- **Built:**
  - `opportunities` and `outreach_settings`, plus each client's `outreach_mode` and `outreach_cold_at` (migration 015);
  - `services/outreach.py`: who may be written to, the message, the hourly run, sending, outcomes;
  - the templates in `replies.py` / `replies_pt.py`;
  - the worker step (hourly scan, approved messages sent within a minute) with `TelegramSender`;
  - the reply handling in `conversation.py`;
  - the panel tab Oportunidades (rules, Automático, Send / Save text / Dismiss, sent ones with what happened);
  - the client's mode and message history in their page;
  - "Crear mensaje" in "Le puede gustar a…".
- **How it decides:**
  - who may be written to, and the order of the messages, are as in "6. Opportunities" above;
  - why a client is skipped is spelled out by `outreach.why_not` ("habló hace poco", "lo está atendiendo un asesor"…);
  - a message nobody sent in 7 days expires;
  - "frío" after `max_unanswered` unanswered messages in a row (or if they blocked the bot); an agent can undo it.
- **Wording:**
  - every message ends with how to stop («no me escriban más» / «não quero mais mensagens»), added back if an agent
    edits it out;
  - the client's line from the judge is used only when it has no numbers.
- **Replies:**
  - a reply within `answer_days` continues the chat about that listing, even after a long pause: the bot does not
    start a fresh chat;
  - "sí" means what was offered: the photos (`ofrecer_fotos`) or a visit (`ofrecer_visita`);
  - the outcome is recorded: answered, asked for photos, asked for a visit, opted out, no answer, blocked.
- **For a CRM later:** every step writes an event to `outbox_events` (INTEGRATIONS.md).
- **Real run on the test data** (no message reached Telegram: a fake channel):
  - Joaquín got a "parecida" for PROP-002 with the judge's reason;
  - Mohammed got a reminder of PROP-002, which he asked photos of three times;
  - the other two were skipped with their reason ("lo está atendiendo un asesor", "habló hace poco").
- **Not tested yet:** a real send to a phone. Before turning Automático on, an agent should send one from the panel to
  a test client who said yes.

## Phase 2 result: matches

- **Built:**
  - `lead_note_embeddings`, `matches` and `listing_match_state` (migration 014);
  - `services/matching.py`: the hard rules from the saved search, the code score, both directions, and versions by
    fingerprint;
  - `services/judge.py` with `ai/prompts/judge.md`;
  - the worker steps: note vectors, then matching, then judging at most `JUDGE_PER_RUN` (20) per run;
  - the panel: "Para este cliente" in the client dialog and "Le puede gustar a…" in the listing editor, each with
    "No es para este cliente".
- **Similarity scale, measured with Qwen on `scripts/embedding_eval.json`:**
  - a taste and an unrelated listing score 0.40 (median); a matching one 0.49 (median) to 0.59 (p90);
  - so `MATCH_SIM_FLOOR`=0.40 and `MATCH_SIM_CEILING`=0.60;
  - two listings' overall texts score 0.73 (median), and truly similar ones 0.83–0.89, so the behaviour scale is
    0.72–0.90;
  - the distributions overlap, which is why the judge decides and the code score only picks who gets judged.
- **Real run on the test data** (4 clients with real chats, 15 listings): 34 pairs, 19 judged. Each judgment took about
  18 s with Opus at high effort; the run was cut short when the API credit ran out.
  - The judge is very detailed. For a client wanting something cheap near the lake it gave DEMO-001 58/100: right zone,
    3 bedrooms and a pool, but not cheap. It also noticed that the photos are illustrations and that photo 2 shows two
    floors while the description says one.
  - It rejected Asunción apartments for a client who wants CDE en pozo (12/100 and 5/100).
  - For Mohammed (Paraná Country Club, USD 700–800k) everything came out weak: nothing in the catalog fits him, which
    is right.
- **Fixed during the run:**
  - Listings a client already looked at were offered as new: the chat never moved a listing from "sugerida" to
    "vista" (`records.mark_interest`). Now it does, and matching also treats "vista" as known.
  - Clients from chats before signals existed (the 4 test clients) still have that gap. New chats do not.
- **Limits today:**
  - the code score varies little between listings (0.16–0.36 in the run), so the judge does the real ranking;
  - re-judging at night through the Batch API is phase 4.

## Phase 1 result: the note taker

- **Profile scenarios:** `scripts/profile_scenarios.py` runs 7 chats in Spanish and Portuguese through the real note
  taker (Opus 5.5, effort high) and checks the notes it saved. 7/7 passed:
  - an investor in CDE: purpose, zone, budget, "sacada con vista al río", no ground floor, pays cash;
  - a family with a dog, in Portuguese: renting, Hernandarias, children, a big patio, near a school;
  - a change of zone: Luque is replaced by San Lorenzo;
  - sensitive data: it noted "planta baja, sin escaleras" and nothing about the wheelchair;
  - a chat with nothing to note: no notes;
  - a discard with a reason, and something they loved;
  - an agent's note: kept untouched.
- **Real chats:** on the 4 test clients (118 real messages from earlier testing) it wrote 33 notes, each with the
  client's exact words, and code rejected none. Examples: "no le gustó la PROP-001", "le interesó la PROP-002, casa
  moderna de dos plantas", "no quiere más country club", "entre 700.000 y 800.000".
- **Checked live, 28/10 (two fixes came out of it):**
  - A note said Mohammed "pidió fotos tres veces y quiso visitarla" but kept only the quote about photos. It was true
    (he wrote "voy a sendar para el martes"), but code could not prove the visit part. Now a note that joins several
    things carries one quote for each (`mas_citas`), each one checked, and the panel shows them all.
  - In one run the note about a ground floor named who needed it, and the quote could carry the health reason. Now
    the quotes are checked for sensitive words too, and the prompt says to quote only the need. The scenario passed
    3 times out of 3 after the fix.
- **Panel:** in Clientes, click a client to see:
  - their notes by category, each with its quote, a badge (lo dijo / deducido / asesor) and how many times they
    repeated it;
  - what they did with each listing;
  - their answer about recommendations;
  - the notes that changed.

  Agents can add, correct (the old note goes to the history) or remove notes.

## Phase 0 result: which embedding model

`scripts/measure_embeddings.py`, run against the test data (15 listings, 128 pieces of text with the 84 photos described
by Sonnet). It searched 60 tastes, 30 in Spanish and 30 in Brazilian Portuguese (`scripts/embedding_eval.json`).
Each was compared with the listings that truly match it, judged by hand.
"Acierto@1": the first suggestion is right. "Recall@5": share of the right listings among the first five.

| model | how | acierto@1 ES | acierto@1 PT | MRR ES | MRR PT | nDCG@5 | recall@5 |
|---|---|---|---|---|---|---|---|
| word counts (no AI) | pieces | 0.77 | 0.47 | 0.83 | 0.61 | 0.62 | 0.68 |
| word counts (no AI) | joined | 0.57 | 0.40 | 0.71 | 0.55 | 0.56 | 0.67 |
| **Qwen3-Embedding-0.6B** | **pieces** | 0.73 | **0.70** | 0.84 | **0.80** | **0.76** | **0.83** |
| Qwen3-Embedding-0.6B | joined | 0.70 | 0.53 | 0.79 | 0.70 | 0.67 | 0.75 |
| BGE-M3 | pieces | 0.63 | 0.53 | 0.75 | 0.69 | 0.67 | 0.76 |
| BGE-M3 | joined | 0.70 | 0.57 | 0.79 | 0.70 | 0.67 | 0.75 |

What it says:
- **Splitting each listing into pieces beats one joined text** with the chosen model, as designed.
- **Portuguese is where embeddings earn their place.** Word counts get 0.47 when a Brazilian's words ("churrasqueira",
  "academia", "sacada") differ from the agency's. Qwen gets 0.70. In Spanish, word counts are already about as good.
- **Some "misses" are debatable.** One example: "estilo moderno con grandes ventanales" → PROP-004, whose photos show
  a modern building. That is why phase 2 lets an AI judge the few best candidates instead of trusting the ranking alone.
- **Speed and size (Mac CPU):** loads in 3 s, about 0.26 s per listing piece, 0.2 s per taste, 1.6 GB of RAM.
  Embedding 1,000 listings (~10,000 pieces) the first time takes about 45 minutes in the background. After that only
  changed pieces are embedded.
- **On a Linux server,** install torch from the CPU-only index (the default wheel pulls several GB of GPU libraries).
  If the VPS lacks the RAM, switch to voyage-4 (`EMBEDDING_PROVIDER=voyage`): everything is re-embedded in the
  background and nothing else changes.
