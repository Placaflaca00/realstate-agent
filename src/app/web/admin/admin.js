// Admin panel: listings (create/edit with map and photos, status buttons) and the clients the bot created.
const API = "/api/v1/admin";
const STATUS_LABELS = {
  disponible: "Disponible", reservada: "Reservada", vendida: "Vendida", alquilada: "Alquilada",
  borrador: "Borrador", retirada: "Retirada",
};
const STAGE_LABELS = {
  nuevo: "Nuevo", contactado: "Contactado", calificado: "Calificado", visita_agendada: "Visita agendada",
  negociando: "Negociando", ganado: "Ganado", perdido: "Perdido",
};
const CATEGORY_LABELS = {
  imprescindible: "Imprescindible", importante: "Importante", le_gusta: "Le gusta", no_le_gusta: "No le gusta",
  excluyente: "Descarta", contexto: "Contexto",
};
const ORIGIN_LABELS = { dijo: "lo dijo", deducido: "deducido", asesor: "asesor" };
const SIGNAL_LABELS = {
  mostrada: "la vio en una lista", detalle: "pidió detalles", fotos: "pidió fotos", pregunta: "preguntó",
  parecidas: "pidió otras parecidas", visita: "pidió visita", descartada: "la descartó", web: "la abrió en la web",
  foto_cliente: "mandó una foto de ella",
};
const CONSENT_LABELS = {
  opted_in: "Aceptó que le escribamos con propiedades", opted_out: "No quiere que le escribamos",
  unknown: "Todavía no se le preguntó si le podemos escribir",
};
const MATCH_LABELS = { suggested: "sugerida", weak: "le falta algo", rejected: "descartada por la IA", candidate: "sin evaluar" };
const VERDICT_MARKS = { si: "✓", no: "✗", no_se: "?" };
const KIND_LABELS = { bajo_precio: "Bajó el precio", parecida: "Nueva para su gusto", recordatorio: "Recordatorio" };
const OPPORTUNITY_STATUS = {
  pending: "Esperando que lo envíes", queued: "En cola: sale en menos de un minuto", failed: "No se pudo enviar",
  sent: "Enviado", dismissed: "Descartado", expired: "Ya no corresponde",
};
const OUTCOME_LABELS = {
  respondio: "Respondió", pidio_fotos: "Pidió las fotos", pidio_visita: "Pidió una visita", baja: "Pidió que no le escribamos",
  sin_respuesta: "No respondió", bloqueado: "Bloqueó el bot",
};
const UNIT_LABELS = { disponible: "Disponible", reservada: "Reservada", vendida: "Vendida" };
const UNIT_PLURAL = { disponible: "disponibles", reservada: "reservadas", vendida: "vendidas" };
const $ = (id) => document.getElementById(id);
const esc = (value) => String(value ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

let editing = null;   // property being edited (null = new)
let projects = [];    // projects sold by units, for the editor's select and the projects dialog
let map = null;
let marker = null;

// ---------- API ----------
function panelKey() {
  try { return localStorage.getItem("panel_key") || ""; } catch { return ""; }
}

async function api(path, options = {}) {
  const headers = { "X-API-Key": panelKey(), ...(options.headers || {}) };
  if (options.json !== undefined) {
    headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(options.json);
  }
  const response = await fetch(API + path, { ...options, headers });
  if (response.status === 204) return null;
  const body = await response.json().catch(() => ({}));
  if (!response.ok) {
    if (response.status === 401) throw new Error("Clave del panel incorrecta. Escribila arriba a la derecha.");
    const detail = Array.isArray(body.detail) ? body.detail.map((d) => `${d.loc.at(-1)}: ${d.msg}`).join("; ") : null;
    throw new Error(body.message || detail || `Error ${response.status}`);
  }
  return body;
}

function notify(message, isError = false) {
  const box = $("notice");
  box.textContent = message;
  box.className = isError ? "notice error" : "notice";
  box.hidden = !message;
  if (message && !isError) setTimeout(() => { if (box.textContent === message) box.hidden = true; }, 4000);
}

async function run(task) {
  try { await task(); } catch (error) { notify(error.message, true); }
}

function money(price, currency) {
  const n = Number(price).toLocaleString("es-PY");
  return currency === "PYG" ? `Gs. ${n}` : `USD ${n}`;
}

// ---------- Properties ----------
async function loadProperties() {
  const params = new URLSearchParams();
  if ($("status-filter").value) params.set("status", $("status-filter").value);
  if ($("property-search").value.trim()) params.set("q", $("property-search").value.trim());
  const [items] = await Promise.all([api(`/properties?${params}`), loadProjects()]);
  const list = $("property-list");
  if (!items.length) {
    list.innerHTML = `<p class="hint">No hay propiedades con ese filtro.</p>`;
    return;
  }
  list.innerHTML = items.map((p) => `
    <article class="item" data-id="${esc(p.id)}">
      ${p.cover ? `<img src="${esc(p.cover)}" alt="">` : `<div class="no-photo">Sin fotos</div>`}
      <div>
        <h3>${esc(p.code)} · ${esc(p.title)} <span class="badge ${esc(p.status)}">${esc(STATUS_LABELS[p.status] || p.status)}</span></h3>
        <p class="meta">${p.project ? `<span class="pill info">${esc(p.project)}</span> ` : ""}${esc(listingPrice(p))}
          ${p.units_total ? ` · <strong>${p.units_available} de ${p.units_total}</strong> unidades disponibles` : ""}
          · ${esc(p.city)}${p.neighborhood ? ", " + esc(p.neighborhood) : ""}
          ${p.stage === "en_pozo" ? ` · <strong>En pozo</strong>${p.delivery_date ? `, entrega ${esc(p.delivery_date.slice(5, 7))}/${esc(p.delivery_date.slice(0, 4))}` : ""}` : ""}
          ${p.has_location ? "" : ` · <span class="warn">sin ubicación en el mapa</span>`}
          ${p.photos_reviewed === false ? ` · <span class="warn">fotos sin revisar</span>` : ""}
          ${p.buyer ? ` · Cliente: <strong>${esc(p.buyer.name || p.buyer.phone || "sin nombre")}</strong>` : ""}</p>
        <div class="actions">
          <button class="btn small" data-act="edit">Editar</button>
          ${statusButtons(p)}
          <button class="btn small danger" data-act="delete">Borrar</button>
        </div>
      </div>
    </article>`).join("");
  list.querySelectorAll(".item").forEach((row) => {
    const item = items.find((p) => p.id === row.dataset.id);
    row.querySelectorAll("button").forEach((button) => button.addEventListener("click", () => run(() => onAction(item, button.dataset.act))));
  });
}

// A typology sold by units shows its cheapest unit for sale ("desde"); with none left there is no price to show.
function listingPrice(p) {
  if (!p.units_total) return money(p.price, p.currency);
  return p.units_available ? `desde ${money(p.price, p.currency)}` : "sin unidades a la venta";
}

function statusButtons(p) {
  if (p.units_total) {  // its status follows its units (marked one by one in the editor); only hiding it is by hand
    return ["retirada", "borrador"].includes(p.status) ? `<button class="btn small" data-act="status:disponible">Publicar</button>`
      : `<button class="btn small" data-act="status:retirada">Retirar</button>`;
  }
  const closing = p.operation === "venta" ? ["vendida", "Vendida…"] : ["alquilada", "Alquilada…"];
  const options = [["disponible", "Disponible"], ["reservada", "Reservada (seña)"], closing, ["retirada", "Retirar"]];
  return options.filter(([status]) => status !== p.status)
    .map(([status, label]) => `<button class="btn small" data-act="status:${status}">${label}</button>`).join("");
}

async function onAction(item, action) {
  if (action === "edit") return openEditor(await api(`/properties/${item.id}`));
  if (action === "delete") {
    if (!window.confirm(`¿Borrar ${item.code} para siempre? Si ya tuvo visitas o consultas, mejor retirala.`)) return;
    await api(`/properties/${item.id}?version=${item.version}`, { method: "DELETE" });
    notify(`${item.code} borrada.`);
    return loadProperties();
  }
  const status = action.replace("status:", "");
  if (status === "vendida" || status === "alquilada") return chooseBuyer(item, status);
  await setStatus(item, status, null);
}

async function setStatus(item, status, buyerId) {
  await api(`/properties/${item.id}/status`, { method: "POST", json: { status, version: item.version, buyer_lead_id: buyerId } });
  const tail = status === "disponible" ? "El bot y la web la ofrecen." : "El bot y la web ya no la ofrecen.";
  notify(`${item.code}: ${STATUS_LABELS[status]}. ${tail}`);
  await loadProperties();
}

// ---------- Buyer picker ----------
let buyerContext = null;

async function chooseBuyer(item, status) {
  buyerContext = { item, status };
  $("buyer-title").textContent = `${item.code}: ¿quién la ${status === "vendida" ? "compró" : "alquiló"}?`;
  $("buyer-search").value = "";
  await renderBuyers();
  $("buyer-dialog").showModal();
}

async function renderBuyers() {
  const q = $("buyer-search").value.trim();
  const leads = await api(`/leads${q ? `?q=${encodeURIComponent(q)}` : ""}`);
  const box = $("buyer-options");
  box.innerHTML = leads.length ? leads.map((l) => `
    <button type="button" class="btn" data-id="${esc(l.id)}">
      <strong>${esc(l.name || "Sin nombre")}</strong> · ${esc(l.phone || l.channel)} · ${esc(STAGE_LABELS[l.stage] || l.stage)}
      ${l.visits ? ` · ${l.visits} visita(s)` : ""}
    </button>`).join("") : `<p class="hint">No hay clientes con ese nombre.</p>`;
  box.querySelectorAll("button").forEach((b) => b.addEventListener("click", () => run(async () => {
    $("buyer-dialog").close();
    await setStatus(buyerContext.item, buyerContext.status, b.dataset.id);
  })));
}

// ---------- Editor ----------
function ensureMap() {
  if (map) return;
  map = L.map("editor-map", { scrollWheelZoom: false }).setView([-25.3, -57.6], 11);  // wheel scrolls the form
  L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", { maxZoom: 19, attribution: "&copy; OpenStreetMap" }).addTo(map);
  map.on("click", (event) => placePin(event.latlng.lat, event.latlng.lng));
}

function placePin(lat, lng, zoom) {
  if (marker) marker.setLatLng([lat, lng]);
  else {
    marker = L.marker([lat, lng], { draggable: true }).addTo(map);
    marker.on("dragend", () => updatePinLabel());
  }
  if (zoom) map.setView([lat, lng], zoom);
  updatePinLabel();
}

function clearPin() {
  if (marker) { map.removeLayer(marker); marker = null; }
  updatePinLabel();
}

function updatePinLabel() {
  if (!marker) { $("pin-label").textContent = "Sin punto en el mapa: el bot no la va a encontrar en búsquedas por cercanía."; return; }
  const { lat, lng } = marker.getLatLng();
  $("pin-label").textContent = `Punto: ${lat.toFixed(5)}, ${lng.toFixed(5)} (podés arrastrarlo).`;
}

async function geocode() {
  const q = $("geocode-q").value.trim();
  if (q.length < 3) return;
  const results = await api(`/geocode?q=${encodeURIComponent(q)}`);
  if (!results.length) return notify("No encontré esa dirección. Probá con otra o tocá el mapa.", true);
  const first = results[0];
  placePin(first.latitude, first.longitude, 17);
  notify(`Encontrado: ${first.formatted_address}. Ajustá el punto si hace falta.`);
}

// `preset`: a new typology started from a project ({ project_id }).
function openEditor(property, preset = {}) {
  editing = property;
  const form = $("property-form");
  form.reset();
  $("editor-title").textContent = property ? `Editar ${property.code}` : "Nueva propiedad";
  $("publish-wrap").hidden = Boolean(property);
  $("photo-section").hidden = !property;
  $("geocode-q").value = "";
  $("unit-filter").value = "";
  if (property) {
    for (const field of ["title", "description", "operation", "property_type", "price", "currency", "bedrooms", "bathrooms",
      "built_area_m2", "land_area_m2", "city", "neighborhood", "address", "location_reference", "typology"]) {
      form.elements[field].value = property[field] ?? "";
    }
    form.elements.amenities.value = (property.amenities || []).join(", ");
    form.elements.stage.value = property.stage || "terminada";
    form.elements.delivery_month.value = (property.delivery_date || "").slice(0, 7);
    form.elements.show_exact_address.checked = property.show_exact_address;
    run(loadPhotoSections);
  } else if (preset.project_id) {
    form.elements.stage.value = "en_pozo";  // projects sold by units are sold before they are built
    form.elements.property_type.value = "departamento";
  }
  const select = form.elements.project_id, projectId = (property ? property.project_id : preset.project_id) || "";
  // Opened before the projects list arrives: without its own project in it, saving would take it out of the project.
  if (projectId && ![...select.options].some((o) => o.value === projectId)) select.add(new Option(property?.project || "", projectId));
  select.value = projectId;
  $("listing-matches").hidden = !property;
  if (property) run(() => renderListingMatches(property.id));
  renderUnits();
  updateStage();
  $("editor").showModal();
  ensureMap();
  setTimeout(() => {
    map.invalidateSize();
    if (property && property.latitude != null) placePin(property.latitude, property.longitude, 16);
    else { clearPin(); map.setView([-25.3, -57.6], 11); }
  }, 50);
}

// En pozo: only for sale, with a delivery month. The API enforces it too.
function updateStage() {
  const f = $("property-form").elements;
  const pozo = f.stage.value === "en_pozo";
  if (pozo) f.operation.value = "venta";
  [...f.operation.options].forEach((o) => { o.disabled = pozo && o.value !== "venta"; });
  $("delivery-wrap").hidden = !pozo;
  $("stage-hint").hidden = !pozo;
}

function numberOrNull(value) {
  return value === "" || value == null ? null : Number(value);
}

function formPayload() {
  const f = $("property-form").elements;
  const position = marker ? marker.getLatLng() : null;
  return {
    title: f.title.value.trim(), description: f.description.value.trim(), operation: f.operation.value,
    property_type: f.property_type.value, price: Number(f.price.value), currency: f.currency.value,
    stage: f.stage.value, delivery_date: f.stage.value === "en_pozo" && f.delivery_month.value ? `${f.delivery_month.value}-01` : null,
    bedrooms: numberOrNull(f.bedrooms.value), bathrooms: numberOrNull(f.bathrooms.value),
    built_area_m2: numberOrNull(f.built_area_m2.value), land_area_m2: numberOrNull(f.land_area_m2.value),
    amenities: f.amenities.value.split(",").map((a) => a.trim()).filter(Boolean),
    city: f.city.value.trim(), neighborhood: f.neighborhood.value.trim() || null,
    address: f.address.value.trim() || null, show_exact_address: f.show_exact_address.checked,
    location_reference: f.location_reference.value.trim() || null,
    latitude: position ? position.lat : null, longitude: position ? position.lng : null,
    project_id: f.project_id.value || null, typology: f.typology.value.trim() || null,
    publish: f.publish.checked,
  };
}

async function save(event) {
  event.preventDefault();
  const payload = formPayload();
  if (editing) {
    editing = await api(`/properties/${editing.id}`, { method: "PUT", json: { ...payload, version: editing.version } });
    notify(`${editing.code} guardada.`);
  } else {
    editing = await api("/properties", { method: "POST", json: payload });
    notify(`${editing.code} creada. Ahora ${editing.project_id ? "cargá sus unidades y " : ""}subí las fotos.`);
    $("editor-title").textContent = `Editar ${editing.code}`;
    $("publish-wrap").hidden = true;
    $("photo-section").hidden = false;
    await loadPhotoSections();
  }
  renderUnits();
  await loadProperties();
}

// ---------- Photos: the building's and each typology's, by set (services/photo_sets.py) ----------
let photoData = null;  // the sections of the listing being edited

async function loadPhotoSections() {
  if (!editing) return;
  photoData = await api(`/properties/${editing.id}/photo-sections`);
  renderPhotoSections();
}

function renderPhotoSections() {
  const d = photoData;
  const sets = Object.fromEntries(d.sets.map((s) => [s.key, s.name]));
  const review = $("photo-review");
  review.className = `pill ${d.reviewed ? "ok" : "warn"}`;
  review.textContent = d.reviewed ? "✓ Revisadas" : "Sin revisar";
  const problems = $("photo-problems");
  problems.hidden = !d.problems.length;
  problems.innerHTML = d.problems.map((p) => `<li>⚠️ ${esc(p)}</li>`).join("");
  const moves = d.project_id ? d.sections : [];
  $("photo-sections").innerHTML = d.sections.map((section) => {
    const groups = {};
    for (const photo of section.photos) (groups[photo.tags[0] || ""] ||= []).push(photo);
    const order = [...d.sets.map((s) => s.key), ""].filter((key) => groups[key]);
    return `
      <div class="photo-block" data-section="${esc(section.key)}">
        <h4>${esc(section.title)}${section.code ? ` <span class="hint">${esc(section.code)}</span>` : ""}
          ${section.building ? `<span class="hint">· lo muestran todas las tipologías</span>` : ""}</h4>
        ${section.photos.length ? order.map((key) => `
          <p class="photo-set">${esc(sets[key] || "Sin conjunto todavía")} <span class="hint">${groups[key].length}</span></p>
          <div class="photos">${groups[key].map((photo) => photoCard(photo, section, d, moves)).join("")}</div>`).join("")
          : `<p class="hint">Todavía no tiene fotos.</p>`}
        <label class="btn small upload">Subir ${section.building ? "al edificio" : "fotos"}
          <input type="file" accept="image/*" multiple hidden data-upload="${esc(section.key)}"></label>
      </div>`;
  }).join("");
}

function photoCard(photo, section, d, moves) {
  const star = photo.featured ? "on" : photo.main ? "auto" : "";
  const starTitle = photo.featured ? "Principal (tocá para sacarla)"
    : photo.main ? "La usa el bot porque no elegiste ninguna: tocá para elegirla" : "Hacerla principal";
  const names = photo.tags.map((t) => d.sets.find((s) => s.key === t)?.name || t);
  return `
    <figure class="photo ${photo.is_cover ? "cover" : ""} ${photo.hidden ? "hidden-photo" : ""}" data-id="${esc(photo.id)}">
      <img src="${esc(photo.url)}" alt="" title="${esc(photo.what)}">
      <button type="button" class="star ${star}" data-act="star" title="${esc(starTitle)}">⭐</button>
      ${photo.is_cover ? `<span class="cover-tag">Portada</span>` : ""}
      ${photo.hidden ? `<span class="hidden-tag">Oculta</span>` : ""}
      <details class="photo-tags">
        <summary>${names.length ? esc(names.join(", ")) : "Elegir conjunto"}</summary>
        ${d.sets.map((s) => `<label class="check"><input type="checkbox" value="${esc(s.key)}"
          ${photo.tags.includes(s.key) ? "checked" : ""}> ${esc(s.name)}</label>`).join("")}
      </details>
      <div class="photo-actions">
        ${photo.is_cover || photo.hidden ? "" : `<button type="button" class="btn small" data-act="cover">Portada</button>`}
        <button type="button" class="btn small" data-act="hide">${photo.hidden ? "Mostrar" : "Ocultar"}</button>
        <button type="button" class="btn small danger" data-act="delete">Quitar</button>
      </div>
      ${moves.length > 1 ? `<select class="photo-move" data-act="move" aria-label="Mover a">
        <option value="">Mover a…</option>
        ${moves.filter((m) => m.key !== section.key).map((m) => `<option value="${esc(m.key)}">${esc(m.title)}</option>`).join("")}
      </select>` : ""}
    </figure>`;
}

async function onPhotoClick(event) {
  const button = event.target.closest("button[data-act]");
  if (!button) return;
  const photo = photoData.sections.flatMap((s) => s.photos).find((p) => p.id === button.closest(".photo").dataset.id);
  const act = button.dataset.act;
  if (act === "star") await api(`/photos/${photo.id}`, { method: "PATCH", json: { featured: !photo.featured } });
  else if (act === "cover") await api(`/photos/${photo.id}/cover`, { method: "POST" });
  else if (act === "hide") await api(`/photos/${photo.id}`, { method: "PATCH", json: { hidden: !photo.hidden } });
  else if (act === "delete") await api(`/photos/${photo.id}`, { method: "DELETE" });
  await refreshEditor();
}

async function onPhotoChange(event) {
  const target = event.target;
  if (target.matches("input[data-upload]")) return upload(target);
  const card = target.closest(".photo");
  if (!card) return;
  if (target.matches("select[data-act=move]") && target.value) {
    await api(`/photos/${card.dataset.id}`, { method: "PATCH", json: { section: target.value } });
  } else if (target.matches(".photo-tags input")) {
    const tags = [...card.querySelectorAll(".photo-tags input:checked")].map((input) => input.value);
    await api(`/photos/${card.dataset.id}`, { method: "PATCH", json: { tags } });
  } else return;
  await refreshEditor();
}

async function refreshEditor() {
  editing = await api(`/properties/${editing.id}`);
  await loadPhotoSections();
  await loadProperties();
}

async function upload(input) {
  const files = [...input.files];
  if (!files.length || !editing) return;
  const path = input.dataset.upload === "edificio" ? `/projects/${photoData.project_id}/photos`
    : `/properties/${input.dataset.upload}/photos`;
  const status = $("upload-status");
  for (let i = 0; i < files.length; i += 5) {   // small batches keep each request light
    status.textContent = `Subiendo ${Math.min(i + 5, files.length)} de ${files.length}…`;
    const body = new FormData();
    files.slice(i, i + 5).forEach((file) => body.append("files", file));
    const result = await api(path, { method: "POST", body });
    if (result.rejected.length) notify(`No se pudieron leer: ${result.rejected.join(", ")}`, true);
  }
  status.textContent = "";
  input.value = "";
  await refreshEditor();
}

// ---------- Units of a typology ----------
let unitEditing = null;  // unit open in the unit dialog (null = new)

// The table shows for a saved listing in a project, or one that already has units. With units, the price and area
// fields are the units' (the API keeps them too).
function renderUnits() {
  const f = $("property-form").elements;
  const units = editing?.units || [];
  $("unit-section").hidden = !editing || !(editing.project_id || units.length);
  const fromUnits = units.length > 0;
  for (const field of ["price", "currency", "built_area_m2"]) f[field].disabled = fromUnits;
  $("units-price-hint").hidden = !fromUnits;
  if (fromUnits) {
    f.price.value = editing.price;
    f.currency.value = editing.currency;
    f.built_area_m2.value = editing.built_area_m2 ?? "";
  }
  const counts = Object.keys(UNIT_LABELS).map((s) => [s, units.filter((u) => u.status === s).length]).filter(([, n]) => n);
  $("unit-counts").textContent = units.length ? counts.map(([s, n]) => `${n} ${UNIT_PLURAL[s]}`).join(" · ") : "Todavía no tiene unidades.";
  const filter = $("unit-filter").value;
  const rank = Object.keys(UNIT_LABELS);  // for sale first, then reserved, then sold; each in the list's order
  const shown = units.filter((u) => !filter || u.status === filter)
    .sort((a, b) => rank.indexOf(a.status) - rank.indexOf(b.status));
  $("unit-rows").innerHTML = shown.length ? shown.map((u) => `
    <tr class="${esc(u.status)}" data-unit="${esc(u.id)}">
      <td><strong>${esc(u.code)}</strong></td>
      <td>${esc(u.floor ?? "")}</td>
      <td>${esc(unitArea(u))}</td>
      <td>${esc(u.orientation || "")}</td>
      <td>${u.price ? esc(money(u.price, u.currency)) : "—"}${u.payment.length ? `<span class="pay">${esc(u.payment.map(paymentLine).join(" · "))}</span>` : ""}</td>
      <td><select data-unit-status aria-label="Estado de la unidad ${esc(u.code)}">
        ${Object.entries(UNIT_LABELS).map(([s, label]) => `<option value="${s}" ${s === u.status ? "selected" : ""}>${label}</option>`).join("")}
      </select></td>
      <td><button type="button" class="btn small" data-edit-unit>Editar</button></td>
    </tr>`).join("") : `<tr><td colspan="7" class="hint">${units.length ? "Ninguna con ese estado." : "Agregá la primera unidad."}</td></tr>`;
}

function unitArea(u) {
  const m2 = (v) => `${Number(v).toLocaleString("es-PY")} m²`;
  if (!u.area_m2) return "";
  return u.terrace_m2 ? `${m2(u.area_m2)} + ${m2(u.terrace_m2)} terraza` : m2(u.area_m2);
}

// A payment part is { concepto, monto, cantidad }: written "46 cuotas: 556", or "entrega: 7277" when it is paid once.
function paymentLine(p) {
  return `${p.cantidad > 1 ? `${p.cantidad} ` : ""}${p.concepto}: ${Number(p.monto).toLocaleString("es-PY")}`;
}

// "7.277", "7277" and "556,50" are all amounts (dots group thousands, a comma marks cents).
function amount(text) {
  if (text.includes(",")) return Number(text.replace(/\./g, "").replace(",", "."));
  return Number(/^\d{1,3}(\.\d{3})+$/.test(text) ? text.replace(/\./g, "") : text);
}

function parsePayment(text) {
  return text.split("\n").map((l) => l.trim()).filter(Boolean).map((line) => {
    const m = line.match(/^(?:(\d+)\s+)?(.+?):\s*([\d.,]+)$/);
    if (!m || Number.isNaN(amount(m[3]))) throw new Error(`No entiendo el pago «${line}». Escribilo así: «46 cuotas: 556».`);
    return { concepto: m[2].trim(), monto: amount(m[3]), cantidad: m[1] ? Number(m[1]) : 1 };
  });
}

function parseDetails(text) {
  const details = {};
  for (const line of text.split("\n").map((l) => l.trim()).filter(Boolean)) {
    const at = line.indexOf(":");
    if (at < 1) throw new Error(`Escribí «nombre: valor» en «${line}».`);
    const value = line.slice(at + 1).trim();
    details[line.slice(0, at).trim()] = value !== "" && !Number.isNaN(Number(value)) ? Number(value) : value;
  }
  return details;
}

function unitBody(u) {
  return { code: u.code, floor: u.floor, area_m2: u.area_m2, terrace_m2: u.terrace_m2, total_m2: u.total_m2,
    orientation: u.orientation, price: u.price, currency: u.currency, status: u.status, payment: u.payment, details: u.details };
}

// Every unit change returns the listing with its new version, "desde" price and status.
async function afterUnits(message) {
  renderUnits();
  notify(message);
  await loadProperties();
}

async function changeUnitStatus(unitId, status) {
  const unit = editing.units.find((u) => u.id === unitId);
  try {
    editing = await api(`/properties/${editing.id}/units/${unit.id}`,
      { method: "PUT", json: { ...unitBody(unit), status, version: editing.version } });
  } catch (error) {
    renderUnits();  // the select goes back to the unit's real status
    throw error;
  }
  await afterUnits(`Unidad ${unit.code}: ${UNIT_LABELS[status].toLowerCase()}.`);
}

function openUnit(unit) {
  unitEditing = unit;
  const form = $("unit-form");
  const f = form.elements;
  form.reset();
  $("unit-title").textContent = unit ? `Unidad ${unit.code}` : "Nueva unidad";
  $("unit-remove").hidden = !unit;
  if (unit) {
    for (const field of ["code", "floor", "area_m2", "terrace_m2", "total_m2", "orientation", "price", "currency", "status"]) {
      f[field].value = unit[field] ?? "";
    }
    f.payment.value = unit.payment.map(paymentLine).join("\n");
    f.details.value = Object.entries(unit.details).map(([k, v]) => `${k}: ${v}`).join("\n");
  } else {
    f.currency.value = editing.units.at(-1)?.currency || editing.currency || "USD";
  }
  $("unit-dialog").showModal();
}

async function saveUnit(event) {
  event.preventDefault();
  const f = $("unit-form").elements;
  const body = {
    code: f.code.value.trim(), floor: numberOrNull(f.floor.value), area_m2: numberOrNull(f.area_m2.value),
    terrace_m2: numberOrNull(f.terrace_m2.value), total_m2: numberOrNull(f.total_m2.value),
    orientation: f.orientation.value.trim() || null, price: numberOrNull(f.price.value), currency: f.currency.value,
    status: f.status.value, payment: parsePayment(f.payment.value), details: parseDetails(f.details.value),
    version: editing.version,
  };
  editing = unitEditing
    ? await api(`/properties/${editing.id}/units/${unitEditing.id}`, { method: "PUT", json: body })
    : await api(`/properties/${editing.id}/units`, { method: "POST", json: body });
  $("unit-dialog").close();
  await afterUnits(`Unidad ${body.code.toUpperCase()} guardada.`);
}

async function removeUnit() {
  if (!window.confirm(`¿Borrar la unidad ${unitEditing.code}? Si se vendió, marcala como vendida en vez de borrarla.`)) return;
  editing = await api(`/properties/${editing.id}/units/${unitEditing.id}?version=${editing.version}`, { method: "DELETE" });
  $("unit-dialog").close();
  await afterUnits(`Unidad ${unitEditing.code} borrada.`);
}

// ---------- Projects ----------
let projectEditing = null;  // project open in the projects dialog (null = new)
const lines = (text) => text.split("\n").map((l) => l.trim()).filter(Boolean);

async function loadProjects() {
  projects = await api("/projects");
  const select = $("property-form").elements.project_id;
  const current = select.value;
  select.innerHTML = `<option value="">Ninguno: propiedad suelta</option>`
    + projects.map((p) => `<option value="${esc(p.id)}">${esc(p.name)}</option>`).join("");
  select.value = current;
}

function priceListNote(p) {
  if (!p.price_list && !p.price_valid_until) return "";
  const until = p.price_valid_until ? p.price_valid_until.split("-").reverse().join("/") : null;
  const expired = p.price_valid_until && p.price_valid_until < new Date().toISOString().slice(0, 10);
  const text = `${p.price_list || "Lista de precios"}${until ? `, vigente hasta el ${until}` : ""}`;
  return expired ? `<span class="pill warn">Venció: ${esc(text)}. El bot avisa que un asesor confirma los precios.</span>`
    : `<span class="pill">${esc(text)}</span>`;
}

function showProjectList() {
  $("project-browse").hidden = false;
  $("project-form").hidden = true;
  $("project-list").innerHTML = projects.length ? projects.map((p) => {
    const available = p.typologies.reduce((sum, t) => sum + t.units_available, 0);
    return `
    <article class="card" data-project="${esc(p.id)}">
      <h3>${esc(p.name)}${p.developer ? ` <span class="hint">· ${esc(p.developer)}</span>` : ""}</h3>
      <p class="project-units">${p.typologies.length} tipología(s) · ${available} unidades disponibles</p>
      <p>${priceListNote(p)}</p>
      <div class="actions"><button type="button" class="btn small" data-edit-project="${esc(p.id)}">Abrir</button></div>
    </article>`;
  }).join("") : `<p class="hint">Todavía no hay proyectos.</p>`;
}

async function openProjects() {
  await loadProjects();
  showProjectList();
  $("project-dialog").showModal();
}

function openProject(project) {
  projectEditing = project;
  const form = $("project-form");
  form.reset();
  $("project-title").textContent = project ? project.name : "Nuevo proyecto";
  if (project) {
    for (const field of ["name", "developer", "description", "price_list", "price_valid_until", "construction", "agent_notes"]) {
      form.elements[field].value = project[field] ?? "";
    }
    for (const field of ["payment_plan", "conditions", "extras"]) form.elements[field].value = project[field].join("\n");
  }
  $("project-typologies").hidden = !project;
  if (project) {
    $("project-typology-rows").innerHTML = project.typologies.length ? project.typologies.map((t) => `
      <div class="row">
        <span><strong>${esc(t.code)}</strong> · ${esc(t.title)} <span class="badge ${esc(t.status)}">${esc(STATUS_LABELS[t.status] || t.status)}</span></span>
        <span>${t.units_total ? `${t.units_available} de ${t.units_total} disponibles · ` : ""}${esc(listingPrice(t))}
          <button type="button" class="btn small" data-open-listing="${esc(t.id)}">Abrir</button></span>
      </div>`).join("") : `<p class="hint">Todavía no tiene tipologías: agregá la primera.</p>`;
  }
  $("project-browse").hidden = true;
  form.hidden = false;
}

async function saveProject(event) {
  event.preventDefault();
  const f = $("project-form").elements;
  const body = {
    name: f.name.value.trim(), developer: f.developer.value.trim() || null, description: f.description.value.trim(),
    payment_plan: lines(f.payment_plan.value), conditions: lines(f.conditions.value), extras: lines(f.extras.value),
    price_list: f.price_list.value.trim() || null, price_valid_until: f.price_valid_until.value || null,
    construction: f.construction.value.trim() || null, agent_notes: f.agent_notes.value.trim(),
  };
  const saved = projectEditing
    ? await api(`/projects/${projectEditing.id}`, { method: "PUT", json: body })
    : await api("/projects", { method: "POST", json: body });
  notify(`Proyecto ${saved.name} guardado.`);
  await loadProjects();
  openProject(projects.find((p) => p.id === saved.id) || saved);
}

async function onProjectClick(event) {
  const edit = event.target.closest("[data-edit-project]");
  const listing = event.target.closest("[data-open-listing]");
  if (edit) openProject(projects.find((p) => p.id === edit.dataset.editProject));
  if (listing) {
    $("project-dialog").close();
    openEditor(await api(`/properties/${listing.dataset.openListing}`));
  }
}

// ---------- Properties offered by owners ----------
const OFFER_STATUS = { pendiente: "Por decidir", aceptada: "Te interesó", rechazada: "No te interesó" };
const TYPE_NAMES = { casa: "Casa", departamento: "Departamento", duplex: "Dúplex", terreno: "Terreno", quinta: "Quinta",
  local: "Local", oficina: "Oficina", deposito: "Depósito", estancia: "Estancia" };

async function refreshOfferCount() {
  const waiting = await api("/offers?status=pendiente");
  $("offers-count").textContent = waiting.length;
  $("offers-count").hidden = !waiting.length;
}

function offerCard(o) {
  if (o.kind === "brochure") return brochureCard(o);
  const when = new Date(o.created_at).toLocaleString("es-PY", { dateStyle: "short", timeStyle: "short" });
  const owner = [o.owner.name || "Sin nombre", o.owner.phone, o.owner.language === "pt" ? "escribe en portugués" : null]
    .filter(Boolean).join(" · ");
  const facts = [
    TYPE_NAMES[o.property_type] || o.property_type, o.operation === "alquiler" ? "para alquilar" : "para vender",
    [o.neighborhood, o.city].filter(Boolean).join(", "),
    o.bedrooms != null ? `${o.bedrooms} dormitorio${o.bedrooms === 1 ? "" : "s"}` : null,
    o.area_m2 ? `${Number(o.area_m2).toLocaleString("es-PY")} m²` : null,
    o.price ? `pide ${money(o.price, o.currency || "USD")}` : "sin precio todavía",
  ].filter(Boolean);
  const decided = o.status === "pendiente" ? "" : `${o.decided_via === "telegram" ? "En Telegram" : "En el panel"}`
    + ` · ${o.owner_told ? "ya se le avisó al dueño" : "avisándole al dueño…"}`;
  return `
    <article class="card offer" data-offer="${esc(o.id)}">
      <h3>${esc(owner)} <span class="badge ${o.status === "aceptada" ? "disponible" : o.status === "rechazada" ? "retirada" : "reservada"}">${esc(OFFER_STATUS[o.status])}</span></h3>
      <div class="facts">${facts.map((f) => `<span>${esc(f)}</span>`).join("")}</div>
      ${o.details ? `<p class="details">${esc(o.details)}</p>` : ""}
      <p class="hint">Lo ofreció el ${esc(when)}${decided ? ` · ${esc(decided)}` : ""}</p>
      ${o.status === "pendiente" ? `<div class="actions">
        <button type="button" class="btn small primary" data-decide="yes">✅ Me interesa</button>
        <button type="button" class="btn small" data-decide="no">✖️ No, gracias</button>
      </div>` : ""}
    </article>`;
}

// A brochure someone sent in PDF (Captaciones, brochure mode): what the bot read in it, and the PDFs.
const READ_BY = { ia: "revisado por la IA", codigo: "revisado sin IA (solo el texto)" };

// Brochure, step 2: how to write each missing piece (the same way the bot reads the sender's answers).
const DRAFT_EXAMPLES = {
  nombre: "Torre Lago", desarrolladora: "Cresia", ciudad: "Ciudad del Este", barrio: "San Isidro",
  ubicacion: "Avda. Los Lapachos esquina Cadete Pando, o -25.512, -54.636", etapa: "en pozo, o terminado",
  entrega: "junio 2028", forma_pago: "30% de entrega, 36 cuotas", vigencia: "31/12/2026, o «no vencen»",
  precio: "USD 85.000", tipo: "departamento, oficina, local…", dormitorios: "2", banos: "1", m2: "52",
};

// Units whose price may be another figure of the list (the down payment…): left out until the advisor checks them in
// the PDF and includes them.
function doubtfulSection(o) {
  const d = o.draft;
  if (!d.doubtful || !d.doubtful.length) return "";
  const open = o.status === "pendiente";
  const them = d.doubtful.length === 1 ? "la" : "las";
  return `<div class="draft-doubtful">
      <h4>⚠️ Precio dudoso (${d.doubtful.length}): no ${them} ${d.mode === "actualizar" ? "cambio" : "cargo"}
        hasta que ${them} revises en el PDF</h4>${d.doubtful.map((u) => `
      <form class="fill" data-key="unidad:${esc(u.code)}">
        <label>${esc(u.code)} · ${esc(u.typology)} <span class="hint">· ${esc(u.why)}</span></label>
        <input type="hidden" name="value" value="incluir">
        ${open ? `<button type="submit" class="btn small">Está bien, incluirla</button>` : ""}
      </form>`).join("")}</div>`;
}

function draftSection(o) {
  const d = o.draft;
  const problems = d.problem_count
    ? `<p class="hint">⚠️ ${d.problem_count} datos de la lista no coinciden con el PDF: ${esc(d.problems.slice(0, 3).join("; "))}</p>` : "";
  const extra = `${d.unverified ? `<p class="hint">${esc(d.unverified)}</p>` : ""}${doubtfulSection(o)}${d.reused ? `<p class="hint">${esc(d.reused)}</p>` : ""}${problems}
      ${d.loaded ? `<p class="details">${esc(d.loaded)}</p>` : ""}`;
  if (d.lines) {  // a project already loaded: what its new price list changes, or its brochure again
    return `<div class="draft" data-mode="${esc(d.mode)}">
      <p class="draft-status">${esc(d.status_text)}</p>
      <ul class="draft-changes">${d.lines.map((line) => `<li>${esc(line.replace(/^• /, ""))}</li>`).join("")}</ul>
      ${extra}
    </div>`;
  }
  if (!d.facts) return `<p class="draft-status">⏳ ${esc(d.status_text)}</p>`;
  const f = d.facts;
  const fact = (label, value) => value ? `<dt>${esc(label)}</dt><dd>${value}</dd>` : "";
  const place = [f.address, f.place].filter(Boolean).map(esc).join(" · ")
    + (f.map ? ` · <a href="${esc(f.map)}" target="_blank" rel="noopener">ver en el mapa</a>` : "");
  const rows = d.typologies.map((t) => `<tr><td>${esc(t.name)}</td><td>${esc(t.area || "")}</td>
    <td>${t.bedrooms ?? ""}</td><td>${t.bathrooms ?? ""}</td><td>${t.units ? `${t.selling} de ${t.units}` : ""}</td>
    <td>${esc(t.from || "")}</td></tr>`).join("");
  const photos = d.photos.length ? `<div class="draft-photos">${d.photos.map((p) =>
    `<img data-photo="${esc(p.url)}" alt="${esc(p.what)}" title="${esc(p.what)}${p.typology ? ` · ${esc(p.typology)}` : ""}">`).join("")}</div>` : "";
  const missing = o.status !== "pendiente" ? "" : d.missing.length ? `<div class="draft-missing">
      <h4>⚠️ Falta completar (${d.missing.length})</h4>${d.missing.map((m) => `
      <form class="fill" data-key="${esc(m.key)}">
        <label for="fill-${esc(o.id)}-${esc(m.key)}">${esc(m.label)}${m.why ? ` <span class="hint">· ${esc(m.why)}</span>` : ""}</label>
        <input id="fill-${esc(o.id)}-${esc(m.key)}" name="value" required maxlength="500"
          placeholder="${esc(DRAFT_EXAMPLES[m.field] || "")}">
        <button type="submit" class="btn small">Guardar</button>
      </form>`).join("")}</div>`
    : d.unverified ? `<p class="draft-ok">✅ Está completo. Como la lista vino en foto, con «Me interesa» se carga sin
        publicar, para que revises los precios.</p>`
    : `<p class="draft-ok">✅ Está completo: con «Me interesa» se carga y se publica.</p>`;
  return `<div class="draft"${d.unverified ? " data-unverified" : ""}>
      <p class="draft-status">${esc(d.status_text)}</p>
      <dl>${fact("Desarrolladora", esc(f.developer || ""))}${fact("Ubicación", place)}${fact("Etapa", esc(f.stage || ""))}
        ${fact("Forma de pago", esc(f.payment.join(" · ")))}${fact("Lista de precios", esc(f.price_list || ""))}
        ${fact("Amenities", esc(f.amenities.slice(0, 8).join(", ")))}</dl>
      ${f.description ? `<p class="details">${esc(f.description)}</p>` : ""}
      <table class="typologies"><thead><tr><th>Tipología</th><th>m²</th><th>Dorm.</th><th>Baños</th>
        <th>Disponibles</th><th>Desde</th></tr></thead><tbody>${rows}</tbody></table>
      ${photos}${missing}
      ${extra}
    </div>`;
}

async function loadDraftPhotos(container) {
  // Photos taken out of a brochure are private until the project is loaded: fetched with the panel key.
  for (const img of container.querySelectorAll("img[data-photo]")) {
    try {
      const response = await fetch(`${API}${img.dataset.photo}`, { headers: { "X-API-Key": panelKey() } });
      if (response.ok) img.src = URL.createObjectURL(await response.blob());
    } catch { /* a photo that does not load is left out */ }
  }
}

function brochureCard(o) {
  const when = new Date(o.created_at).toLocaleString("es-PY", { dateStyle: "short", timeStyle: "short" });
  const owner = [o.owner.name || "Sin nombre", o.owner.phone, o.owner.language === "pt" ? "escribe en portugués" : null]
    .filter(Boolean).join(" · ");
  const decided = o.status === "pendiente" ? "" : `${o.decided_via === "telegram" ? "En Telegram" : "En el panel"}`
    + ` · ${o.owner_told ? "ya se le avisó" : "avisándole…"}`;
  const drafted = Boolean(o.draft && o.draft.facts);
  const [head, ...about] = drafted ? [o.draft.facts.name || o.project_lines[0]] : o.project_lines;
  const files = o.documents.map((d) => `
    <li>${d.downloadable
      ? `<button type="button" class="btn small" data-document="${esc(d.id)}" data-name="${esc(d.file_name)}">📄 Abrir</button>`
      : `<span class="hint">En Telegram</span>`}
      <span>${esc(d.label)}</span> <span class="hint">«${esc(d.file_name)}»${d.read_by ? ` · ${esc(READ_BY[d.read_by])}` : " · no lo pude abrir"}</span></li>`).join("");
  return `
    <article class="card offer brochure" data-offer="${esc(o.id)}">
      <h3>📄 ${esc(head)} <span class="badge ${o.status === "aceptada" ? "disponible" : o.status === "rechazada" ? "retirada" : "reservada"}">${esc(OFFER_STATUS[o.status])}</span></h3>
      <p class="hint">Brochure para vender · lo mandó ${esc(owner)}</p>
      ${about.map((line) => `<p class="details">${esc(line)}</p>`).join("")}
      ${o.draft ? draftSection(o) : `<ul class="material">${o.material.map((line) => `<li>${esc(line)}</li>`).join("")}</ul>`}
      ${o.details ? `<p class="details">Escribió: «${esc(o.details)}»</p>` : ""}
      <ul class="documents">${files}</ul>
      <p class="hint">Lo mandó el ${esc(when)}${decided ? ` · ${esc(decided)}` : ""}</p>
      ${o.status === "pendiente" ? `<div class="actions">
        <button type="button" class="btn small primary" data-decide="yes">✅ Me interesa</button>
        <button type="button" class="btn small" data-decide="no">✖️ No, gracias</button>
      </div>` : ""}
    </article>`;
}

async function openOfferDocument(button) {
  // The PDFs are private: fetched with the panel key, then shown by the browser in a new tab (opened right away, on
  // the click, so it is not taken for a pop-up).
  const card = button.closest("[data-offer]");
  const tab = window.open("", "_blank");
  try {
    const response = await fetch(`${API}/offers/${card.dataset.offer}/documents/${button.dataset.document}`,
      { headers: { "X-API-Key": panelKey() } });
    if (!response.ok) throw new Error(response.status === 404 ? "Ese PDF no está guardado (si no lo pude bajar, está en tu Telegram)." : `Error ${response.status}`);
    const url = URL.createObjectURL(await response.blob());
    tab.location.href = url;
    setTimeout(() => URL.revokeObjectURL(url), 60_000);
  } catch (error) {
    tab?.close();
    throw error;
  }
}

async function loadOffers() {
  const status = $("offer-filter").value;
  const offers = await api(`/offers${status ? `?status=${status}` : ""}`);
  $("offer-list").innerHTML = offers.length ? offers.map(offerCard).join("")
    : `<p class="hint">${status === "pendiente" ? "No hay propiedades por decidir." : "Todavía no hay propiedades acá."}</p>`;
  loadDraftPhotos($("offer-list"));
  await refreshOfferCount();
}

async function onOfferClick(event) {
  const pdf = event.target.closest("[data-document]");
  if (pdf) return openOfferDocument(pdf);
  const button = event.target.closest("[data-decide]");
  if (!button) return;
  const card = button.closest("[data-offer]");
  const accept = button.dataset.decide === "yes";
  const drafted = card.querySelector(".draft dl");
  const updating = card.querySelector(".draft[data-mode='actualizar']");
  const lacking = card.querySelectorAll(".draft-missing form.fill").length
    || (card.querySelector(".draft[data-unverified]") ? "la revisión de precios de la lista en foto" : 0);
  const question = accept && updating
    ? "Se actualizan en el sistema solo las unidades que cambiaron. Al que la mandó le avisamos que te interesa y te "
      + "pasamos su número por Telegram. ¿Seguimos?"
    : accept && drafted
    ? (lacking ? `Le falta${typeof lacking === "number" ? `n ${lacking} datos` : ` ${lacking}`}: se carga en el sistema sin publicar (lo completás en Propiedades). `
      : "Se carga en el sistema y se publica: el bot empieza a ofrecerlo. ")
      + "Al dueño le avisamos que te interesa y te pasamos su número por Telegram. ¿Seguimos?"
    : accept
    ? "El bot le va a avisar que te interesa y te pasa su número por Telegram. ¿Seguimos?"
    : "El bot le va a agradecer de tu parte y avisarle que por ahora no. ¿Seguimos?";
  if (!window.confirm(question)) return;
  await api(`/offers/${card.dataset.offer}/decision`, { method: "POST", json: { accept } });
  notify(accept ? "Listo: en unos segundos le avisamos al dueño y te llega su contacto por Telegram."
    : "Listo: en unos segundos le agradecemos al dueño de tu parte.");
  await loadOffers();
}

async function onDraftFill(event) {
  const form = event.target.closest("form.fill");
  if (!form) return;
  event.preventDefault();
  const card = form.closest("[data-offer]");
  await api(`/offers/${card.dataset.offer}/draft`, { method: "POST",
    json: { key: form.dataset.key, value: form.elements.value.value.trim() } });
  notify("Guardado.");
  await loadOffers();
}

// ---------- Calidad: what went wrong in the chats (services/quality.py) ----------
const VERDICTS = { bien: "bien", dudosa: "dudosa", mala: "mala", sin_revisar: "sin revisar todavía" };

async function loadQuality() {
  const [data, learned] = await Promise.all([api(`/quality?days=${$("quality-days").value}`), api("/learned")]);
  $("quality-learned").innerHTML = learnedSection(learned);
  const reviews = Object.entries(data.reviews).map(([key, n]) => `${n} ${VERDICTS[key] || key}`).join(" · ");
  $("quality-summary").innerHTML = `
    <p class="hint">${data.turns} respuestas del bot · ${data.with_signals} para mirar${reviews ? ` · Revisor de la noche: ${esc(reviews)}` : ""}</p>
    ${data.signals.length ? `<table class="quality-signals"><thead><tr><th>Problema</th><th>Sin resolver</th><th>En total</th><th></th></tr></thead>
      <tbody>${data.signals.map((s) => `<tr><td>${esc(s.label)}</td><td>${s.open}</td><td>${s.total}</td>
        <td>${s.open ? `<button type="button" class="btn small" data-resolve="${esc(s.key)}">Marcar resuelto</button>` : ""}</td></tr>`).join("")}</tbody>
    </table>` : `<p class="draft-ok">✅ Sin problemas en este período.</p>`}`;
  $("quality-list").innerHTML = data.items.map(qualityItem).join("");
}

// What the bot learned from the advisor (services/knowledge.py): her answers it uses again, and the questions
// still waiting for her on Telegram.
function learnedSection(data) {
  const waiting = data.waiting.length ? `<div class="draft-missing">
      <h4>❓ Esperan tu respuesta en Telegram (${data.waiting.length})</h4>
      <ul>${data.waiting.map((w) => `<li>${esc(w.client || "Un cliente")}${w.about ? ` · ${esc(w.about)}` : ""}:
        «${esc(w.question)}»</li>`).join("")}</ul>
      <p class="hint">Respondé al mensaje de la pregunta en Telegram (deslizalo a la izquierda) y el bot se la pasa al
        cliente.</p></div>` : "";
  const learned = data.learned.length ? data.learned.map((l) => `
      <form class="learned" data-learned="${esc(l.id)}">
        <p class="hint">${esc(l.scope)} · «${esc(l.question)}»</p>
        <textarea name="answer" rows="2" maxlength="2000" required>${esc(l.answer)}</textarea>
        <div class="actions"><button type="submit" class="btn small">Guardar cambio</button>
          <button type="button" class="btn small" data-forget="${esc(l.id)}">Borrar</button></div>
      </form>`).join("")
    : `<p class="hint">Todavía no aprendió nada. Cuando respondas en Telegram una pregunta de un cliente, el bot te
        ofrece guardarla.</p>`;
  return `${waiting}<h3>Lo que aprendió el bot (${data.learned.length})</h3>
    <p class="hint">Respuestas tuyas que guardaste en Telegram: el bot las usa cuando otro cliente pregunta lo mismo.</p>
    ${learned}`;
}

async function onLearnedSave(event) {
  const form = event.target.closest("form.learned");
  if (!form) return;
  event.preventDefault();
  await api(`/learned/${form.dataset.learned}`, { method: "PUT", json: { answer: form.elements.answer.value.trim() } });
  notify("Guardado: el bot la usa así desde ahora.");
  await loadQuality();
}

function qualityItem(item) {
  const when = new Date(item.at).toLocaleString("es-PY", { dateStyle: "short", timeStyle: "short" });
  const review = item.review ? `<p class="hint">Revisor de la noche: ${esc(VERDICTS[item.review.veredicto] || item.review.veredicto)}`
    + `${item.review.motivo ? ` · ${esc(item.review.motivo)}` : ""}</p>` : "";
  return `<article class="card quality-item">
      <p class="hint">${esc(when)} · ${esc(item.lead.name || "Sin nombre")}
        ${item.signals.map((s) => `<span class="badge reservada">${esc(s.label)}</span>`).join(" ")}</p>
      ${item.client_text ? `<p><strong>Cliente:</strong> ${esc(item.client_text)}</p>` : `<p class="hint">El bot escribió por su cuenta</p>`}
      <details><summary>Lo que contestó el bot</summary><p class="details">${esc(item.reply)}</p></details>
      ${review}
      <button type="button" class="btn small" data-chat="${esc(item.lead.id)}">Ver la conversación</button>
    </article>`;
}

async function openChat(leadId) {
  const data = await api(`/leads/${leadId}/chat`);
  $("chat-title").textContent = `Conversación con ${data.lead.name || "el cliente"}`;
  $("chat-turns").innerHTML = data.turns.map((t) => `
    ${t.client_text ? `<div class="bubble client">${esc(t.client_text)}</div>` : ""}
    <div class="bubble bot">${esc(t.reply)}${t.signals.length
      ? `<div class="hint">⚠️ ${t.signals.map((s) => esc(s.label)).join(" · ")}</div>` : ""}</div>`).join("")
    || `<p class="hint">Todavía no hay mensajes guardados de este cliente.</p>`;
  $("chat-dialog").showModal();
}

async function onQualityClick(event) {
  const chat = event.target.closest("[data-chat]");
  if (chat) return openChat(chat.dataset.chat);
  const forget = event.target.closest("[data-forget]");
  if (forget) {
    if (!window.confirm("¿Borrar esta respuesta? El bot deja de usarla y esa pregunta vuelve a pasar a un asesor.")) return;
    await api(`/learned/${forget.dataset.forget}`, { method: "DELETE" });
    notify("Borrada.");
    return loadQuality();
  }
  const resolve = event.target.closest("[data-resolve]");
  if (!resolve) return;
  if (!window.confirm("¿Ya está arreglado? Las respuestas con este problema dejan de mostrarse; si vuelve a pasar, aparece de nuevo.")) return;
  const done = await api("/quality/resolve", { method: "POST", json: { signal: resolve.dataset.resolve } });
  notify(`Marcado resuelto (${done.marked} respuestas).`);
  await loadQuality();
}

// ---------- Clients ----------
async function loadLeads() {
  const q = $("lead-search").value.trim();
  const leads = await api(`/leads${q ? `?q=${encodeURIComponent(q)}` : ""}`);
  const date = (value) => value ? new Date(value).toLocaleDateString("es-PY") : "";
  $("lead-rows").innerHTML = leads.length ? leads.map((l) => `
    <tr class="clickable" data-lead="${esc(l.id)}" title="Ver lo que busca y le gusta">
      <td>${esc(l.name || "Sin nombre")}</td>
      <td>${esc(l.phone || "")}</td>
      <td>${esc(l.intent)}</td>
      <td>${esc(STAGE_LABELS[l.stage] || l.stage)}</td>
      <td>${l.visits}</td>
      <td>${l.closed.map((c) => `${esc(c.code)} (${esc(STATUS_LABELS[c.status] || c.status)})`).join(", ")}</td>
      <td>${esc(date(l.last_contact_at || l.created_at))}</td>
    </tr>`).join("") : `<tr><td colspan="7" class="hint">Todavía no hay clientes. Aparecen solos cuando alguien le escribe al bot.</td></tr>`;
}

// ---------- Oportunidades: messages to quiet clients (RECOMMENDER.md, phase 3) ----------
const RULE_FIELDS = ["silence_days", "gap_days", "retry_days", "max_unanswered", "answer_days", "min_score", "start_hour",
  "end_hour", "daily_cap"];

async function loadSuggestions() {
  const rows = await api("/suggestions");
  $("suggestion-rows").innerHTML = rows.length ? rows.map(suggestionRow).join("")
    : `<tr><td colspan="3" class="hint">Todavía no hay sugerencias. Aparecen unos minutos después de que un cliente deja
       de escribir: la IA anota sus gustos y elige las propiedades que van con él.</td></tr>`;
}

function suggestionRow(r) {
  const day = (value) => new Date(value).toLocaleDateString("es-PY", { day: "2-digit", month: "2-digit" });
  const seen = r.last_seen ? `<div class="seen"><strong>${esc(r.last_seen.code)} · ${esc(r.last_seen.title)}</strong>
      <p class="hint">${r.last_seen.from ? "desde " : ""}${esc(money(r.last_seen.price, r.last_seen.currency))} · ${esc(r.last_seen.did)} el ${day(r.last_seen.when)}</p>
      <p class="hint">${esc(r.last_seen.about)}</p></div>` : `<span class="hint">Todavía no miró ninguna en detalle</span>`;
  const canSend = r.lead.consent === "opted_in";
  const buttons = canSend ? `<div class="suggest-buttons">${r.suggestions.map((s) => `
      <button type="button" class="btn small go" data-suggest="${esc(s.match_id)}" title="${esc(s.title)}">
        ${esc(s.code)}<span class="score">${s.score}</span></button>`).join("")}</div>`
    : `<span class="warn">No aceptó que le escribamos: no se le puede mandar.</span>`;
  const short = r.suggestions.every((s) => !s.reaches_score);
  const own = !canSend ? "" : r.waiting_for === "habló hace poco"
    ? `Si no vuelve a escribir, la mejor sale sola desde el ${day(r.on_its_own_from)}` : r.waiting_for
    ? `Sola todavía no: ${esc(r.waiting_for)}` : "La mejor puede salir sola en la próxima revisión (cada hora)";
  const score = canSend && short ? ` <span class="warn">(si llega a ${r.min_score} puntos; hoy ninguna llega)</span>` : "";
  return `<tr>
    <td><a href="#" data-open-lead="${esc(r.lead.id)}">${esc(r.lead.name || "Cliente sin nombre")}</a></td>
    <td>${seen}</td>
    <td>${buttons}${canSend ? `<div class="waiting">${own}${score}.</div>` : ""}</td></tr>`;
}

let suggesting = null;  // the suggestion open in the dialog
async function openSuggestion(matchId) {
  const s = await api(`/matches/${matchId}/preview`);
  suggesting = matchId;
  const p = s.property;
  $("suggest-title").textContent = `${p.code} para ${s.lead.name || "el cliente"}`;
  $("suggest-name").textContent = p.title;
  $("suggest-facts").textContent = [money(p.price, p.currency), p.stage === "en_pozo" ? "en pozo" : null,
    p.units ? `${p.units} unidades disponibles` : null, `puntaje de la IA ${s.score}/100`].filter(Boolean).join(" · ");
  $("suggest-about").textContent = p.about || "";
  $("suggest-photo").hidden = !p.photo;
  if (p.photo) $("suggest-photo").src = p.photo;
  $("suggest-why").textContent = s.for_agent || "";
  $("suggest-form").elements.text.value = s.text;
  $("suggest-send").textContent = `Enviar a ${(s.lead.name || "el cliente").split(" ")[0]}`;
  $("suggest-dialog").showModal();
}

async function sendSuggestion(event) {
  event.preventDefault();
  await api(`/matches/${suggesting}/send`, { method: "POST", json: { text: $("suggest-form").elements.text.value } });
  $("suggest-dialog").close();
  notify("Enviado: le llega por Telegram en menos de un minuto. Lo ves en «Enviados».");
  await loadOpportunities();
}


async function loadOpportunities() {
  run(loadSuggestions);
  const rules = await api("/outreach/settings");
  $("rule-automatic").checked = rules.automatic;
  for (const name of RULE_FIELDS) $("rules-form").elements[name].value = rules[name];
  const filter = $("opportunity-filter").value;
  const items = await api(`/opportunities?status=${filter}`);
  $("opportunity-list").innerHTML = items.length ? items.map(opportunityCard).join("")
    : `<p class="hint">${filter === "sent" ? "Todavía no se envió ningún mensaje." :
      "No hay mensajes para enviar. Aparecen solos cuando un cliente que aceptó deja de escribir y hay algo para contarle."}</p>`;
}

function opportunityCard(o) {
  const date = (value) => value ? new Date(value).toLocaleDateString("es-PY") : "";
  const listing = o.listing ? ` · <strong>${esc(o.listing.code)}</strong> ${esc(o.listing.title)}` : "";
  const reference = o.reference ? ` <span class="hint">(parecida a ${esc(o.reference.code)}, que le gustó)</span>` : "";
  const head = `<div><span class="kind ${esc(o.kind)}">${esc(KIND_LABELS[o.kind] || o.kind)}</span>
    <a href="#" data-open-lead="${esc(o.lead.id)}">${esc(o.lead.name || "Cliente sin nombre")}</a>${listing}${reference}</div>`;
  if (o.status === "sent") {
    return `<div class="opportunity">${head}<div class="sent-message">${esc(o.text)}</div>
      <div class="hint">Enviado el ${date(o.sent_at)} (${o.sent_by === "automatico" ? "automático" : "desde el panel"})
      · ${esc(OUTCOME_LABELS[o.outcome] || "Esperando respuesta")}</div></div>`;
  }
  const waiting = o.status === "queued";
  return `<div class="opportunity">${head}
    <div class="hint">${esc(OPPORTUNITY_STATUS[o.status] || o.status)}${o.edited ? " · editado" : ""}</div>
    <textarea data-text="${esc(o.id)}" ${waiting ? "disabled" : ""}>${esc(o.text)}</textarea>
    <div class="actions">
      <button type="button" class="btn primary" data-send="${esc(o.id)}" ${waiting ? "disabled" : ""}>Enviar</button>
      <button type="button" class="btn" data-save-text="${esc(o.id)}" ${waiting ? "disabled" : ""}>Guardar texto</button>
      <button type="button" class="btn ghost danger" data-dismiss-opportunity="${esc(o.id)}">Descartar</button>
      <input class="dismiss-reason" data-dismiss-reason="${esc(o.id)}" maxlength="300" placeholder="Motivo si lo descartás (opcional)">
    </div></div>`;
}

async function saveRules(event) {
  event?.preventDefault();
  const form = $("rules-form");
  const json = { automatic: $("rule-automatic").checked };
  for (const name of RULE_FIELDS) json[name] = Number(form.elements[name].value);
  await api("/outreach/settings", { method: "PUT", json });
  notify(json.automatic ? "Automático encendido: los mensajes salen solos dentro del horario." : "Reglas guardadas.");
}

async function onOpportunityClick(event) {
  const send = event.target.closest("[data-send]");
  const save = event.target.closest("[data-save-text]");
  const dismiss = event.target.closest("[data-dismiss-opportunity]");
  const lead = event.target.closest("[data-open-lead]");
  const text = (id) => document.querySelector(`textarea[data-text="${id}"]`).value;
  if (lead) { event.preventDefault(); return openProfile(lead.dataset.openLead); }
  if (save) await api(`/opportunities/${save.dataset.saveText}`, { method: "PUT", json: { text: text(save.dataset.saveText) } });
  if (send) {
    const area = document.querySelector(`textarea[data-text="${send.dataset.send}"]`);
    if (area.value !== area.defaultValue) {
      await api(`/opportunities/${send.dataset.send}`, { method: "PUT", json: { text: area.value } });
    }
    await api(`/opportunities/${send.dataset.send}/send`, { method: "POST" });
    notify("Listo: el mensaje sale en menos de un minuto.");
  }
  if (dismiss) {
    const reason = document.querySelector(`[data-dismiss-reason="${dismiss.dataset.dismissOpportunity}"]`).value.trim();
    await api(`/opportunities/${dismiss.dataset.dismissOpportunity}/dismiss`, { method: "POST", json: { reason: reason || null } });
  }
  if (save || send || dismiss) await loadOpportunities();
}

async function renderLeadOutreach(lead) {
  $("lead-outreach-mode").value = lead.outreach_mode;
  $("lead-cold").hidden = !lead.cold_at;
  const items = await api(`/leads/${lead.id}/opportunities`);
  const date = (value) => value ? new Date(value).toLocaleDateString("es-PY") : "";
  $("lead-opportunities").innerHTML = items.length ? items.map((o) => `
    <div class="sent-message"><span class="kind ${esc(o.kind)}">${esc(KIND_LABELS[o.kind] || o.kind)}</span>
      ${esc(OPPORTUNITY_STATUS[o.status] || o.status)}${o.sent_at ? ` el ${date(o.sent_at)}` : ""}
      ${o.outcome ? ` · <strong>${esc(OUTCOME_LABELS[o.outcome])}</strong>` : ""}<div class="hint">${esc(o.text)}</div></div>`).join("")
    : `<p class="hint">Todavía no le escribimos por nuestra cuenta.</p>`;
}

// ---------- Resultados: how the recommender is doing (RECOMMENDER.md, phase 4) ----------
const percent = (value) => value === null || value === undefined ? "—" : `${Math.round(value * 100)}%`;
const usd = (value) => `USD ${Number(value || 0).toFixed(2)}`;
const PURPOSE_LABELS = { chat: "Chat con clientes", fotos: "Fotos de propiedades", fotos_cliente: "Fotos de clientes",
  notas: "Anotador de gustos", juez: "Juez de sugerencias" };

async function loadResults() {
  const r = await api(`/metrics?days=${$("results-days").value}`);
  const m = r.messages, a = r.agents, c = r.cost;
  const kinds = Object.entries(m.by_kind).map(([kind, k]) =>
    `<tr><td>${esc(KIND_LABELS[kind] || kind)}</td><td>${k.sent}</td><td>${percent(k.answer_rate)}</td></tr>`).join("");
  const purposes = Object.entries(c.by_purpose).map(([p, v]) => `<li>${esc(PURPOSE_LABELS[p] || p)}: ${usd(v)}</li>`).join("")
    || "<li>Todavía nada.</li>";
  const budget = c.background_budget ? `${usd(c.background_today)} de ${usd(c.background_budget)} por día` : `${usd(c.background_today)} (sin límite)`;
  $("results-cards").innerHTML = `
    <div class="card"><h3>Mensajes a clientes callados</h3>
      <p class="metric">${m.sent} <span>enviados (${m.automatic} automáticos) · ${m.waiting} esperando</span></p>
      <p>Respondieron: <strong>${percent(m.answer_rate)}</strong> · Pidieron visita: <strong>${percent(m.visit_rate)}</strong>
        · Pidieron que no les escribamos: <strong>${percent(m.opt_out_rate)}</strong></p>
      <table class="leads"><thead><tr><th>Tipo</th><th>Enviados</th><th>Respondieron</th></tr></thead><tbody>${kinds}</tbody></table>
      <p class="hint">Como segunda opción (para aprender): ${m.explored.sent} enviados, ${m.explored.answered} respondidos.</p></div>
    <div class="card"><h3>Opinión de los asesores</h3>
      <p class="metric">👍 ${a.up} <span>· 👎 ${a.down}</span></p>
      <p>Cuando la IA dio ${a.judge_bar} o más: <strong>${percent(a.up_rate_judge_high)}</strong> de 👍.
        Cuando dio menos: <strong>${percent(a.up_rate_judge_low)}</strong> de 👍.</p>
      <p class="hint">Si los dos números se parecen, la IA no está distinguiendo como los asesores: conviene correr el examen
        (scripts/judge_exam.py) y calibrar (scripts/calibrate_matching.py).</p></div>
    <div class="card"><h3>Trabajo de la IA</h3>
      <p>Parejas evaluadas: <strong>${r.work.judged}</strong> · Sugeridas ahora: <strong>${r.work.suggested_now}</strong>
        · Notas de gustos tomadas: <strong>${r.work.notes_taken}</strong></p></div>
    <div class="card"><h3>Costo de la IA</h3>
      <p class="metric">${usd(c.total)} <span>en el período · hoy ${usd(c.today)}</span></p>
      <p>Trabajo de fondo hoy: <strong>${budget}</strong>. Si se pasa, se pausa hasta mañana y se avisa al asesor; el chat nunca se pausa.</p>
      <ul>${purposes}</ul>
      ${c.unpriced_calls ? `<p class="hint">${c.unpriced_calls} llamadas a modelos sin precio cargado (no suman al total).</p>` : ""}</div>
    ${rankerCard(r.ranker)}`;
  $("ranker-train").addEventListener("click", () => run(async () => {
    const s = await api("/ranker/train", { method: "POST" });
    notify(s.trained ? "Listo: se entrenó una versión nueva." : "Todavía no hay datos suficientes para entrenarlo.");
    await loadResults();
  }));
}

// What the system learned (RECOMMENDER.md, phase 5): the trained ranker, and whether it already orders the suggestions.
function rankerCard(k) {
  const model = k.active || k.shadow;
  const total = k.labels.human + k.labels.judge;
  const state = !k.enabled ? "Apagado (RANKER_ENABLED=false): ordenan los pesos a mano."
    : model ? model.reason
    : `Todavía no hay ninguno entrenado: hacen falta al menos ${k.labels.min_rows} decisiones con resultado (hay ${total}).`;
  const weighs = model && model.metrics.importance && model.metrics.importance.length
    ? `<p>Lo que más pesa en su orden: ${model.metrics.importance.map((i) => esc(i.name)).join(", ")}.</p>` : "";
  return `<div class="card"><h3>Lo que aprendió el sistema</h3>
      <p class="metric">${k.active ? `Ordenador v${k.active.version}` : "Pesos a mano"} <span>ordenan las sugerencias</span></p>
      <p>${esc(state)}</p>${weighs}
      <p class="hint">Aprende de ${k.labels.human} 👍/👎 y respuestas de clientes, y de ${k.labels.judge} veredictos del juez
        (valen menos). Se entrena solo una vez por día y reemplaza a los pesos a mano solo si con los casos más nuevos ordena
        claramente mejor; si después deja de hacerlo, vuelven los pesos a mano.</p>
      <button type="button" class="btn small" id="ranker-train">Entrenar ahora</button></div>`;
}

// ---------- Client profile: taste notes (RECOMMENDER.md, phase 1) ----------
let profileLead = null;
let correcting = null;  // note being corrected in the form (null = adding a new one)

async function openProfile(leadId) {
  profileLead = leadId;
  resetNoteForm();
  await refreshProfile();
  $("profile-dialog").showModal();
}

async function refreshProfile() {
  const p = await api(`/leads/${profileLead}/profile`);
  const date = (value) => value ? new Date(value).toLocaleDateString("es-PY") : "";
  $("profile-title").textContent = p.lead.name || "Cliente sin nombre";
  const consent = CONSENT_LABELS[p.lead.consent] +
    (p.lead.consent_at ? ` (${date(p.lead.consent_at)}: «${p.lead.consent_evidence || ""}»)` : "");
  $("profile-meta").textContent = [p.lead.phone, p.lead.language === "pt" ? "escribe en portugués" : "", consent]
    .filter(Boolean).join(" · ");
  const groups = Object.keys(CATEGORY_LABELS).map((category) => {
    const notes = p.notes.filter((n) => n.category === category);
    return notes.length ? `<div class="note-group"><h4>${CATEGORY_LABELS[category]}</h4>${notes.map(noteRow).join("")}</div>` : "";
  }).join("");
  $("profile-notes").innerHTML = groups ||
    `<p class="hint">Todavía no hay notas: aparecen solas unos minutos después de que termina una conversación.</p>`;
  $("profile-signals").innerHTML = p.signals.length ? p.signals.map((s) => `
    <div class="signal"><div><strong>${esc(s.code)}</strong> ${esc(s.title)}
      <div class="hint">${Object.entries(s.done).map(([kind, count]) => `${esc(SIGNAL_LABELS[kind] || kind)}${count > 1 ? ` ×${count}` : ""}`).join(", ")}</div>
      ${s.details.length ? `<div class="quote">${s.details.map((d) => `«${esc(d)}»`).join(" ")}</div>` : ""}</div></div>`).join("")
    : `<p class="hint">Todavía no pidió detalles, fotos ni visitas de ninguna propiedad.</p>`;
  await renderLeadOutreach(p.lead);
  await renderLeadMatches();
  $("profile-history").innerHTML = p.history.length ? p.history.map((n) => `
    <div class="note"><div>${esc(n.text)} <span class="hint">(${n.status === "reemplazada" ? "reemplazada" : "quitada"})</span></div></div>`).join("")
    : `<p class="hint">Ninguna todavía.</p>`;
}

function scoreBadge(m) {
  const score = m.judge_score !== null ? `${m.judge_score}/100` : `afinidad ${Math.round(Math.max(m.taste, 0) * 100)}%`;
  return `<span class="score ${esc(m.status)}" title="${esc(MATCH_LABELS[m.status] || m.status)}">${esc(score)}</span>`;
}

function matchBody(m) {
  const why = m.for_agent ? `<div class="why">${esc(m.for_agent)}</div>` : (m.closest_notes.length
    ? `<div class="hint">Más cerca de: ${m.closest_notes.slice(0, 3).map((n) => esc(n.text)).join("; ")}</div>` : "");
  const verdicts = m.verdicts.length ? `<div class="verdicts">${m.verdicts.map((v) =>
    `<span class="verdict ${esc(v.meets)}" title="${esc(v.detail || "")}">${VERDICT_MARKS[v.meets] || "?"} ${esc(v.text)}</span>`).join("")}</div>` : "";
  return why + verdicts + alsoKnown(m);
}

// Phase 5: what other clients did and what the photos look like. Only counts: never another client's name or chat.
function alsoKnown(m) {
  const said = [];
  const crowd = m.crowd;
  if (crowd && crowd.clients) {
    const did = crowd.score > 0.2 ? "se interesaron" : crowd.score < -0.2 ? "la descartaron" : "la vieron, con opiniones divididas";
    said.push(`${crowd.clients} clientes con gustos parecidos ${did}`);
  }
  if (crowd && crowd.also_liked && crowd.because_of) {
    said.push(`a ${crowd.also_liked} clientes que les gustó ${esc(crowd.because_of)} también les gustó esta`);
  }
  if (m.looks_like) said.push(`por las fotos se parece a ${esc(m.looks_like)}, que le gustó`);
  return said.length ? `<div class="hint">${said.join(" · ")}.</div>` : "";
}

// An agent's 👍 / 👎 on a suggestion: the labels the recommender learns from (RECOMMENDER.md, phase 4).
function feedbackButtons(m) {
  if (m.agent_label === "up") return `<span class="hint">👍 Le sirve, según un asesor</span>`;
  return `<span class="feedback">
    <button type="button" class="btn small" data-up="${esc(m.id)}" title="Le sirve: se le puede ofrecer">👍</button>
    <button type="button" class="btn small" data-down="${esc(m.id)}" title="No es para este cliente">👎</button></span>`;
}

function reasonRow(m) {
  return `<div class="reason-row" data-reason-for="${esc(m.id)}" hidden>
    <input maxlength="300" placeholder="¿Por qué no? (opcional: queda como nota en su perfil)">
    <button type="button" class="btn small primary" data-confirm-down="${esc(m.id)}">No es para él</button></div>`;
}

async function onMatchClick(event, refresh) {
  const up = event.target.closest("[data-up]");
  const down = event.target.closest("[data-down]");
  const confirm = event.target.closest("[data-confirm-down]");
  if (up) {
    await api(`/matches/${up.dataset.up}/feedback`, { method: "POST", json: { label: "up" } });
    notify("Anotado: se le puede ofrecer.");
    await refresh();
  }
  if (down) {
    const row = document.querySelector(`[data-reason-for="${down.dataset.down}"]`);
    row.hidden = !row.hidden;
    if (!row.hidden) row.querySelector("input").focus();
  }
  if (confirm) {
    const reason = document.querySelector(`[data-reason-for="${confirm.dataset.confirmDown}"] input`).value.trim();
    await api(`/matches/${confirm.dataset.confirmDown}/feedback`, { method: "POST", json: { label: "down", reason: reason || null } });
    notify(reason ? "Anotado, y el motivo quedó en su perfil." : "Anotado: no se le ofrece.");
    await refresh();
    if (reason && profileLead) await refreshProfile();
  }
}

async function renderLeadMatches() {
  const matches = await api(`/leads/${profileLead}/matches`);
  $("profile-matches").innerHTML = matches.length ? matches.map((m) => `
    <div class="match"><div class="match-head"><div><strong>${esc(m.property.code)}</strong> ${esc(m.property.title)}
      · ${esc(money(m.property.price, m.property.currency))} ${scoreBadge(m)}</div>
      <span>${m.status === "rejected" ? "" : `<button type="button" class="btn small" data-message="${esc(m.id)}">Ver mensaje</button>`}
      ${feedbackButtons(m)}</span></div>
      ${matchBody(m)}${reasonRow(m)}</div>`).join("")
    : `<p class="hint">Todavía no hay sugerencias: aparecen cuando hay notas de sus gustos y propiedades que vayan con ellos.</p>`;
}

async function renderListingMatches(propertyId) {
  const matches = await api(`/properties/${propertyId}/matches`);
  $("listing-match-rows").innerHTML = matches.length ? matches.map((m) => `
    <div class="match"><div class="match-head"><div><a href="#" data-open-lead="${esc(m.lead.id)}">${esc(m.lead.name || "Cliente sin nombre")}</a>
      ${scoreBadge(m)} <span class="hint">${esc(CONSENT_LABELS[m.lead.consent] || "")}</span></div>
      <span>${m.lead.consent === "opted_in" ? `<button type="button" class="btn small" data-message="${esc(m.id)}">Ver mensaje</button>` : ""}
      ${feedbackButtons(m)}</span></div>
      ${matchBody(m)}${reasonRow(m)}</div>`).join("")
    : `<p class="hint">Todavía no hay clientes para esta propiedad.</p>`;
}

function noteRow(n) {
  const quote = n.quote ? `<div class="quote">${n.origin === "dijo" ? `«${esc(n.quote)}»` : esc(n.quote)}</div>` : "";
  const repeated = n.times_confirmed > 1 ? ` · lo repitió ${n.times_confirmed} veces` : "";
  return `<div class="note"><div>${esc(n.text)} <span class="badge origin-${esc(n.origin)}">${esc(ORIGIN_LABELS[n.origin] || n.origin)}</span>
      ${quote}<div class="hint">${new Date(n.last_confirmed_at).toLocaleDateString("es-PY")}${repeated}</div></div>
    <div class="note-actions">
      <button type="button" class="btn small" data-correct="${esc(n.id)}" data-category="${esc(n.category)}" data-text="${esc(n.text)}">Corregir</button>
      <button type="button" class="btn small ghost danger" data-remove="${esc(n.id)}">Quitar</button>
    </div></div>`;
}

function resetNoteForm() {
  correcting = null;
  $("note-form").reset();
  $("note-submit").textContent = "Agregar";
}

async function saveNote(event) {
  event.preventDefault();
  const form = $("note-form");
  const json = { category: form.elements.category.value, text: form.elements.text.value.trim() };
  if (correcting) await api(`/notes/${correcting}`, { method: "PUT", json });
  else await api(`/leads/${profileLead}/notes`, { method: "POST", json });
  resetNoteForm();
  await refreshProfile();
}

// ---------- Wiring ----------
function debounce(fn, ms = 300) {
  let timer;
  return () => { clearTimeout(timer); timer = setTimeout(() => run(fn), ms); };
}

// Agenda, advisors, answers, rules and test are previews: static pages with nothing to load or save yet.
const TAB_LOADERS = { properties: loadProperties, leads: loadLeads, offers: loadOffers, opportunities: loadOpportunities,
  results: loadResults, quality: loadQuality };
const TAB_NAMES = [...document.querySelectorAll(".tab")].map((t) => t.dataset.tab);

function showTab(name) {
  document.querySelectorAll(".tab").forEach((t) => t.classList.toggle("active", t.dataset.tab === name));
  document.querySelectorAll("main > section[id^='tab-']").forEach((s) => { s.hidden = s.id !== `tab-${name}`; });
  history.replaceState(null, "", name === "properties" ? location.pathname : `#${name}`);  // a link can open a tab
  if (TAB_LOADERS[name]) run(TAB_LOADERS[name]);
}

let toastTimer;
function previewOnly() {
  const toast = $("demo-toast");
  toast.textContent = "Vista previa: esta parte todavía no guarda ni envía nada.";
  toast.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { toast.hidden = true; }, 2500);
}

