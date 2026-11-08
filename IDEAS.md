# Ideas and pending work

Nothing here is built yet. Rule we keep: **code decides, the AI only understands the message and words the answer.**

## Scheduling

### Rules per agent (designed, not built)
Today everyone shares the agency rules in `.env` (Mon-Sat 9-18, 45-min visits, 3 h notice) plus the agent's Google
Calendar busy times and booked visits. Each agent should have their own:
- **Weekly hours**: "Monday and Thursday 13-17". Table `agent_availability` already exists, unused.
- **Days off**: "this Friday I can't", vacations. Table `agent_time_off` already exists, unused.
- **Visit length**: how long one visit takes (a big land plot may need 90 min, an apartment 30).
- **Buffer between visits**: travel time kept free before/after each visit (San Bernardino → Asunción is not 0 min).
- **Maximum visits per day**.
- Agents without their own rules fall back to the agency defaults.

Open questions to decide before building:
- How long is a typical visit per property type? Same for all agents or per agent?
- Should the buffer depend on distance between consecutive visits (Google Routes API) or be a fixed number?
- Slot step: every hour, or every 30 min?

### Agent commands in Telegram, parsed by code (not by the AI)
```
/horario lunes 13-17, jueves 13-17
/horario lunes a viernes 9-12 y 14-18
/libre viernes 09/10        /libre 20/12-05/01
/duracion 60   /margen 30   /maximo 4
/horario   (shows the current rules)
```
The bot repeats what it understood so the agent can check it. Needs the agent on a separate Telegram account from
test clients. Later: same settings in the admin panel.

### Other scheduling items
- **Code check on the AI's scheduling answer** (like the one for searches): if the reply doesn't contain the times
  the code offered, the code writes the reply.
- **Agent sets a time agreed by phone**: "confirmado viernes 10hs con Moha" → the visit moves and is confirmed.
- **Cancel a visit**: client says "no puedo ir" → frees the slot, deletes the calendar event, tells the agent.
- **One pending visit per client and property**: if a client asks for a new time by text instead of the buttons, move
  the existing visit instead of creating a second one.
- **Visit outcome**: after the visit the agent marks "realizada / no asistió" and the client's interest.
- Reminder to the agent for handoffs that stay open (complaints, negotiation, sellers).

## Conversation
- **Conversation states**: active / waiting for agent / agent took over / closed, with a closing message.
- **Seller interview**: owner says "quiero vender mi casa" → bot collects type, zone, size, highlights → draft
  listing for the agent to review (the AI drafts, the agent publishes).
- **Reply with voice** to clients who send audios (text-to-speech), optional per agency.
- **Whisper on a GPU / bigger model** (`WHISPER_MODEL=large-v3-turbo`) if Paraguayan accents or jopara are misheard.
- **Follow-up after silence**: a client who stopped answering after seeing listings gets one friendly message the
  next day (needs WhatsApp/Telegram rules on proactive messages).
- **Lead assignment**: which agent gets which client (by zone, specialty, load).

## Search
- **Automatic location references**: when a listing is placed, find nearby landmarks once (shopping, schools,
  avenues) and save "a unas 5 cuadras del Shopping del Sol". The bot then answers "¿qué hay cerca?" with real data.
- **Generic places** ("cerca de un lago", "cerca de un colegio" without a name): precompute distance from each
  listing to water, schools, parks… with OpenStreetMap + PostGIS. Measure to the real shoreline, not a box.
- **Semantic search over descriptions (embeddings + pgvector)**: part of the recommender plan, see `RECOMMENDER.md`.
- Travel-time search ("15 minutes from my work"): Google Routes API.

### From the catalog of client questions (research, 17/10/2026)
Not built because the data does not exist yet; today these go to an agent or get "no tengo ese dato":
- **Listing fields:** title status, services (ANDE, ESSAP, pozo), street type and distance to asphalt, frontage,
  corner/avenue, floor and elevator, levels, year built or "a estrenar", condition, orientation, private vs shared
  amenities, available from, price unit for temporary rentals (night/day), capacity, credit eligible, own financing
  (down payment, installment, term), accepts swap, hidden price. Each one turns a question into a fact and a filter.
- **Location pin** shared in Telegram: search around those coordinates (needs the channel to pass the location).
- **Saved search alerts** ("avisame si entra algo así"): replaced by the recommender plan in `RECOMMENDER.md`
  (taste profiles, matches in the panel, messages to quiet clients).
- **Earlier lists** ("la segunda de antes"): keep a history of result lists, not only the last one.
- **Price per m²** from our own listings, as a reference (never a valuation).
- **Office hours** in `agency_faq.json` are text; with real hours, "¿están ahora?" could be answered and the
  handoff reply could say when an agent will write.

## Photos
- Replace the demo illustrations with **real photos**, then re-measure the recognition thresholds.
- Panel photos stored in MinIO / object storage instead of a folder (needed for more than one server).

## Channels
- **WhatsApp**: Jhoan's code already supports it. Evolution API (QR, unofficial, risk of ban, use a dedicated
  number) or Meta Cloud API (official, per-message cost). The bot logic is already channel-independent.
- Telegram via **webhook** instead of polling (needed for more than one bot instance).

## Product
- **Admin panel** (basic version built: listings with map pin, photos, status/buyer, clients list). Still missing:
  login per agent, conversations, visits calendar, agent rules, handoffs.
- **Google Maps in the panel** instead of OpenStreetMap: address autocomplete while typing, satellite view to place
  the pin on the right roof, Street View. Needs the Maps JavaScript API enabled on the same Google key.
- **Public website** as a real Next.js site (like `ultra/web`), with the agency's domain.
- **Privacy**: client data deletion on request, data-retention policy, terms for owners about location privacy.
- Analytics: conversations per day, visits booked, conversion, unanswered questions (to know what to build next).

## AI and cost
- **Groq paid tier** (free tier = 8,000 tokens/min ≈ 2-3 simultaneous chats).
- A stronger model (e.g. Claude Sonnet) follows the rules more reliably; compare cost vs. quality.
- Track AI cost per conversation; alert when a day goes over budget.

## Deployment
- One VPS with Docker Compose: API + bot + Postgres/PostGIS + Redis + nginx with HTTPS (Jhoan's VPS or our own).
- Update Dockerfile/compose (OpenCV, photos, migrations at startup, bot as its own service).
- Secrets on the server only; daily database backups; move off the Mac and the Raspberry Pi.
- Later: managed Postgres, then containers with autoscaling. Kubernetes only with many services and a team.

## Known limitations today
- Whisper runs on the Mac's CPU: one audio at a time (~1-2 s each); fine for a demo, a queue on a busy day.
- Website only on `localhost`; everything runs on the Mac with Redis on the Pi.
- Demo photos are illustrations; demo listings are fictional.
