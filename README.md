# Real Estate Agent Backend

A conversational real estate assistant for WhatsApp, Telegram and the web. It uses the same architecture as the `ultra` ice cream backend (FastAPI api + worker + Postgres + Redis + MinIO + a CrewAI LLM), with a real estate domain instead of catalog and orders.

**Rules we always follow** (the AI never decides, the code does; every fact from the database; Spanish and Portuguese;
privacy): see [`CLAUDE.md`](CLAUDE.md).

## Status

This is a draft. So far it has the **data model, folder layout, migrations, property map location (PostGIS), and "near a named place" search via Google Maps**. Channels, worker and AI are still to build (see "Next steps").

## Run

Without Docker (local PostgreSQL 17 + PostGIS + pgvector from Homebrew, data in `.pgdata/`):

```bash
# start / stop the local database (needed again after every reboot)
/opt/homebrew/opt/postgresql@17/bin/pg_ctl -D .pgdata -l .pgdata/server.log -o "-p 5432 -k /tmp" start
/opt/homebrew/opt/postgresql@17/bin/pg_ctl -D .pgdata stop

# once: pgvector (the recommender's vectors); only a superuser may enable it
brew install pgvector
for db in realestate realestate_test; do
  /opt/homebrew/opt/postgresql@17/bin/psql -h /tmp -U postgres -d $db -c "CREATE EXTENSION IF NOT EXISTS vector"
done

cp .env.example .env              # then set GOOGLE_MAPS_API_KEY
uv sync --extra dev --extra embeddings-local   # the second one: the recommender's embedding model
uv run alembic upgrade head
PYTHONPATH=src uv run python scripts/seed_demo.py    # demo tenant + listings around Lago Ypacaraí
uv run pytest -q                  # uses the separate realestate_test database
uv run uvicorn app.main:app --app-dir src --reload   # http://localhost:8000/docs
```

With Docker instead: `docker compose up -d postgres redis minio`, and use the same commands from `uv sync` onward. The
Postgres image is built from `docker/postgres.Dockerfile` (PostGIS + pgvector, Postgres 17).

## Demo day

- `scripts/start_demo.sh`: starts the database, runs migrations and a pre-flight check (Postgres, Redis on the Pi, Groq, Telegram, Google Maps, Google Calendar, demo agent, recommender), then the website, the bot and the recommender worker (`logs/recommender.log`), and keeps the Mac awake while the bot runs.
- `scripts/stop_demo.sh` (`--all` also stops the database).
- `PYTHONPATH=src:scripts uv run python scripts/reset_demo.py --yes`: deletes all leads, visits, chats, owners' offers, the recommender's matches and messages, the AI costs and the calendar events the bot created; keeps the listings (photos, vectors), the outreach rules and the advisor's kept answers. Run `scripts/backup_data.sh` first.
- `scripts/backup_data.sh <name>`: saves the database and the listing photos to `backups/<date>-<name>/` (git-ignored: it holds client chats).
- `scripts/restore_data.sh backups/<folder>`: stops the bot and the website, backs up what is there now, then puts that backup back.
  `backups/2026-10-27-datos-de-prueba/` has the test data from before the official listings (15 listings, 4 test clients with their chats).
- `DEMO.md`: the step-by-step demo script.

## Public catalog (separate from this backend)

- **Where it lives:** the public website is a static catalog in its own folder, `../realestate-catalog`. It is a book
  whose pages turn, and it is published on GitHub Pages. It has no admin panel and no API.
- **What it shows:** each building opens a sheet with photos and typologies.
- **No prices:** each typology has a button that opens the bot on it (`?start=web-<code>`), and the bot answers the
  price.
- **Update it:** run `PYTHONPATH=src uv run python scripts/build_catalog.py` after the listings change. It rewrites the
  catalog's `data.js` and `photos/`; prices, payment plans and agents' notes are never exported. Then push the folder
  (its README explains the first publication).
- **The bot's link:** once it is published, set `PUBLIC_WEBSITE_URL` to its address; the bot's first message ends with
  it.

## Website (local, with the panel)

`uv run uvicorn app.main:app --app-dir src --reload`, then open http://localhost:8000. The same server serves the API,
the admin panel (`/admin/`) and the older local page (`src/app/web/`). The public catalog above replaces that page
for clients.

- Cards, filters, and a map with **approximate** locations. Each card's **"Consultar por Telegram"** opens `t.me/<bot>?start=<CODE>`, and the bot greets the client about that property directly.
- **Location privacy:** the exact pin (`latitude`/`longitude`) never leaves the server. The public sees `location_reference` (text the agency writes, e.g. "A pocas cuadras de la costa del Lago Ypacaraí") and `public_latitude`/`public_longitude`: a point shifted up to 60% of `public_radius_m` (600 m), stored once so it can't be averaged out, drawn as a circle. The bot only receives rounded distances ("a unos 2 km"), so a client can't triangulate the property. The address is public only if `show_exact_address` is true.
- **Photos:** drop files in `src/app/web/photos/` named by code (`DEMO-001.jpg`, `DEMO-001-2.jpg`, …). Listings without photos show a drawn placeholder.
- Demo data: `PYTHONPATH=src uv run python scripts/seed_demo.py`: 10 fictional listings in real Paraguayan places. Don't run it once the official listings are loaded: it adds the 10 back.

## Photos