document.querySelectorAll(".tab").forEach((t) => t.addEventListener("click", () => showTab(t.dataset.tab)));
$("quality-days").addEventListener("change", () => run(loadQuality));
$("tab-quality").addEventListener("click", (event) => run(() => onQualityClick(event)));
$("tab-quality").addEventListener("submit", (event) => run(() => onLearnedSave(event)));
$("close-chat").addEventListener("click", () => $("chat-dialog").close());
document.querySelectorAll("[data-demo]").forEach((b) => b.addEventListener("click", previewOnly));
document.querySelector(".composer input").addEventListener("keydown", (e) => { if (e.key === "Enter") previewOnly(); });
$("panel-key").value = panelKey();
$("panel-key").addEventListener("change", () => {
  try { localStorage.setItem("panel_key", $("panel-key").value); } catch { /* private window: key lasts this page only */ }
  notify("");
  run(loadProperties);
});
$("new-property").addEventListener("click", () => openEditor(null));
$("close-editor").addEventListener("click", () => $("editor").close());
$("property-form").addEventListener("submit", (event) => run(() => save(event)));
$("property-form").elements.stage.addEventListener("change", updateStage);
$("geocode-btn").addEventListener("click", () => run(geocode));
$("geocode-q").addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); run(geocode); } });
$("clear-pin").addEventListener("click", clearPin);
$("photo-sections").addEventListener("click", (event) => run(() => onPhotoClick(event)));
$("photo-sections").addEventListener("change", (event) => run(() => onPhotoChange(event)));
$("photo-reviewed").addEventListener("click", () => run(async () => {
  photoData = await api(`/properties/${editing.id}/photos/reviewed`, { method: "POST" });
  renderPhotoSections();
  notify("Listo: quedaron revisadas.");
  await loadProperties();
}));
$("property-form").elements.project_id.addEventListener("change", renderUnits);
$("unit-filter").addEventListener("change", renderUnits);
$("add-unit").addEventListener("click", () => openUnit(null));
$("unit-rows").addEventListener("change", (event) => {
  const select = event.target.closest("[data-unit-status]");
  if (select) run(() => changeUnitStatus(select.closest("tr").dataset.unit, select.value));
});
$("unit-rows").addEventListener("click", (event) => {
  const row = event.target.closest("[data-edit-unit]")?.closest("tr");
  if (row) openUnit(editing.units.find((u) => u.id === row.dataset.unit));
});
$("unit-form").addEventListener("submit", (event) => run(() => saveUnit(event)));
$("unit-cancel").addEventListener("click", () => $("unit-dialog").close());
$("unit-remove").addEventListener("click", () => run(removeUnit));
$("open-projects").addEventListener("click", () => run(openProjects));
$("close-projects").addEventListener("click", () => $("project-dialog").close());
$("new-project").addEventListener("click", () => openProject(null));
$("project-back").addEventListener("click", showProjectList);
$("project-list").addEventListener("click", (event) => run(() => onProjectClick(event)));
$("project-typology-rows").addEventListener("click", (event) => run(() => onProjectClick(event)));
$("project-form").addEventListener("submit", (event) => run(() => saveProject(event)));
$("new-typology").addEventListener("click", () => {
  $("project-dialog").close();
  openEditor(null, { project_id: projectEditing.id });
});
$("status-filter").addEventListener("change", () => run(loadProperties));
$("property-search").addEventListener("input", debounce(loadProperties));
$("lead-search").addEventListener("input", debounce(loadLeads));
$("lead-rows").addEventListener("click", (event) => {
  const row = event.target.closest("tr[data-lead]");
  if (row) run(() => openProfile(row.dataset.lead));
});
$("close-profile").addEventListener("click", () => $("profile-dialog").close());
$("profile-matches").addEventListener("click", (event) => {
  const message = event.target.closest("[data-message]");
  if (message) run(() => openSuggestion(message.dataset.message));
  else run(() => onMatchClick(event, renderLeadMatches));
});
$("suggestion-rows").addEventListener("click", (event) => {
  const lead = event.target.closest("[data-open-lead]");
  if (lead) { event.preventDefault(); run(() => openProfile(lead.dataset.openLead)); }
  const suggestion = event.target.closest("[data-suggest]");
  if (suggestion) run(() => openSuggestion(suggestion.dataset.suggest));
});
$("suggest-form").addEventListener("submit", (event) => run(() => sendSuggestion(event)));
$("suggest-cancel").addEventListener("click", () => $("suggest-dialog").close());
$("listing-match-rows").addEventListener("click", (event) => {
  run(() => onMatchClick(event, () => renderListingMatches(editing.id)));
  const lead = event.target.closest("[data-open-lead]");
  if (lead) { event.preventDefault(); run(() => openProfile(lead.dataset.openLead)); }
  const message = event.target.closest("[data-message]");
  if (message) run(() => openSuggestion(message.dataset.message));
});
$("opportunity-list").addEventListener("click", (event) => run(() => onOpportunityClick(event)));
$("offer-list").addEventListener("click", (event) => run(() => onOfferClick(event)));
$("offer-list").addEventListener("submit", (event) => run(() => onDraftFill(event)));
$("offer-filter").addEventListener("change", () => run(loadOffers));
$("opportunity-filter").addEventListener("change", () => run(loadOpportunities));
$("results-days").addEventListener("change", () => run(loadResults));
$("rules-form").addEventListener("submit", (event) => run(() => saveRules(event)));
$("rule-automatic").addEventListener("change", () => run(saveRules));
$("lead-outreach-mode").addEventListener("change", () => run(async () => {
  await api(`/leads/${profileLead}/outreach`, { method: "PUT", json: { mode: $("lead-outreach-mode").value } });
  notify("Guardado.");
}));
$("lead-warm").addEventListener("click", () => run(async () => {
  await api(`/leads/${profileLead}/outreach`, { method: "PUT", json: { mode: $("lead-outreach-mode").value, warm_again: true } });
  await refreshProfile();
}));
$("note-form").addEventListener("submit", (event) => run(() => saveNote(event)));
$("profile-notes").addEventListener("click", (event) => {
  const correct = event.target.closest("[data-correct]");
  const remove = event.target.closest("[data-remove]");
  if (correct) {
    correcting = correct.dataset.correct;
    $("note-form").elements.category.value = correct.dataset.category;
    $("note-form").elements.text.value = correct.dataset.text;
    $("note-submit").textContent = "Guardar corrección";
    $("note-form").elements.text.focus();
  } else if (remove) {
    run(async () => { await api(`/notes/${remove.dataset.remove}`, { method: "DELETE" }); await refreshProfile(); });
  }
});
$("buyer-search").addEventListener("input", debounce(renderBuyers));
$("buyer-cancel").addEventListener("click", () => $("buyer-dialog").close());
$("buyer-none").addEventListener("click", () => run(async () => {
  $("buyer-dialog").close();
  await setStatus(buyerContext.item, buyerContext.status, null);
}));

const startTab = location.hash.slice(1);
showTab(TAB_NAMES.includes(startTab) ? startTab : "properties");
run(refreshOfferCount);  // the tab shows how many offers wait for a decision
