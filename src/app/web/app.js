const state = { listings: [], operation: "", type: "", circles: new Map() };
const grid = document.getElementById("grid");
const count = document.getElementById("count");
const detail = document.getElementById("detail");
const detailBody = document.getElementById("detail-body");

const TYPE_LABELS = { casa: "Casa", departamento: "Departamento", duplex: "Dúplex", terreno: "Terreno", quinta: "Quinta",
  local: "Local", oficina: "Oficina", deposito: "Depósito", estancia: "Estancia" };
const OPERATION_LABELS = { venta: "Venta", alquiler: "Alquiler", alquiler_temporal: "Alquiler temporal" };
const MONTHS = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre",
  "noviembre", "diciembre"];
const pozo = (item) => item.stage === "en_pozo";

const PIN = `<svg width="14" height="14" viewBox="0 0 24 24" aria-hidden="true"><path fill="currentColor" d="M12 2a7 7 0 0 0-7 7c0 5 7 13 7 13s7-8 7-13a7 7 0 0 0-7-7zm0 9.5A2.5 2.5 0 1 1 12 6.5a2.5 2.5 0 0 1 0 5z"/></svg>`;
const escapeHtml = (value) => String(value ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const thousands = (n) => Math.round(n).toLocaleString("es-PY");

function formatPrice(item) {
  const amount = item.currency === "PYG" ? `Gs. ${thousands(item.price)}` : `USD ${thousands(item.price)}`;
  return item.operation === "venta" ? amount : `${amount} / mes`;
}

function formatArea(m2) {
  return m2 >= 10000 ? `${(m2 / 10000).toLocaleString("es-PY", { maximumFractionDigits: 1 })} ha` : `${thousands(m2)} m²`;
}

function delivery(item) {
  if (!item.delivery_date) return "En pozo";
  const [year, month] = item.delivery_date.split("-");
  return `En pozo · entrega ${MONTHS[Number(month) - 1]} ${year}`;
}

function specs(item) {
  const parts = [];
  if (pozo(item)) parts.push(delivery(item));
  if (item.bedrooms) parts.push(`${item.bedrooms} dorm.`);
  if (item.bathrooms) parts.push(`${item.bathrooms} baños`);
  if (item.built_area_m2) parts.push(`${formatArea(item.built_area_m2)} construidos`);
  if (item.land_area_m2) parts.push(`${formatArea(item.land_area_m2)} de terreno`);
  return parts;
}

// Drawn placeholder used until real photos are added in src/app/web/photos/<CODE>.jpg
function placeholder(item) {
  const palettes = { terreno: ["#7fb069", "#d6c28f"], quinta: ["#4f8a5b", "#a7c957"], casa: ["#8fb8de", "#f2d0a4"],
    departamento: ["#9aa5b1", "#c9d6df"], duplex: ["#a3c4bc", "#f4e4ba"] };
  const [sky, ground] = palettes[item.type] || ["#9fb3c8", "#e3d5b8"];
  const shapes = {
    terreno: `<path d="M0 190 L400 150 L400 300 L0 300Z" fill="${ground}"/><path d="M40 260 L360 175 M90 290 L400 205 M0 230 L300 160" stroke="#fff" stroke-opacity=".5" stroke-width="3" stroke-dasharray="10 8"/>`,
    quinta: `<rect y="200" width="400" height="100" fill="${ground}"/><circle cx="80" cy="170" r="45" fill="#2f6b3a"/><circle cx="330" cy="175" r="38" fill="#2f6b3a"/><rect x="160" y="150" width="110" height="70" fill="#fff8ec"/><path d="M150 152 L215 110 L280 152Z" fill="#b5523b"/>`,
    departamento: `<rect y="230" width="400" height="70" fill="#7d8a96"/><rect x="120" y="60" width="160" height="200" fill="#eef2f5"/>${[0, 1, 2, 3, 4].map((r) => [0, 1, 2].map((c) => `<rect x="${138 + c * 46}" y="${78 + r * 34}" width="30" height="20" fill="#6c8eb3"/>`).join("")).join("")}`,
  };
  const house = `<rect y="215" width="400" height="85" fill="${ground}"/><rect x="120" y="145" width="160" height="90" fill="#fffaf0"/><path d="M105 150 L200 85 L295 150Z" fill="#b5523b"/><rect x="185" y="185" width="32" height="50" fill="#7a5235"/><rect x="138" y="168" width="30" height="24" fill="#6c8eb3"/><rect x="232" y="168" width="30" height="24" fill="#6c8eb3"/>`;
  const svg = `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 400 300"><rect width="400" height="300" fill="${sky}"/>${shapes[item.type] || house}</svg>`;
  return `data:image/svg+xml;charset=utf-8,${encodeURIComponent(svg)}`;
}

const cover = (item) => item.photos[0] || placeholder(item);

// Same rule as the bot: buying or renting shows finished listings; investing shows en pozo and finished ones for sale.
function matchesOperation(item) {
  if (!state.operation) return true;
  if (state.operation === "inversion") return item.operation === "venta";
  return item.operation === state.operation && !pozo(item);
}

function visible() {
  return state.listings.filter((item) => matchesOperation(item) && (!state.type || item.type === state.type));
}

function render() {
  const items = visible();
  count.textContent = `${items.length} ${items.length === 1 ? "propiedad" : "propiedades"}`;
  grid.innerHTML = items.map((item) => `
    <article class="card" id="card-${escapeHtml(item.code)}">
      <div class="card-media" data-open="${escapeHtml(item.code)}">
        <img src="${escapeHtml(cover(item))}" alt="${escapeHtml(item.title)}" loading="lazy">
        <span class="badge">${escapeHtml(TYPE_LABELS[item.type] || item.type)} · ${escapeHtml(pozo(item) ? "En pozo" : OPERATION_LABELS[item.operation])}</span>
      </div>
      <div class="card-body">
        <div class="price">${escapeHtml(formatPrice(item))}</div>
        <h3 class="title" data-open="${escapeHtml(item.code)}">${escapeHtml(item.title)}</h3>
        <div class="reference">${PIN}${escapeHtml(item.location_reference || [item.neighborhood, item.city].filter(Boolean).join(", "))}</div>
        <div class="specs">${specs(item).map((s) => `<span>${escapeHtml(s)}</span>`).join("")}</div>
        <div class="code">Código ${escapeHtml(item.code)}</div>
        <div class="card-actions">
          <a class="btn btn-telegram" href="${escapeHtml(item.telegram_url)}" target="_blank" rel="noopener">Consultar por Telegram</a>
          <button class="btn btn-ghost" data-open="${escapeHtml(item.code)}">Ver</button>
        </div>
      </div>
    </article>`).join("");
  drawMap(items);
}

let map;
function drawMap(items) {
  if (!window.L) return;
  if (!map) {
    map = L.map("map", { scrollWheelZoom: false }).setView([-25.5, -56.5], 7);
    L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", { maxZoom: 17, attribution: "&copy; OpenStreetMap" }).addTo(map);
  }
  state.circles.forEach((circle) => circle.remove());
  state.circles.clear();
  const bounds = [];
  for (const item of items) {
    const loc = item.approximate_location;
    if (!loc) continue;
    // The area circle is true to scale (invisible when zoomed out); the dot keeps a fixed size so it is always clickable.
    const area = L.circle([loc.latitude, loc.longitude], { radius: loc.radius_m, color: "#0f4c5c", weight: 1, fillOpacity: 0.2 });
    const dot = L.circleMarker([loc.latitude, loc.longitude], { radius: 8, color: "#fff", weight: 2, fillColor: "#0f4c5c", fillOpacity: 1 })
      .bindTooltip(`${item.title} · ${formatPrice(item)}`);
    const group = L.featureGroup([area, dot]).addTo(map);
    group.on("click", () => openDetail(item.code));
    group.on("mouseover", () => document.getElementById(`card-${item.code}`)?.classList.add("highlight"));
    group.on("mouseout", () => document.getElementById(`card-${item.code}`)?.classList.remove("highlight"));
    state.circles.set(item.code, group);
    bounds.push([loc.latitude, loc.longitude]);
  }
  if (bounds.length) map.fitBounds(bounds, { padding: [40, 40], maxZoom: 12 });
}

async function openDetail(code) {
  const response = await fetch(`/api/v1/public/listings/${encodeURIComponent(code)}`);
  if (!response.ok) return;
  const item = await response.json();
  const photos = item.photos.length ? item.photos : [placeholder(item)];
  detailBody.innerHTML = `
    <div class="gallery ${photos.length === 1 ? "single" : ""}">
      <img src="${escapeHtml(photos[0])}" alt="${escapeHtml(item.title)}">
      ${photos.length > 1 ? `<div class="side">${photos.slice(1, 3).map((p) => `<img src="${escapeHtml(p)}" alt="">`).join("")}</div>` : ""}
    </div>
    <div class="detail-content">
      <div class="price">${escapeHtml(formatPrice(item))}</div>
      <h2>${escapeHtml(item.title)}</h2>
      <div class="reference">${PIN}${escapeHtml(item.location_reference || item.city)}</div>
      <div class="specs">${specs(item).map((s) => `<span>${escapeHtml(s)}</span>`).join("")}</div>
      ${item.description ? `<p>${escapeHtml(item.description)}</p>` : ""}
      ${item.amenities?.length ? `<div class="amenities">${item.amenities.map((a) => `<span>${escapeHtml(a)}</span>`).join("")}</div>` : ""}
      ${item.approximate_location ? `<div id="detail-map" class="detail-map"></div><p class="detail-note">La ubicación en el mapa es aproximada. El asesor comparte la dirección exacta al coordinar la visita.</p>` : ""}
      <div class="card-actions">
        <a class="btn btn-telegram" href="${escapeHtml(item.telegram_url)}" target="_blank" rel="noopener">Consultar por Telegram sobre esta propiedad</a>
      </div>
      <div class="code">Código ${escapeHtml(item.code)}</div>
    </div>`;
  detail.showModal();
  const loc = item.approximate_location;
  if (loc && window.L) {
    const small = L.map("detail-map", { scrollWheelZoom: false }).setView([loc.latitude, loc.longitude], 14);
    L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", { maxZoom: 17, attribution: "&copy; OpenStreetMap" }).addTo(small);
    L.circle([loc.latitude, loc.longitude], { radius: loc.radius_m, color: "#0f4c5c", weight: 2, fillOpacity: 0.25 }).addTo(small);
  }
}

document.addEventListener("click", (event) => {
  const opener = event.target.closest("[data-open]");
  if (opener) openDetail(opener.dataset.open);
});
document.getElementById("detail-close").addEventListener("click", () => detail.close());
detail.addEventListener("click", (event) => { if (event.target === detail) detail.close(); });

for (const [containerId, key, attr] of [["operation-filter", "operation", "operation"], ["type-filter", "type", "type"]]) {
  document.getElementById(containerId).addEventListener("click", (event) => {
    const button = event.target.closest("button");
    if (!button) return;
    state[key] = button.dataset[attr];
    button.parentElement.querySelectorAll("button").forEach((b) => b.classList.toggle("active", b === button));
    render();
  });
}

async function start() {
  const [site, listings] = await Promise.all([
    fetch("/api/v1/public/site").then((r) => r.json()),
    fetch("/api/v1/public/listings").then((r) => r.json()),
  ]);
  document.getElementById("agency-name").textContent = site.agency_name;
  document.title = `${site.agency_name} · Propiedades en Paraguay`;
  document.getElementById("header-telegram").href = site.telegram_url;
  state.listings = listings;
  render();
}

start().catch(() => { count.textContent = "No se pudieron cargar las propiedades. Intentá de nuevo en un momento."; });
