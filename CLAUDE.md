# Reglas del proyecto

Estas reglas se cumplen siempre, en cada cambio. Si un cambio necesita romper una, primero se discute; no se rompe
"por esta vez". El README explica cómo funciona cada parte; acá está lo que no se negocia.

## 1. La IA no decide: decide el código

- **La IA solo llena formularios.** Lee el mensaje del cliente y completa `Understanding` (`ai/schemas.py`): intención,
  filtros, qué propiedad, día y hora. El formulario **no tiene campo para responder**, y nunca se le agrega uno.
- **Lo obvio lo lee el código**, sin IA: "hola", "sí", "2", "PROP 002", "quiero ver el catálogo" (`dialogue/understanding.py`).
  Si un mensaje común se lee mal seguido, se agrega su lectura al código; no se resuelve solo con el prompt.
- **Qué hacer lo decide `dialogue/policy.py`**: reglas fijas, una por intención. La IA no elige consultas, propiedades,
  orden, ni cuándo pasar con un asesor.
- **La IA propone, el código comprueba.** Notas del cliente, veredictos del juez y matches se guardan solo con prueba:
  la cita está en un mensaje del cliente, la señal existe, el dato está en la propiedad. Lo que no se prueba, se descarta.
- **La IA nunca ve precios** para decidir. "Más barato", "más grande", "puedo estirar un poco" los calcula el código
  sobre lo que se le mostró al cliente.

## 2. Nada de memoria: cada dato sale de la base, en el momento

- Precios, disponibilidad, unidades, horarios y conteos salen de SQL en ese turno (`dialogue/facts.py`).
- `DialogueState` guarda solo referencias (códigos, posiciones, qué se preguntó). **Nunca** precios ni datos de una
  propiedad: se vuelven a leer en cada turno.
- "Encontré 13 opciones" es un `COUNT`, no el largo de la página.
- Postgres es la fuente de verdad. Redis es solo para lo pasajero (cola, buffer, historial corto).

## 3. La respuesta es una plantilla llena con datos

- Cada respuesta sale de `dialogue/replies.py` (y `replies_pt.py`) con los datos de la base.
- La IA puede reformularla (`REPLY_REWORDING=true`), pero `writer.problems()` la revisa: un código, número, enlace,
  promesa ("dame un segundo"), disculpa, estado ("ya se vendió", "otros clientes"), monto en letras o propiedad faltante
  que no estén en los datos → se manda la plantilla.
- Nunca se reformulan: listas de horarios, fotos, tarjetas de resultados y notas que el cliente tiene que leer.
- Si en vivo aparece un invento nuevo de la IA, se agrega su chequeo al código (`NOT_ON_ITS_OWN`), no solo al prompt.
- Lo que los datos no contestan ("¿tiene título?") no se inventa: se dice que no está el dato y se ofrece un asesor.

## 4. Español y portugués, siempre los dos

- Todo texto al cliente existe en español paraguayo y en portugués de Brasil, con el mismo nombre y los mismos
  `{huecos}`. `tests/test_language.py` falla si falta uno.
- El formulario de la IA se llena siempre con los valores en español.
- Los asesores leen siempre en español.

## 5. Privacidad y datos del cliente

- **El repo es público.** Nunca se suben: `.env`, `secrets/`, `backups/`, `OficialData/`, `data/`, las fotos
  `src/app/web/photos/PROP-*`, chats ni teléfonos reales. Las claves van solo en `.env`.
- Precios, planes de pago y notas de agentes **nunca** salen al catálogo público. Las notas de agentes nunca llegan al bot.
- La ubicación exacta no se publica si la agencia no muestra la dirección.
- Datos sensibles (salud, religión…) nunca se anotan, ni en la nota ni en su cita.
- Una respuesta del asesor con número de tarjeta, contraseña o cuenta nunca se guarda.
- "Clientes como vos" muestra solo conteos: nunca el nombre ni el chat de otro cliente.
- No se le escribe a un cliente por nuestra cuenta sin su permiso (`marketing_consent`). "No me escriban más" lo corta
  en cualquier momento. Dos mensajes sin respuesta seguidos y se lo deja tranquilo.

## 6. Dinero

- Montos en enteros (`BigInteger`) más su `currency` (`USD`, `PYG`). Sin decimales ni `float`.
- Los precios se copian tal cual, nunca se escriben en letras.

## 7. Base de datos y código

- Todo cambio de modelo lleva su migración de Alembic numerada (`migrations/versions/NNN_nombre.py`).
- Valores permitidos con `CHECK` (`one_of()`); `version` en `Property`, `Lead` y `Visit` (409 si no coincide).
- Dirección de dependencias: `api / webhooks / workers → services → dialogue → models`. Los webhooks no llaman a la IA.
- Toda la configuración está en `core/config.py` (`Settings`), leída del `.env`.
- El panel (`src/app/web/admin/`) y la API aplican las mismas reglas: lo que el panel no deja hacer, la API tampoco
  (por ejemplo, "en pozo" solo en venta). La validación vive en el backend, no solo en el JavaScript.
- Cada llamada a la IA queda en `ai_usage`; el trabajo de fondo se frena al llegar a `RECOMMENDER_DAILY_BUDGET_USD`.
- Mismo turno en Telegram y WhatsApp: los resultados no usan botones, el cliente contesta con el número o el nombre.

## 8. Antes de dar un cambio por terminado

- `uv run pytest -q` pasa (usa la base `realestate_test`).
- Cambiaste un prompt o una regla del bot → `PYTHONPATH=src uv run python scripts/scenarios.py`.
- Cambiaste el juez → `scripts/judge_exam.py`. El lector de listas de precios → `scripts/brochure_eval.py`.
  El tomador de notas → `scripts/profile_scenarios.py`.
- El README se actualiza cuando cambia cómo se comporta algo.
- `ruff`, líneas de hasta 120 caracteres.
