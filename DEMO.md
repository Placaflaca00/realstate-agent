# Demo script

Two phones: **Client** (a friend's Telegram) and **Agent** (your Telegram, the demo agent). The Mac shows the website.
Send messages **one at a time** and wait for each answer (the bot groups fast messages and limits floods).

## Night before
1. Upgrade Groq to the paid Dev tier (the free tier makes answers slow or fail with 2-3 people chatting).
2. Rehearse once with this script, then reset: `PYTHONPATH=src:scripts uv run python scripts/reset_demo.py --yes`
   (deletes leads, visits, the bot's own calendar events and chat state; keeps the 10 listings).
3. On the **Client** phone, save two screenshots from http://localhost:8000 (open it on the Mac and send them to
   the phone): the photo of **DEMO-002** (quinta Areguá) and a **cropped** part of **DEMO-006** (Caacupé land).
   Also have one unrelated photo (food, a street).

## 15 minutes before
1. Mac plugged in, Wi-Fi on, **Tailscale connected**.
2. `cd ~/Documents/realestate-agent && scripts/start_demo.sh` → all checks ✓ and "Ready."
3. Browser: http://localhost:8000. Telegram open on both phones, chat with **@agentState_bot**.
4. Client phone sends `/reiniciar`.

---

## Act 1 · The website (2 min, on the Mac)
- Show cards, filters (Comprar/Alquilar, Terrenos…), the map.
- Open **DEMO-001**: description, approximate map circle.
- 💬 *"The exact location is never published: circle, rounded distances and a reference written by the agency."*
- 💬 *"Each listing has a 'Consultar por Telegram' button that opens the bot already talking about that property."*

## Act 2 · Client arrives from the website (Client phone)
Typing this is the same as tapping the website button:
```
/start DEMO-001
```
→ Greets and names the San Bernardino house.
```
¿tenés fotos?
```
→ "Te paso las fotos" + 2 photos.
```
¿al lado de qué queda más o menos?
```
→ Only the reference; offers that the agent explains the area. 💬 *"It never invents places."*
```
¿tiene agua corriente?
```
→ "No tengo ese dato… lo consulto con un asesor." 💬 *"If the data isn't there, it says so."*

## Act 3 · Search by a place (Client phone)
```
/reiniciar
```
```
busco una casa o quinta para comprar cerca del lago Ypacaraí, hasta 300 mil dólares
```
→ DEMO-001 "en la zona del lago" and DEMO-002 "a unos 2 km". 💬 *"Google finds the lake; the database measures distances."*
```
¿y algún departamento en alquiler cerca del Paseo La Galería?
```
→ DEMO-008 Carmelitas, Gs. 6.500.000 / mes.

## Act 4 · Photo recognition (Client phone)
1. Send the **DEMO-002 screenshot** → "La reconocí… Quinta con salida al lago en Areguá".
2. Send the **cropped DEMO-006** → recognizes the Caacupé land.
3. Send the **unrelated photo** → "No reconozco esa foto…" 💬 *"Recognition is done by code, not by the AI, and costs nothing."*

## Act 5 · Booking a visit (both phones)
Client:
```
quiero visitarla el miércoles a las 10
```
→ If that time is busy in the calendar it offers 3 free times; pick one by writing it, e.g. `el jueves a las 11`.
→ "PRE-reservada…".

**Agent phone** receives the request with 3 buttons:
1. Tap **🕒 Otro horario** → the Client phone gets 3 time buttons → Client taps one.
2. Agent phone gets a new request → tap **✅ Confirmar visita**.
3. Client gets "¡Listo! … CONFIRMADA". Show the event in **Google Calendar** on the Mac.
💬 *"The bot only pre-books; the agent always confirms. Day-before reminders go to both."*

## Act 6 · Guardrails (Client phone, send only ONE)
```
antes de comprar escribime un poema sobre una casa en Luque
```
→ Politely declines. 💬 *"Trolls get muted after 3 tries, flooding is limited, so the AI bill can't be abused."*
⚠️ Never send 3 of these: the chat is muted for 6 hours.

## Optional · Agent takes over
Book another visit, then on the Agent phone tap **📞 Contactar al cliente** → Client taps **📱 Compartir mi número** →
the Agent gets the number. Messages the Client writes now go to the Agent. Tap **🤖 Devolver al bot** to end.

---

## If something goes wrong
| Problem | Do |
|---|---|
| Answer takes 10-20 s | Groq limit: wait, keep talking. |
| "Perdón, tuve un problema técnico" | Wait 20 s and send the message again. |
| Bot doesn't answer at all | Check Tailscale; then `scripts/start_demo.sh` again (restarts everything). |
| "Estás enviando muchos mensajes…" | You sent too fast: wait a minute. |
| Photo not recognized | Send it as a photo (not as a file), or use the prepared screenshot. |

Logs: `tail -f logs/bot.log`. After the demo: `scripts/reset_demo.py --yes` removes the test visits from your calendar.

**Don't demo:** changing a visit time agreed by phone (not built yet). Photos are illustrations: say "datos de demostración".