- Listing photos live in `src/app/web/photos/` as `<CODE>.jpg` (cover), `<CODE>-2.jpg`, … and are registered in `property_media` with a perceptual fingerprint by `scripts/seed_demo.py`. The demo ones are illustrations drawn by `scripts/generate_demo_photos.py`; replace them with real photos (same names), rerun the seed, and restart the bot.
- **The bot sends photos:** when the client asks for photos, the code sends that listing's real files (one Telegram album: 5 of a listing, up to 10 of a building or a set). "Fotos de la pileta", "los planos", "el quincho": only the photos in that set (`photo_sets.asked_sets`, the client's words read by code). A building's set goes after its cover, so a pool photo never goes alone. A set with no photo is said as it is, and the advisor is offered:
  - the listing says it has it: "todavía no tengo fotos de la piscina, aunque su ficha dice que tiene";
  - the listing does not say it: "en la ficha no figura";
  - "sí" sends her the request as a question she can answer.
- **A building's photos are kept once** (`services/photo_sets.py`): its facade, pool and amenities live on the project (`property_media.project_id`), and each typology shows them after its own (its plan, its rooms). In the chat a typology's photos start with the building's cover; in the web catalog and the panel's lists, where typologies are seen side by side, each one shows only its own.
- **Sets:** each photo is in one or more sets (fachada, piscina, quincho, amenities, plano, dormitorio…), so the code picks photos by what they show. They are seeded from what the vision model wrote about the photo ("Amenities: terraza con piscina" is also the pool), and the advisor corrects them in the panel.
- **In the panel** (a listing's editor → Fotos): the building's section, then each typology's, grouped by set. For each photo you can:
  - change its sets;
  - make it the cover;
  - mark it ⭐ main: up to 3 per section, the photos that go with a result. With none chosen, the code uses the cover and the best photo of each set;
  - move it between the building and its typologies;
  - hide it: no client sees it, and the recommender and photo recognition skip it;
  - delete it.

  The code warns, for free, about what is missing or contradicts the listing: no facade photo, "dice piscina" with no pool photo, a pool photo when the listing has no pool, a typology with no plan. **"Ya las revisé"** marks the building as checked, and a photo added later turns it back to "sin revisar". The listings list shows "fotos sin revisar".
- `scripts/split_building_photos.py [--yes]` moved the copies loaded before (08/11/2026: 185 photos → 69, the same files byte for byte), after a backup. New projects (the importer, a brochure accepted in Captaciones) keep their shared photos on the building from the start.
- **The client sends a photo:** recognized by code, never by the AI (`services/photos.py`): perceptual hash for the same photo re-sent/compressed, then ORB keypoint matching for screenshots and crops. Match → the conversation continues about that listing. Close to two listings → the bot lists them and asks. No match → a fixed reply (website link, or describe what you like); no AI cost. Client photos are not stored. Limit: `GUARD_IMAGES_PER_DAY` (10).
- Thresholds (`ORB_MIN_INLIERS`, `ORB_MIN_RATIO`, `MIN_INLIER_SHARE`, …) were measured on the demo photos; re-check them once real photos are loaded.
- **Scale:** the client photo is not compared with every listing photo. Keypoints of all listing photos live in one FLANN/LSH index; only the 8 best-voted photos get the geometric check. Measured: 1,000 listing photos ≈ 0.3 s per client photo (it was ~10 s comparing one by one). Keypoints are cached in `.cache/photo_features/`, so restarts don't recompute them. Memory ≈ 32 KB per photo (10,000 photos ≈ 320 MB).

## Visits in Google Calendar

The bot pre-books visits as **tentative "POR CONFIRMAR" events** in the agent's calendar, only in free slots inside working hours (`VISIT_START_HOUR`–`VISIT_END_HOUR`, `VISIT_WEEKDAYS`, at least `VISIT_MIN_NOTICE_HOURS` ahead, `VISIT_DEFAULT_MINUTES` long). If the time is taken it offers the next free slots, and the agent gets a `coordinar_visita` handoff to confirm.

Setup (no OAuth client needed, it uses a service account):
1. Google Calendar API enabled in the Google Cloud project; service account `realestate-calendar@n8nano-486415.iam.gserviceaccount.com`.
2. Its JSON key saved as `secrets/google-calendar.json` (git-ignored). **Never commit it.**
3. The agent opens Google Calendar → Configuración → their calendar → *Compartir con personas específicas* → adds the service account email with **"Hacer cambios en los eventos"**.
4. `.env`: `GOOGLE_CALENDAR_ID=<agent calendar id, usually their Gmail>`, then rerun `scripts/seed_demo.py` so the demo agent gets it.

Without the key file the bot still works and leaves visit requests for agents to coordinate by hand.

**Agent confirmation:** agents are recognized by `agents.telegram_user_id` (demo: `DEMO_AGENT_TELEGRAM_ID`). When a visit is pre-booked, the bot sends that agent a Telegram message with a **✅ Confirmar visita** button. Only that agent can press it; pressing it removes "POR CONFIRMAR" from the calendar event, marks the visit `confirmada`, closes the `coordinar_visita` handoff and tells the client. If the calendar update fails, nothing is confirmed. Still to build: "otro horario", "contactar al cliente", reminders.

## Telegram bot

Needs in `.env`: `TELEGRAM_BOT_TOKEN`, `ANTHROPIC_API_KEY` with `LLM_PROVIDER=anthropic` (or `GROQ_API_KEY` with `LLM_PROVIDER=groq`), and `REDIS_URL` (Redis runs on the Raspberry Pi over Tailscale, so Tailscale must be on).

```bash
PYTHONPATH=src uv run python -m app.workers.telegram_bot          # the bot (polling, no public URL needed)
PYTHONPATH=src uv run python scripts/chat.py "hola" "busco casa"   # same brain from the terminal, no Telegram
```

### Where a client comes from, and their first message

- **Where they came from:** the website's links tell the bot through Telegram's start parameter.
  - `t.me/<bot>?start=web-PROP-001` is a listing's button; `?start=web` is the general button.
  - A client who simply opens the bot or writes to it comes from the chat.
  - Older links that carry only `PROP-001` still count as the website.
  - A new place (an ad, a QR) gets its own word in `START_SOURCES` (`workers/telegram_bot.py`).
- **The advisor:** a new client's first reply is the advisor's (`ADVISOR_NAME`, `ADVISOR_TITLE` and `ADVISOR_SHORT_NAME` in `.env`).
  - **From the chat, only "hola"** (or Telegram's Start button): the advisor's welcome, as written and signed. The same for a known client who says hello with no chat going on.
  - **From the chat, with a question:** "¡Hola! Gracias por contactarme ✨" and then the answer.
  - **"Quiero ver el catálogo"**, "mostrame la página", "pasame el link" (read by code, `understanding.CATALOG`): the catalog's link, at any time. "El catálogo de Lapachos" goes to the AI.
  - **From a listing's button:** straight to that listing ("Gracias por escribirme por …"), with its price, what is left and the next step.
  - **The signature:** every first reply ends with the advisor's name and title. The website link is added unless they came from the website.
  - From the second message on, the bot goes straight to the point.
- **A client who comes back** (after `NEW_SESSION_AFTER_HOURS`) and says hello gets a warm welcome, never reworded: "¡Hola de nuevo, Mohammed! 😊 ¡Qué alegría leerte otra vez!", where they left off (the last listing they opened: "te quedaste viendo … (PROP-006). ¿Querés que sigamos con esa?"; else their search), what was sold meanwhile, their visits, the catalog for anything else, and "Cecilia está para ayudarte en lo que necesites ✨". With a request instead, "¡Hola de nuevo…! ¡Qué alegría leerte otra vez!" and the answer.
- `PUBLIC_WEBSITE_URL` must open from a client's phone: `localhost` only works on this Mac.

### Owners who offer a property ("Captaciones")

- **What the bot asks:** a client who wants to sell or rent out their property ("quiero venderle mi casa a Ceci") is asked one thing at a time: operation, type, zone, bedrooms, m² and price. The answers become a `seller_offers` row, waiting for the advisor.
- **Where the advisor decides:**
  - on Telegram, in a message with **✅ Me interesa** / **✖️ No, gracias**;
  - in the panel's **Captaciones** tab, whose title counts the offers waiting.
- **Accepted:** the owner hears that the advisor is interested and will get in touch.
  - The advisor gets the owner's number on Telegram. If the bot does not have it, it asks the owner to share it with Telegram's button.
  - Until the advisor taps "Listo, devolver al bot", the bot forwards the owner's messages to them, as with any handoff.
- **Declined:** the owner is thanked on the advisor's behalf.
- **Telling the owner:** a decision taken in the panel reaches the owner within seconds, through the bot worker (`tell_offer_decisions`). The owner is told once (`client_told_at`).
- **A brochure instead of answers** (a developer's PDF, and its price list in PDF, Excel or a photo): the bot reads the whole project in the background (`services/project_draft.py`) and asks the sender only what it is still missing, one thing at a time.
  - **Photos:** the code keeps only what each image shows on its page (no black bands where it was see-through). It leaves out plain backgrounds, logos and watermarks laid over the page, and an image the brochure uses twice (kept where it shows largest). Then `ANTHROPIC_VISION_MODEL` looks at the rest and takes out what is no photo. It never adds or relabels one; without its answer, every photo stays.
  - **A file that comes later** (the price list of a brochure already read): the project is read again with it. What the sender had answered stays, filling only what the files do not say. The same files are not read twice; a reading made with other files too is never copied.
  - **Several projects sent at once:** the AI names each file's project and the code groups them (`seller_offers.split_by_project`): a file goes with another whose project has the same name or a word of it, or with a brochure that writes the sizes (m²) of its price list. Words like "torre", "garden" or "business" say what a project is, not which one. Each project is its own offer and is read now; the sender is asked what each still needs one project at a time, and each goes to the advisor when it is complete.
  - **A list with no unit codes** (one row for each floor and size): the floor is the code, with the size when one floor has several ("5 (28 m²)"). Two blocks with the same numbers and sizes (apartments and offices) take their typology ("7-4 Oficina"). A code shared only once or twice is a misreading: it stays a problem of the list.
  - **A row for several units** ("7.8.9.10" on floor after floor): one unit each (7-7, 7-8…), so the count is right.
  - **Plans to choose from** (24, 36 or 48 cuotas): the check of a unit's payments counts the one closest to its price, not all of them. Payments of different kinds (refuerzos and cuotas) still add up.
  - **Parking and storage are sold apart:** a unit or typology called cochera, estacionamiento, garage or baulera is never a typology of the project. Each kind becomes one line of what is sold apart, with its size and price ("Cochera auto (12,5 m²): USD 9.800"), and so does a condition that only gives a parking price.
  - **Conditions the client may read:** a condition stays only if the document says it: most of its words and every number in it. A note of the AI about its own reading ("se crearon como tipologías propias") is left out. A file without text (a photo, a scan) cannot be checked, and its list is unverified anyway. The payment plan is written once, even when each page of the list says it in other words.

### How the bot answers: the AI never decides, and never answers from memory

Telegram → Redis queue (waits 2.5 s so several quick messages are one turn) → four steps (`src/app/dialogue/`):

1. **Understand** (`understanding.py`): obvious messages ("hola", "sí", "2", "PROP 002") are read by code. Otherwise the AI
   fills in a form (`Understanding` in `ai/schemas.py`: intent, search filters, which listing, day/time…). The form has
   **no field for a reply**, so the AI cannot answer the client. Instructions: `ai/prompts/understand.md`.
2. **Decide** (`policy.py`): fixed rules, one per intent, plus the conversation state the code keeps in Redis
   (`DialogueState`: current search, last list shown, listing being discussed, what the bot asked, times offered).
3. **Look up** (`facts.py`): every fact comes from SQL queries run now (listings, prices, availability, the calendar).
   The state only stores codes, never prices, so nothing is ever repeated from memory.
4. **Write** (`replies.py`, `writer.py`): the reply is a template filled with those facts. With `REPLY_REWORDING=true`
   the AI rewords it (`ai/prompts/write.md`), and the code checks the result: any code, price, number, link, promise
   ("dame un segundo"), apology for earlier messages, or dropped listing that is not in the facts → the template is sent.
   Lists of visit times and photo messages are never reworded.

### Results come as messages, a building once (`dialogue/cards.py`)

- **A search shows results, not listings.** A building (a project) is one result with its typologies that match; a listing of no building is one too. The SQL still finds typologies (up to 30); the code groups them, and the total counts a building once (`property_search.count_options`).
- **Each result is its own message:** its 3 main photos (the ⭐ of the panel, `photo_sets.main_photos`) with its card under them. When the client looks for something with photos of its own ("con piscina"), its photo takes the last ⭐'s place, never the cover's.
  - A building's card: from what price, which rooms and sizes, where, units left, what the building has. A unit's own things (balcón, placard) stay out.
  - A listing's card: its code, price, size and place.
- **Order of the messages:** a short intro ("Encontré 3 edificios (…)") first, then the cards, then the question: "¿Cuál te interesa? Decime el número". When there are more: "Hay 2 más: ¿querés ver más?". Notes and other answers of the same message go after the cards, before the question.
- **Opening a building** ("la 2", "el de Lapachos", or just "Lapachos", read by code):
  - its photos and full card (who builds it, the works, the payment plan);
  - a **map pin**: the exact point when the agency shows the address, else the public one;
  - one message per typology (its plan, its price, units left), the cheapest first, 3 at a time;
  - "ver más" goes on with its typologies, then back to the other results.
- **What the bot remembers** (`DialogueState`):
  - `listed`: one code per result (a building's first typology stands for it);
  - `buildings`: which results are buildings and their typologies;
  - `building` / `typologies`: the building opened.
  "La 2" is about the list the client is looking at. The AI sees a building by its name and position, never a code.
- **No buttons:** the client answers with the number or the name, the same on Telegram and WhatsApp.
- **Each channel shows the same turn its own way:**
  - Telegram: the photos as an album with the card as its caption, the pin as a venue. Photos sent once go again by their Telegram file id, without uploading.
  - WhatsApp (`channels/whatsapp.py`, ready but not connected until the agency has its number): **one image per result**, its main photo, with the card as caption; the pin as a location message; bold as `*…*`.

### How clients refine a search (all decided by code, counted in SQL)

- **What they don't want** ("no quiero más country club", "fuera de Luque", "que no sea departamento", "sin pileta"):
  `exclude_zones`, `exclude_property_types` and `must_not_have` in the form. They add up over the conversation, are
  saved with the client's search (`lead_search_criteria`), and end when the client asks for that zone or type again.
  If the client asks for an excluded listing by its code, it is shown with a reminder ("Ojo: queda en …").
  "Barrio cerrado"/"country" in general matches every gated community; regions ("Central", "Gran Asunción",
  "Cordillera", "Alto Paraná", "Itapúa") stand for their cities (`property_search.REGIONS`); "el interior" is
  "fuera de Gran Asunción".
- **Overview instead of a list** ("¿qué otras ciudades tenés?", "¿qué tipos manejan?", "¿qué precios?"): one grouped
  query over the whole inventory (`summarize_properties`), by zone, type or price, with counts and prices. The zones are
  numbered and "2" picks one. Broad searches (no zone, many results) offer it.
- **Real counts:** "Encontré 13 opciones" is a `COUNT`, not the size of the page. When nothing matches, the reply says
  what changing one criterion would give ("Sí tengo 6 con otro presupuesto y 3 de otro tipo"), or that the matches are
  in what the client ruled out, or in the other currency.
- **Relative requests**, computed from the listings the client was shown (the AI never sees prices): "algo más barato"
  (under the cheapest shown), "con más piezas", "más grande" (+10% m²), "puedo estirar un poco" (+20% budget),
  "como la 2 pero más barata". Also order ("la más barata", "la más grande"), "unos 100 mil" (+10%), bathrooms, built
  and land m², and amenities in the client's words (pileta = piscina, garage = cochera, plus the furnished / pets /
  parking columns).
- **Other intents:** "esa no me gusta" / "ninguna me gusta" (never offered again), "¿tenés otra como esa?" (same type
  and operation, ±25% price), "¿qué diferencia hay entre la 1 y la 2?" / "¿cuál me recomendás?" (side by side, no
  opinion), agency questions (commission, hours, office, requirements, financing… answered with the agency's own text
  in `agency_faq.json`, or handed to an agent), and two requests in one message ("fotos de la 2 y decime si acepta
  mascotas").
- **Questions the data doesn't answer** ("¿tiene título?", "¿es zona segura?"): the bot says it doesn't have that data
  and offers an agent; "sí" sends the agent the question.
- **Budget in the other currency:** with `USD_TO_PYG` set (guaraníes per dollar), "casa hasta 900 millones" also finds
  houses priced in dollars and the reply says the converted amount. Without it, the bot asks for the budget in the
  listings' currency.

`PYTHONPATH=src uv run python scripts/scenarios.py` replays about 40 whole conversations against the real AI and
database and checks what the code decided (`-v` prints every reply). Run it after changing a prompt or a rule.

Each turn is logged as `turn telegram/<chat> intent=… plan=… listings=… written=ia|plantilla`, so a conversation can be
traced exactly. Requests for a person, owners who want to sell, visits without a calendar and searches with no luck
become `handoffs`, and the agent gets a Telegram message with the context and buttons.

Commands the client can send: `/start`, `/reiniciar` (forget the conversation).

With Groq's free plan (about 8,000 tokens per minute) several people chatting at once hit the limit; Claude (`LLM_PROVIDER=anthropic`) does not have that problem.

## Spanish and Portuguese

- Every reply exists in Paraguayan Spanish (`src/app/dialogue/replies.py`) and Brazilian Portuguese (`replies_pt.py`), written by people with the same names; `tests/test_language.py` fails if one is missing in Portuguese or has different `{blanks}`. Telegram buttons, visit messages, reminders and limits are in both too (`*_PT` texts).
- The AI only marks which language a message is in (`idioma`); plain messages ("oi", "obrigado", "sim", "não") are read by code. The client's language is saved on the lead (`leads.language`), so reminders and agent-confirmed visits reach them in it. A new client starts in their Telegram app's language.
- Portuguese replies are sent as written; the AI only answers questions about a listing's data, in Portuguese. Listing titles and descriptions stay as the agency wrote them; known amenities are shown in Portuguese (`replies_pt.AMENITIES`).
- Agents always read Spanish; the handoff notice says when the client writes in Portuguese.
- Budgets in reais: set `USD_TO_BRL` (reais per dollar) and the bot searches in dollars and says the conversion; with 0 it asks for the budget in dollars.

## Investment: listings en pozo

- In the panel each listing has an **Etapa**: *Terminada* or *En pozo / preventa*, and for en pozo the delivery month. En pozo can only be for sale (the panel and the API enforce it).
- Buying (`venta`) and renting only offer finished listings; a client who wants to invest (`inversion`: "para invertir", "en pozo", "preventa", "na planta") sees the en pozo ones plus the finished ones for sale. A buyer whose search also matches listings en pozo is told about them in a note. A buyer whose search only matches listings en pozo sees those, after "Con entrega inmediata no tengo departamentos en venta en Ciudad del Este: lo que tengo está en pozo (todavía en obra)." (same type, rooms and zone: other types are never mixed in).
- The website has an "Invertir" filter with the same rule, and cards say "En pozo · entrega <mes año>".
- Vocabulary the bot understands (both languages): monoambiente / estudio / studio / kitnet (no bedrooms), loft, penthouse / cobertura, "N ambientes" (N-1 bedrooms), sacada, churrasqueira, vaga, condomínio fechado, chácara, quartos, suítes… (`src/app/ai/prompts/understand.md`).

### Projects sold by units (towers en pozo)

- A **project** (`projects`) holds what its typologies share: developer, description, payment plan, conditions, what is sold apart (parking, storage), the price list's name and validity date, construction time and notes for agents only.
- Each **typology** (monoambiente, 1 dormitorio, oficina…) is one listing with its table of **units** (`property_units`): code, floor, areas, position, price, status (disponible / reservada / vendida), its own payment plan and other data.
- The listing follows its units (`services/units.py`):
  - its price is the cheapest unit for sale ("desde"), and its area is the largest unit's;
  - it is available while one unit is, reserved when only reserved ones are left, and sold when all are sold;
  - an agent's "borrador" or "retirada" stays as the agent left it.
- Price history is kept per unit (`property_price_history.unit_code`). Selling the cheapest unit raises the "desde", and that is not a price drop; only a unit whose own price fell is ("…, unidad 13A").
- The bot shows:
  - how many units are left, on which floors, of what size and at what prices (each one with its payment when 20 or fewer are left);
  - when the list has one price per floor and no unit numbers (`unidades por piso` in the unit's details), the floors for sale and that an agent confirms which units are left, never a count; the catalog shows no count either;
  - the project's payment plan when asked about financing;
  - what is sold apart;
  - the other typologies of the project.
  
  After the price list's date it says an agent confirms the prices. Agent notes never reach the bot.
- Panel:
  - **Proyectos** in the listings toolbar: projects with their typologies, and the project editor;
  - in a typology's editor, the project and the units table: status changed per row, and each unit edited in its own dialog. Price and m² come from the units.
- Loading a developer's price list: `PYTHONPATH=src uv run --extra import python scripts/import_project.py OficialData/proyectos.json [--dry-run] [--publish] [--texts] [--only "<project>"]`.
  - The spec (in the git-ignored `OficialData/`, next to the PDFs) has each project's texts, location, photos (with crops for brochure pages), and the reader of its list (`scripts/price_lists.py`: `lapachos`, `tower47`, `boqueron`, `verona`, `oliva` for PDFs; `modena` for an Excel inventory, whose parking and storage rows stay out: they go in the spec's extras).
  - Run it again with each new list: units are matched by code, changed prices go to the unit's history, units missing from the list are marked sold, and texts and photos are written only when a typology is created (`--texts` rewrites the texts; `--photos` puts the photos as the spec says: which are the building's and which each typology's, their order and cover, without loading any twice and deleting the copies left over).
  - A photo in the spec can say what it shows (`{"file": …, "crop": […], "what": "Piscina: con jacuzzi, en la azotea"}`): its set comes from that text, without calling the vision model.
  - New typologies wait as "borrador" unless `--publish` is passed.
- The price list reader's exam: `PYTHONPATH=src uv run --extra import python scripts/brochure_eval.py [--only "<project>"] [--add "<project>"]`.
  - It reads the official lists as a list someone sends is read (Captaciones), and compares every unit with what the hand-written readers take out of the same PDFs. About USD 0.07; it fails on any difference or on a false "precio dudoso".
  - Run it after any change to the reader, its prompts, its model or its checks. `--add` adds a project loaded from a brochure, as the advisor left it.

## Quality and what the bot learns

- **Calidad tab:**
  - Every chat turn is kept in `conversation_turns`, with the problems the code sees in it (`services/quality.py`): the AI failed, nothing found, not understood, no data, the client repeated or complained, slow, a PDF not read.
  - A problem marked fixed shows again if it comes back.
  - **Night reviewer:** during the batch hours, `app.workers.recommender` sends the day's turns to `REVIEW_MODEL` (Haiku, Batch API, about USD 0.0001 a turn). Each turn goes with the client's next message, and comes back as bien, dudosa or mala (`services/turn_review.py`).
- **Learning from the advisor (`services/knowledge.py`):**
  - A question the data does not answer, once the client accepts to have it asked, reaches the advisor on Telegram. She answers by replying to that message, and the client gets her answer.
  - "💾 Guardar" keeps the answer: for the listing's project, given to the reply writer as data, or for an agency topic, sent as is.
  - An answer with a card number, a password or an account is never kept. The Calidad tab lists what was kept, to change or remove it.
- **Price lists in other formats:** Excel or CSV is read by the code, so every number is checked. A photo or screenshot can only be read by the AI: its project loads without publishing until the advisor checks the prices.
- **Retention:** a declined offer's files are deleted after `DECLINED_FILES_DAYS` (30). A loaded project's extracted photos are deleted after `LOADED_PHOTOS_DAYS` (7).

## Recommender (phases 0 to 5 of `RECOMMENDER.md`)

- **Permission:** after a client looked for something, the bot asks once whether it may write later with a listing that fits. It asks at a goodbye or a booked visit, never in the greeting. The answer, the date and the client's words are saved on the lead (`marketing_consent`, `consent_at`, `consent_evidence`). "No me escriban más" opts out at any time. Nothing is sent on our own yet (phase 3).
- **Listing vectors:** `app.workers.recommender` runs apart from the bot and keeps them up to date every minute:
  - each new listing photo is described once by `ANTHROPIC_VISION_MODEL` (style, light, view; off with `DESCRIBE_LISTING_PHOTOS=false`);
  - each listing is split into pieces (facts, description, amenities, one per photo), and every piece becomes a vector in `listing_embeddings` (pgvector);
  - only changed pieces are embedded again.
- **Model:** `EMBEDDING_PROVIDER=local`, `EMBEDDING_MODEL=Qwen/Qwen3-Embedding-0.6B`. It runs on our own machine and needs `uv sync --extra embeddings-local`. The model downloads once (about 1.2 GB). It takes about 1.6 GB of RAM while it works and is released after `EMBEDDING_IDLE_RELEASE_SECONDS` (600) without work. It was chosen by measuring: `scripts/measure_embeddings.py` with `scripts/embedding_eval.json` (60 tastes in Spanish and Portuguese); results are in `RECOMMENDER.md`.
- **Search:** `services/listing_vectors.nearest_listings(...)` finds the listings closest to a taste. Phase 2 uses it to pair clients and listings in the panel.
- **Signals:** the chat records every time a client sees, asks about, asks photos of, visits or discards a listing (`lead_signals`). Code weighs them: a visit 3, photos 2, details 1, a discard −2, coming back +2. Older signals count less (half after 60 days).
- **Note taker** (`services/taste_profile.py`, prompt `ai/prompts/notes.md`):
  - When a chat has been quiet for `PROFILE_QUIET_MINUTES` (45), or every `PROFILE_MAX_UNPROCESSED` (40) messages, the worker gives `PROFILE_MODEL` (Opus 5.5, effort `PROFILE_EFFORT`=high) only the new messages, the client's notes and their signals.
  - The AI proposes notes; code saves only the proven ones. Every quote must be in one of the client's messages (not the bot's); a note that joins several things carries one quote for each. A conclusion must point to an existing signal or note.
  - Agents' notes are never changed.
  - Sensitive data (health, religion…) is never noted, neither in the note nor in its quote: only the housing need is kept.
  - The summary is written by code from the notes.
  - `PYTHONPATH=src uv run python scripts/profile_scenarios.py` checks it with the real AI.
- **Panel:** Clientes → click a client: their notes with the client's words, what they did with each listing, their answer about recommendations, and the history. Agents can add, correct or remove notes.
- **Matches** (`services/matching.py`, `services/judge.py`, prompt `ai/prompts/judge.md`):
  - Each note becomes a vector.
  - A client whose notes changed is scored against every listing their saved search allows: operation and the en pozo rule, type, excluded zones and types, budget +15%, never discarded or already-seen ones. A listing that changed is scored against every client.
  - Score = taste − dislike + behaviour + price fit + place fit (`MATCH_WEIGHT_*`).
  - The best pairs (5 per client, 20 per listing, at most 20 per run) are judged by `JUDGE_MODEL` (Opus 5.5) note by note.
  - Code keeps a verdict only with a proof the listing has. A must-have or dealbreaker it fails rejects the match. Numbers in the texts must come from the data.
  - Judgments are kept until the client's notes or the listing change.
- **Panel:** the client dialog shows "Para este cliente" and the listing editor "Le puede gustar a…", with the score, the reason and ✓/✗/? per note. "No es para este cliente" dismisses a pair for good.
- **Messages to quiet clients** (`services/outreach.py`):
  - Once an hour the worker prepares one message for each client who said yes and has not written for a while. In order: a price drop on a listing they looked at; a new listing the judge rated high, compared with the one they liked; or a reminder.
  - Panel → Oportunidades: review, edit and send (it goes out within a minute), or dismiss. Turn on Automático to send within the hours and the daily cap set in Reglas. Each client can be set to always or never automatic.
  - A reply continues the chat about that listing, and what happened is recorded. Two unanswered messages in a row and the client is left alone ("frío").
- **CRM later:** every important change is written to `outbox_events` for a future connector (GoHighLevel or another); see `INTEGRATIONS.md`.
- **Measure and learn:**
  - Agents rate suggestions 👍/👎 (the reason of a 👎 goes into the client's profile).
  - Every decision is logged with a snapshot and its labels (`recommendation_log`).
  - The judge is shown the agents' decisions as examples.
  - 10% of the messages try the second best listing.
  - Panel → Resultados shows answers, agreement and cost.
  - `scripts/judge_exam.py` checks the judge against the agents before changing its prompt or model; `scripts/calibrate_matching.py` suggests weights and thresholds from the labels.
- **AI cost:**
  - Every call is recorded (`ai_usage`).
  - The background work stops for the day at `RECOMMENDER_DAILY_BUDGET_USD`, and the agent is told by Telegram.
  - Between 0 and 6 h the judge works through the Batch API at half price.
- **Learn** (phase 5):
  - **Photos as vectors:** `IMAGE_EMBEDDING_PROVIDER=local` turns every listing photo into a vector with SigLIP 2 (`ai/image_embeddings.py`, about 0.05 s per photo, released from memory when idle). The score gets a *style* part: how much a listing's photos look like those of the listings the client engaged with. The panel says "por las fotos se parece a PROP-003, que le gustó" when they clearly do. `scripts/measure_photo_embeddings.py` compares image models on our own photos.
  - **Clients like you** (`services/crowd.py`): from 10 clients with notes, each client's nearest clients by taste, and what they did with each listing. The panel shows counts only ("3 clientes con gustos parecidos se interesaron"), never another client's name or chat.
  - **Trained ranker** (`services/ranker.py`): learns from the decision log which pairs turn out well and orders the candidates the judge sees. It is retrained daily when there are new labels, and replaces the hand weights only if, on the newest cases it did not learn from, it orders the agents' 👍/👎 and the clients' answers clearly better. Otherwise it stays in the shadow. Panel → Resultados → "Lo que aprendió el sistema" shows which one orders and why, with "Entrenar ahora". `scripts/train_ranker.py [--dry-run]` shows what it learned.

## Location search

- **Property coordinates:** `PUT /api/v1/admin/properties/{id}/location` with `{latitude, longitude, version}`. This is what the panel calls when an agent drops the pin. `GET /api/v1/admin/geocode?q=<address>` returns candidate points so the panel map can jump to the address first. Postgres derives the `location` geography column (GIST-indexed) automatically.
- **Search:** `POST /api/v1/properties/search` with `{"filters": {...}, "lead_id": optional}`. `filters` is the same `SearchFilters` the AI returns. Example: `{"property_types": ["casa"], "near": [{"name": "Ypacaraí", "kind": "lago", "max_distance_m": 2000}]}`.
- **How "near" works:** the AI only gives a place *name*. The backend asks Google Places for it, restricted to `MAPS_SEARCH_BOUNDS` (Paraguay). Places bigger than 1.5 km across (lakes, parks, neighborhoods, cities) are measured to the edge of their bounding box. Smaller ones (a mall, a school) are measured to their center point. Results are sorted by distance.
- **Limits right now:**
  - A place without a name ("any lake") comes back in `unresolved` with no results, instead of silently ignoring the request. That case is step 3: pre-computed OpenStreetMap distances.
  - A bounding box is only an approximation of a lake's real shoreline.
  - Price filters only match listings priced in the requested currency.
- Both endpoints need the `X-API-Key` panel key (when `PANEL_API_KEY` is set). Search stays panel-only until rate limiting exists, because every `near` query is a paid Google call.

## Folder layout

```text
src/app/
├── main.py              FastAPI app: creates the app and includes the routers
├── core/
│   ├── config.py        all env vars (Settings); the only place connection strings live
│   └── db.py            async SQLAlchemy engine + SessionLocal (Postgres)
├── models/              SQLAlchemy tables, one file per area
│   ├── base.py          Base, naming convention, Id/Timestamp/Tenant mixins, one_of() CHECK helper
│   ├── agency.py        Tenant, Office, Agent, AgentAvailability, AgentTimeOff
│   ├── properties.py    Property, PropertyMedia, PropertyStatusHistory, PropertyPriceHistory
│   ├── leads.py         Lead, LeadSearchCriteria, LeadPreference, PropertyInterest
│   ├── visits.py        Visit, VisitStatusHistory, Offer
│   └── messaging.py     InboundMessage, OutboundMessage, ChannelStatusEvent, Handoff, IdempotencyKey, OutboxEvent
├── ai/
│   ├── schemas.py       Understanding: the form the AI fills in (no reply field); WrittenReply
│   ├── providers.py     Claude / Groq: one call = one JSON form of a given schema
│   ├── vision.py        describes client photos that are not ours (similar listings are then searched by code)
│   └── prompts/         understand.md, write.md
├── dialogue/            one client turn: understanding.py → policy.py (+ facts.py SQL) → replies.py + writer.py;
│                        cards.py: each result as its own message (photos + card, a map pin)
├── api/
│   ├── v1/              REST routers: properties, leads, visits, agents, public/*, admin/*
│   └── webhooks/        telegram.py, whatsapp.py: validate, dedupe, buffer, enqueue (no LLM calls here)
├── channels/            telegram.py (polling, albums, venues), whatsapp.py (Cloud API messages, not connected yet)
├── services/            business rules: property search/matching, visit scheduling, lead assignment
├── repositories/        DB queries used by services
└── workers/             conversation worker, outbox publisher, outbound dispatcher, reminders
migrations/              Alembic (001_initial_schema.py generated from models/)
tests/
```

Dependency direction: `api / webhooks / workers → services → dialogue → models`. The AI only fills in forms; the code decides, queries and writes to the DB.

## Data model

```mermaid
erDiagram
    Tenant ||--o{ Office : has
    Tenant ||--o{ Agent : employs
    Office ||--o{ Agent : ""
    Agent ||--o{ AgentAvailability : "weekly slots"
    Agent ||--o{ AgentTimeOff : ""
    Agent ||--o{ Property : lists
    Property ||--o{ PropertyMedia : photos
    Project ||--o{ PropertyMedia : "building photos"
    Property ||--o{ PropertyStatusHistory : ""
    Property ||--o{ PropertyPriceHistory : ""
    Agent ||--o{ Lead : "assigned"
    Lead ||--o{ LeadSearchCriteria : "looking for"
    Lead ||--o{ LeadPreference : "memory"
    Lead ||--o{ PropertyInterest : ""
    Property ||--o{ PropertyInterest : ""
    Lead ||--o{ Visit : books
    Property ||--o{ Visit : ""
    Agent ||--o{ Visit : attends
    Visit ||--o{ VisitStatusHistory : ""
    Lead ||--o{ Offer : ""
    Property ||--o{ Offer : ""
    Lead ||--o{ Handoff : "to human"
    Lead ||--o{ InboundMessage : ""
```

How it maps from the ice cream backend:

| Ice cream (`ultra`) | Real estate | Notes |
|---|---|---|
| Tenant | Tenant | the agency |
| Branch | Office | |
| — | Agent (+ availability / time off) | new: humans who show properties |
| Product + BranchProduct | Property | status replaces stock: `disponible → reservada → vendida/alquilada` |
| ProductMedia | PropertyMedia | MinIO, plus `floor_plan`, `tour_360` |
| Customer | Lead | adds `stage` (sales funnel), `intent`, `assigned_agent_id` |
| CustomerPreference | LeadPreference | same memory-extraction idea |
| Redis cart | LeadSearchCriteria | stored in Postgres: it drives matching and new-listing alerts |
| — | PropertyInterest | what was shown and what was discarded; never re-suggest a discarded one |
| Order | Visit | the "conversion" the chat is trying to produce |
| OrderStatusHistory | VisitStatusHistory | |
| — | Offer | created only by humans from the panel |
| EscalationRecord | Handoff | the AI hands over to a human agent |
| Inbound/Outbound/Outbox/Idempotency | same | copied almost unchanged |

Rules already enforced by the database:
- Allowed values for status, operation, type, currency, stage and so on (CHECK constraints via `one_of()`).
- `reference_code`, `slug`, lead `phone` and lead `telegram_user_id` are unique per tenant.
- An agent can't have two visits starting at the same moment (`UniqueConstraint(agent_id, starts_at)`). This only catches identical start times. Overlapping visits must be checked in `services/`, or later with a Postgres exclusion constraint (`btree_gist`).
- `version` columns on `Property`, `Lead` and `Visit` support optimistic concurrency (409 on mismatch), as in `ultra`.

Money is stored as integer `BigInteger` values plus a `currency` (`USD` or `PYG`). There are no decimals, and a price in guaraníes can exceed the 32-bit range.

## Where each piece of data lives

| Store | Holds |
|---|---|
| Postgres | everything in `models/` (the source of truth) |
| Redis (`inmo:` prefix) | conversation buffer + debounce, job queue, outbound queue, rate limits, webhook dedup, short chat history |
| MinIO | property photos, floor plans, documents |

## Next steps

1. `channels/` + `api/webhooks/`: copy from `ultra` (`adapters.py`, `channels.py`, `security.py`, the webhook handlers)
2. `workers/`: copy `worker.py`, `jobs.py`, `redis_state.py`, `outbox.py`, `outbound.py`
3. Generic places ("any lake/school"): load OpenStreetMap water/amenity shapes into PostGIS and store each property's distance to them
4. `services/scheduling.py`: free slots = `AgentAvailability − AgentTimeOff − existing Visits`
5. `ai/`: provider factory + CrewAI provider returning `AgentDecision`, plus the prompt
6. `api/v1/`: panel CRUD for properties, leads and visits, and the public listing endpoints for the website
