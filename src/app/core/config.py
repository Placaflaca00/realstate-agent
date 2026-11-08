from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")
    app_env: str = "development"
    app_name: str = "realestate-agent"
    database_url: str = "sqlite+aiosqlite:///./realestate.db"
    redis_url: str = "redis://localhost:6379/0"
    redis_prefix: str = "inmo"
    default_tenant_slug: str = "demo"
    panel_api_key: str = ""
    public_allowed_origins: str = ""
    public_rate_limit: int = 120

    telegram_bot_token: str = ""
    telegram_bot_username: str = "agentState_bot"
    # From my.telegram.org (API development tools): the same bot downloads files over the Bot API's 20 MB through
    # Telegram's own protocol (channels/telegram_files.py). Empty: heavier PDFs reach the advisor unread.
    telegram_api_id: str = ""
    telegram_api_hash: str = ""
    telegram_session: str = "data/telegram_mtproto"  # its login, kept so the bot does not log in each time
    document_max_mb: int = 100  # a heavier PDF is not downloaded (WhatsApp's own limit is 100 MB too)
    agency_name: str = "Inmobiliaria Demo"
    agency_faq_file: str = "agency_faq.json"  # the agency's own answers to frequent questions (relative to the repo)
    public_website_url: str = "http://localhost:8000"  # clients get it in the first message: must open from a phone
    # The advisor the bot writes for: a new client's first message is signed by them, and owners offer their
    # properties to them. Empty: the agency signs and the bot says "un asesor".
    advisor_name: str = ""        # "María Cecilia Calcena"
    advisor_title: str = ""       # "Real Estate Advisor"
    advisor_short_name: str = ""  # "Cecilia": how the bot names them to clients

    # Guardrails: limits checked before any AI call, so abuse costs nothing.
    guard_max_message_chars: int = 800
    guard_turns_per_minute: int = 6
    guard_turns_per_day: int = 60
    guard_off_topic_strikes: int = 3
    guard_mute_seconds: int = 6 * 3600
    guard_global_turns_per_day: int = 2000
    guard_images_per_day: int = 10
    guard_documents_per_day: int = 8  # PDFs (brochures, price lists): each one is read once by the AI
    whatsapp_phone_number_id: str = ""
    whatsapp_access_token: str = ""
    whatsapp_verify_token: str = ""
    whatsapp_app_secret: str = ""

    llm_provider: str = "fallback"
    llm_model: str = "openai/gpt-oss-120b"
    groq_api_key: str = ""
    groq_base_url: str = "https://api.groq.com/openai/v1"
    # Groq rate limits are per model, so a smaller model can answer while the main one is over its tokens-per-minute.
    llm_fallback_model: str = "openai/gpt-oss-20b"
    llm_temperature: float = 0.3
    llm_reasoning_effort: str = "low"  # gpt-oss models: low | medium | high; empty for models without it

    # LLM_PROVIDER=anthropic: Haiku runs the chat, Sonnet only describes client photos that match no listing.
    # Without ANTHROPIC_API_KEY the bot keeps using Groq.
    anthropic_api_key: str = ""
    anthropic_base_url: str = "https://api.anthropic.com"
    anthropic_model: str = "claude-haiku-5-5"
    anthropic_vision_model: str = "claude-sonnet-5-5"
    anthropic_max_tokens: int = 2048
    # Empty = model default. Measured with Haiku 5.5: with thinking "disabled" it often answered outside the JSON
    # format and skipped searches; with its default thinking it followed the rules (≈300 thinking tokens per turn).
    anthropic_chat_thinking: str = ""
    # Captaciones, brochure mode: the model that reads a PDF someone sends (is it a brochure, a price list or something
    # else, and which project). ~USD 0.001 a PDF with Haiku: the code sends it the text and small page images.
    document_model: str = "claude-haiku-5-5"
    project_careful_model: str = "claude-sonnet-5-5"  # re-reads only the part of a price list whose check failed
    # Step 2: the whole project is read when its PDFs are complete, and the sender is asked what is missing before
    # the advisor gets it (services/project_draft.py). Off: the advisor gets the PDFs as they come (step 1).
    project_drafts: bool = True
    draft_wait_hours: int = 24  # a sender silent this long: the advisor gets the project with what is missing
    draft_daily_usd: float = 1.0  # what reading projects may cost a day; over it, projects go as they came
    # Where the PDFs kept for the advisor are stored (relative to the project). Private: the panel serves them with its
    # key; never under src/app/web, which is public.
    documents_dir: str = "data/documents"
    # Files of decided offers are not kept forever (services/seller_offers.py, `forget_old_files`): a declined offer's
    # PDFs and the photos taken out of them go after `declined_files_days` (they stay in the advisor's Telegram); an
    # accepted project's photos, copied into its listings when it was loaded, after `loaded_photos_days`. Its PDFs
    # stay: they are its brochure.
    declined_files_days: int = 30
    loaded_photos_days: int = 7

    # Embeddings for the recommender (RECOMMENDER.md): listing texts and, later, client tastes become vectors in
    # pgvector. Provider: voyage (hosted, VOYAGE_API_KEY) | local (a sentence-transformers model on our server, extra
    # "embeddings-local") | hashing (word counts, no AI: tests and offline) | empty = off.
    embedding_provider: str = ""
    embedding_model: str = ""  # e.g. voyage-4, Qwen/Qwen3-Embedding-0.6B
    embedding_dimensions: int = 1024
    voyage_api_key: str = ""
    voyage_base_url: str = "https://api.voyageai.com/v1"
    # The recommender worker describes each new listing photo once with the vision model (Sonnet), so tastes like
    # "luminoso" or "vista al río" can be matched against what the photos show.
    describe_listing_photos: bool = True
    recommender_every_seconds: int = 60
    # A local embedding model leaves memory after this many seconds without work (loading it again takes seconds).
    embedding_idle_release_seconds: int = 600
    # The note taker (RECOMMENDER.md, phase 1): after a chat ends, the most detailed model reads it and updates the
    # client's taste notes. A chat is over after `profile_quiet_minutes` without a client message; a long one is also
    # read every `profile_max_unprocessed` client messages. Needs ANTHROPIC_API_KEY.
    profile_model: str = "claude-opus-5-5"
    profile_effort: str = "high"  # low | medium | high | xhigh | max
    profile_quiet_minutes: int = 45
    profile_max_unprocessed: int = 40
    profile_leads_per_run: int = 5
    # Matches (RECOMMENDER.md, phase 2). Score = taste − dislike + behaviour + price fit + place fit, with these
    # hand-set weights (phase 5 learns them from outcomes). Similarities are rescaled so that `match_sim_floor` counts 0
    # and `match_sim_ceiling` counts 1. Measured with Qwen3-Embedding-0.6B on scripts/embedding_eval.json (28/10/2026):
    # a taste and an unrelated listing score 0.40 (median), a matching one 0.49 (median) to 0.59 (p90).
    match_weight_taste: float = 0.40
    match_weight_dislike: float = 0.25
    match_weight_behaviour: float = 0.15
    match_weight_price: float = 0.10
    match_weight_place: float = 0.10
    match_sim_floor: float = 0.40
    match_sim_ceiling: float = 0.60
    match_budget_margin: float = 0.15  # listings up to 15% over the budget are still candidates
    # The AI judge: only the best few pairs, one listing per call, cached while profile and listing stay the same.
    judge_model: str = "claude-opus-5-5"
    judge_effort: str = "high"
    judge_per_client: int = 5
    judge_per_listing: int = 20
    judge_per_run: int = 20
    judge_min_score: int = 70  # judged at or above: suggested; below: weak
    # Messages to quiet clients (phase 3): the rules are set per agency in the panel (outreach_settings). The worker looks
    # for quiet clients this often; what an agent approves is sent within a minute.
    outreach_scan_minutes: int = 60
    # Phase 4 (measure and learn). Daily budget for the background AI work (photo descriptions, note taker, judge):
    # over it, that work pauses until tomorrow and the agent is told. 0 = no limit. The chat is never paused.
    recommender_daily_budget_usd: float = 10.0
    # Judgments between these local hours go through the Batch API (half price, back within hours) instead of one by one.
    judge_batch_start_hour: int = 0
    judge_batch_end_hour: int = 6
    # The night reviewer of chats (services/turn_review.py): a cheap model reviews each client turn of the last
    # `review_days` once, in the same night hours and through the Batch API. Empty model = off.
    review_model: str = "claude-haiku-5-5"
    review_days: int = 3
    # Share of messages that offer the second-best listing instead of the best, to learn whether the ranking is right.
    outreach_explore: float = 0.10
    # Labeled cases the judge is shown as the agency's own criteria (the agents' 👍/👎 with their reasons).
    judge_examples: int = 4
    # Phase 5 (learn). "Clients like you": a client's nearest clients by taste (the average of their positive notes'
    # vectors minus the agency's average), and what those clients did with each listing. Counted only when at least
    # `crowd_min_support` of them reacted to it, and from 10 clients with notes. The similarity bar is provisional: four
    # very different test clients scored −0.60 … 0.05; measure it again with the pilot's clients.
    # `match_weight_crowd` and `match_weight_style` join the hand-set score.
    crowd_neighbours: int = 20
    crowd_min_similarity: float = 0.30
    crowd_min_support: int = 2
    match_weight_crowd: float = 0.10
    # Photos as vectors (an image model, extra "embeddings-local"): how much a listing's photos look like the photos of
    # listings the client engaged with. Empty provider = off.
    image_embedding_provider: str = ""  # local | empty
    image_embedding_model: str = ""  # default google/siglip2-base-patch16-256 (chosen by measurement, see ai/image_embeddings.py)
    match_weight_style: float = 0.10
    # Measured with SigLIP 2 on the test listings' real photos (28/10/2026): two different houses resemble each other
    # 0.75 (median; p90 0.81), two halves of the same house's photos 0.88 (median). So 0.75 counts 0 and 0.88 counts 1.
    style_sim_floor: float = 0.75
    style_sim_ceiling: float = 0.88
    # The trained ranker: learns from the decision log to order candidates instead of the hand-set weights. It is
    # retrained daily (or after `ranker_retrain_labels` new labels) and only replaces the hand weights when, on the
    # newest cases it did not learn from, it orders the agents' 👍/👎 and the clients' answers clearly better
    # (`ranker_min_gain` in AUC) on at least `ranker_min_test` of them. Until then it runs in the shadow, scored and
    # measured but not used. The judge's own verdicts also teach it, at `ranker_judge_weight` of a human label.
    ranker_enabled: bool = True
    ranker_min_rows: int = 40
    ranker_min_test: int = 30
    ranker_min_class: int = 8
    ranker_min_gain: float = 0.03
    ranker_judge_weight: float = 0.3
    ranker_retrain_labels: int = 10
    ranker_retrain_hours: int = 24

    # Voice messages are transcribed on our own server with Whisper (faster-whisper); no audio leaves the machine.
    whisper_model: str = "small"  # tiny | base | small | medium | large-v3-turbo (bigger = better and slower)
    whisper_compute_type: str = "int8"
    audio_max_seconds: int = 120
    guard_audios_per_day: int = 20

    # A client writing again after this many hours starts a fresh chat; what we know about them is kept.
    new_session_after_hours: float = 6
    # After this many searches in a row without what the client asked for, the bot offers an agent.
    searches_before_offering_agent: int = 2
    # Guaraníes per dollar, to compare a budget in one currency with listings priced in the other ("casa hasta 900
    # millones" against houses in USD). 0 = do not convert: the bot asks for the budget in the listings' currency.
    usd_to_pyg: float = 0
    # Reais per dollar, set by the agency: a Brazilian client's budget in reais ("até 500 mil reais") is searched in
    # dollars at this rate, and the reply says the conversion. 0 = the bot asks for the budget in dollars.
    usd_to_brl: float = 0

    # Replies come from templates filled with database facts. True: the AI rewords them to sound natural (checked;
    # if it changes a fact the template is sent). False: templates only (no AI call to write replies).
    reply_rewording: bool = True

    message_debounce_seconds: float = 2.5
    conversation_history_messages: int = 12
    tenant_timezone: str = "America/Asuncion"

    google_maps_api_key: str = ""
    maps_region_code: str = "PY"
    maps_language: str = "es"
    maps_search_bounds: str = "-27.61,-62.65,-19.29,-54.26"

    minio_endpoint: str = "minio:9000"
    minio_access_key: str = "minioadmin"
    minio_secret_key: str = "minioadminsecret"
    minio_bucket: str = "realestate-media"
    minio_secure: bool = False
    minio_public_base_url: str = "http://localhost/media"
    minio_max_upload_bytes: int = 20 * 1024 * 1024

    visit_default_minutes: int = 45
    # Google Calendar via a service account; each agent shares their calendar with its email.
    google_calendar_credentials_file: str = ""
    google_calendar_id: str = ""  # calendar of the demo agent (usually their Gmail address)
    demo_agent_telegram_id: str = ""  # Telegram user id of the demo agent; visit confirmations are sent there
    visit_start_hour: int = 9
    visit_end_hour: int = 18
    visit_weekdays: str = "0,1,2,3,4,5"  # Monday=0 ... Saturday=5
    visit_min_notice_hours: int = 3
    lead_conversation_ttl_seconds: int = 60 * 60 * 24


settings = Settings()
