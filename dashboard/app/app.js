// OpenReporting — Dashboard einer Gesellschaft.
//
// Statisch und für alle Mandanten gleich. Zahlen und Konfiguration kommen aus
// einem dashboard.json (geschrieben von pipeline/build_dashboard.py), das der
// Lader in index.html vorher nach window.__OPENREPORTING_PAYLOAD__ legt.
// Schema: { schema, tenant_id, entity, data: {months, annual, years}, config }.

const P = window.__OPENREPORTING_PAYLOAD__;
const C = P.config;
// Bucket-IDs je UKV-Bereich (cogs/gad/sal/ops/dev), ihre Bezeichnungen und die
// zugeordneten Kostenstellen (cogs/gad/sal/ops/prd) — aus tenant.json.
const BKT = C.buckets;
const LBL = C.bucket_labels;
const CODES = C.bucket_codes;

(function applyTenant() {
  document.title = C.company_name + ' – Financial Dashboard';
  const css = document.documentElement.style;
  css.setProperty('--navy', C.branding.secondary_color);
  css.setProperty('--orange', C.branding.primary_color);
  // company_h1 ist bereits HTML-escaped bzw. bewusst gestaltetes HTML aus
  // tenant.json (branding.company_name_html).
  document.getElementById('companyTitle').innerHTML = C.company_h1 + ' – Financial Dashboard';
  const swap = (id, html) => {
    const el = document.getElementById(id);
    if (!el) return;
    if (html) el.outerHTML = html; else el.remove();
  };
  swap('variantBanner', C.variant_banner_html);
  swap('entityNav', C.entity_nav_html);
  document.getElementById('buildMeta').textContent =
    C.company_name + ' · zuletzt aktualisiert: ' + C.build_time;
})();

const DATA = P.data;

// UKV-Sachkosten-Zuordnung (#3.2 + #2.2) — vom Admin-Frontend konfigurierbar.
// Pro Bucket eine geordnete Liste der Position-Keys. Material wurde durch
// die SKR03-Splittung (5100 → Prototyping, Rest → Serie) zu zwei normalen
// Positionen — kein Sonder-Renderer mehr.
const UKV_SACH       = C.ukv_sach;
const UKV_POS_LABELS = C.ukv_pos_labels;
// Material-Positions-Keys mandantengetrieben (id → Label): eine oder mehrere
// Positionen (z. B. Serie + Prototyping). Dashboard
// iteriert diese Liste statt hardcoded material*-Keys.
const MATERIAL_KEYS   = C.material_keys;
const MATERIAL_LABELS = C.material_labels;
// Feature-Flags aus tenant.json — steuern optionale Dashboard-Sektionen
// (forschungszulage, plan_comparison, forecast, …). Kein Sonderfall aus
// Datenpräsenz mehr; der Admin entscheidet bewusst.
const FEATURES       = C.features;

// Generic-Modus: datengetriebene P&L aus tenant.guv_positions.
// POSITIONS_META ist die vollständige Positionsliste in GuV-Reihenfolge, jede
// Entry traegt id / name / category / ilv / sign. Der Legacy-UKV-Renderer
// ignoriert das und rendert weiter seine fest verdrahteten Keys.
const POSITIONS_META = C.positions_meta;
// Optionaler Sub-Breakdown der Umsatzerlöse — Einträge haben entweder
// `share` (fixe Annahme über die Aufteilung — z. B. 50/30/20, weil die
// Buchhaltung keine Spurung nach Umsatzart führt) oder `accounts`
// (Konten-Sub-Mapping innerhalb der Umsatzerlöse-Range). Validierung in
// tenant_config.py — beide Modi schließen sich aus.
const REVENUE_TYPES = C.revenue_types;
const DASHBOARD_MODE = C.dashboard_mode;
// Tenant-scoped Key für Toggle-Persistenz (sessionStorage). Entity-ID geht
// bewusst NICHT rein — Jahre/UKV-GKV/Plan/Forecast sollen beim Entity-Wechsel
// erhalten bleiben (zwischen Session-Ende und -Neustart darf's zurückspringen).
const TOGGLE_STATE_KEY = "reporting.toggles." + C.tenant_id;
// UKV-Verfügbarkeit ist orthogonal zum Mode — wahr, sobald
// `ukv_buckets.position_mapping` in tenant.json mindestens einen Eintrag hat.
const UKV_AVAILABLE  = C.ukv_available;
// Generic-UKV-Renderer: Bucket-Liste (id/label/kind), Kostenstellen-Mapping
// und KSt-Anzeige-Labels. Nur befüllt, wenn UKV_AVAILABLE === true.
const UKV_BUCKETS     = C.ukv_buckets;
const UKV_KST_MAPPING = C.ukv_kst_mapping;
const KST_LABELS      = C.kst_labels;
// Kostenstellen, deren Personal anteilig auf mehrere Buckets läuft:
// {ks: {bucket: share}}. Row-Keys `personal_<ks>__<bucket>`.
const UKV_CC_SPLITS   = C.ukv_cc_splits;
// Aktivierungsabzug (echte UKV, Flag `ukv_hk_model`): diese Ertragspositionen
// mindern die Herstellungskosten im genannten Bucket, statt oben bei den
// Erträgen zu stehen.
const UKV_INV_OFFSET  = C.ukv_inventory_offset;
// Normalzuschlagskalkulation (Flag `ukv_standard_costing`): COGS = MEK × (1+Σ z).
// Row-Keys `sc_<id>` je Satz, `sc_relief` = Σ verrechnete Gemeinkosten.
const UKV_STD_COST    = C.ukv_std_costing;

// Aktives Jahr: aktuelles Kalenderjahr, sofern im Datensatz vorhanden, sonst
// das neueste verfügbare. Damit landet der User nach dem Refresh immer im
// „heute"-Jahr und nicht in einer künftig mit Proforma befüllten Periode.
const _currentYearStr = String(new Date().getFullYear());
let activeYear = DATA.years.includes(_currentYearStr)
  ? _currentYearStr
  : DATA.years[DATA.years.length - 1];
let showYoY = false;
// Default UKV, sofern das Mapping live ist — Funktionsbereichs-View ist die
// häufiger verwendete Sicht. Fehlt `ukv_buckets.position_mapping`, fällt der
// Init-Block unten eh auf GKV zurück und blendet den Toggle aus.
let showUKV = UKV_AVAILABLE;
let showPlan = false;
let showForecast = false; // Default aus — YTD zeigt nur abgelaufene Perioden
// Erlöse-Darstellung: true = nach Umsatzart (alle revenue-Positionen einzeln),
// false = aggregiert (Σ "Umsatzerlöse" + Σ "Sonstige betr. Erträge"). Default
// = nach Umsatzart, damit Tenants mit Untergliederung (HOL) ihr volles Bild
// behalten. Toggle wird ohnehin nur eingeblendet, wenn der Tenant mehr als
// eine operative Umsatzart hat (REVENUE_HAS_TYPES) — sonst sinnlos.
let showRevenueByType = true;

// ─── Toggle-Persistenz (sessionStorage) ─────────────────────────────
// Beim Entity-Wechsel lädt der Browser die Schwesterseite neu — ohne Persistenz
// würden Jahr, UKV/GKV, Plan und Forecast jedesmal auf die Defaults zurück-
// springen. sessionStorage hält den State innerhalb eines Tabs, cleared sich
// beim Tab-Close. activeYear wird NUR übernommen, wenn das Jahr im aktuellen
// Datensatz existiert (Entities haben teils unterschiedliche Jahres-Abdeckung).
function _restoreToggles() {
  try {
    const raw = sessionStorage.getItem(TOGGLE_STATE_KEY);
    if (!raw) return;
    const s = JSON.parse(raw);
    if (typeof s !== 'object' || s === null) return;
    if (typeof s.activeYear === 'string' && DATA.years.includes(s.activeYear)) {
      activeYear = s.activeYear;
    }
    if (typeof s.showYoY === 'boolean') showYoY = s.showYoY;
    if (typeof s.showUKV === 'boolean' && UKV_AVAILABLE) showUKV = s.showUKV;
    if (typeof s.showPlan === 'boolean') showPlan = s.showPlan;
    if (typeof s.showForecast === 'boolean') showForecast = s.showForecast;
    if (typeof s.showRevenueByType === 'boolean') showRevenueByType = s.showRevenueByType;
  } catch (e) { /* kaputte Session-Daten egal, weiter mit Defaults */ }
}
function _persistToggles() {
  try {
    sessionStorage.setItem(TOGGLE_STATE_KEY, JSON.stringify({
      activeYear, showYoY, showUKV, showPlan, showForecast, showRevenueByType
    }));
  } catch (e) { /* Quota/Disabled egal, nur Nice-to-have */ }
}
_restoreToggles();

// ─── Utilities ─────────────────────────────────────────────────────
function fmt(val) {
  if (val === null || val === undefined || val === 0) return '<span class="zero">–</span>';
  const cls = val < 0 ? 'neg' : 'pos';
  const s = Math.abs(val).toLocaleString('de-DE', {minimumFractionDigits: 2, maximumFractionDigits: 2});
  return `<span class="${cls}">${s}</span>`;
}
function fmtPct(val) {
  if (val === null || val === undefined || !isFinite(val)) return '<span class="zero">–</span>';
  const cls = val < 0 ? 'neg' : 'pos';
  return `<span class="${cls}">${val.toFixed(1)}%</span>`;
}
// Forecast-/Budgetwerte nur in der Anzeige auf 100 € runden — die Daten
// bleiben exakt. Gerundet werden Forecast-Zellen, bei einem reinen
// Forecast-Jahr (kein Ist-Monat) auch die Summenspalten, und überall die
// Plan-Angaben (.plan-val, stammen immer aus dem Budget). Prozentwerte und
// Vorjahresspalten (td.yoy) bleiben unberührt.
const FC_DISPLAY_ROUND = 100;
function _roundSpan(sp) {
  const t = sp.textContent.trim();
  const m = /^(-?)([\d.]+,\d+)$/.exec(t);
  if (!m) return;
  const v = parseFloat(m[2].replace(/\./g, '').replace(',', '.'));
  const r = Math.round(v / FC_DISPLAY_ROUND) * FC_DISPLAY_ROUND;
  if (r === 0 && !sp.classList.contains('plan-val')) { sp.className = 'zero'; sp.textContent = '–'; return; }
  sp.textContent = (r === 0 ? '' : m[1]) + r.toLocaleString('de-DE', {minimumFractionDigits: 2, maximumFractionDigits: 2});
}
function roundForecastDisplay() {
  const rows = Object.values(DATA.months[activeYear] || {});
  const pureForecast = rows.length > 0 && rows.every(r => r && r._is_forecast);
  const sel = pureForecast
    ? '#guvTable td:not(.yoy), #cfTable td:not(.yoy), #bsTable td:not(.yoy)'
    : 'td[data-forecast="true"], td.forecast';
  document.querySelectorAll(sel).forEach(td => {
    td.querySelectorAll('span.pos, span.neg').forEach(_roundSpan);
  });
  document.querySelectorAll('td:not(.yoy) span.plan-val').forEach(_roundSpan);
}
function getRow(year, month) { return (DATA.months[year] || {})[month] || {}; }
function getVal(row, key) { return row[key] || 0; }
// Feste Spaltenanzahl: jedes Jahr bekommt IMMER 12 Monats-Spalten, egal ob
// Daten vorhanden oder nicht. Dadurch springt die Tabellenbreite nicht beim
// Jahreswechsel, und Monate ohne Buchungen/Forecast zeigen klar "–".
const ALL_MONTHS = ['01','02','03','04','05','06','07','08','09','10','11','12'];
// Prüft, ob ein UKV-Bucket im aktiven Jahr irgendeinen Wert hat — sonst blenden
// wir die Sektion aus (leere Buckets = visuelles Rauschen).
function bucketHasData(bucketKey, positions) {
  if (!bucketKey || bucketKey === '__none__') return false;
  const a = getAnnual(activeYear);
  if (Math.abs(a[bucketKey] || 0) > 0.005) return true;
  for (const p of (positions || [])) if (Math.abs(a[p] || 0) > 0.005) return true;
  return false;
}
// Forschungszulage-Zeilen: Feature-Flag aus tenant.json + Datenpräsenz.
// Erst der Flag schaltet die Sektion frei; ohne Daten bleibt sie trotzdem aus
// (so dass früh aktivierte, aber noch-nicht-gebuchte Forderungen nicht als
// leere "0,00"-Reihen erscheinen).
function hasForschungszulage(months) {
  if (!FEATURES.forschungszulage) return false;
  return months.some(m => Math.abs(getVal(getRow(activeYear, m), 'bsForschungszulage')) > 0.01);
}
// Data-Gate für optionale BS-Positionen (ILV-Forderungen, Finanzanlagen,
// Unfertige Leistungen, VerbVerbUnt, PassRAP). Position wird gerendert wenn
// in irgendeinem Monat im aktiven Jahr ein Wert ≠ 0 vorliegt — sonst leer.
function hasBsData(months, key) {
  return months.some(m => Math.abs(getVal(getRow(activeYear, m), key)) > 0.01);
}
function getAnnual(year) { return DATA.annual[year] || {}; }
function getMonths(year) { return ALL_MONTHS.slice(); }
function prevYear(year) { return String(parseInt(year) - 1); }

// YTD im aktiven Jahr. Bei showForecast=true: pre-computed Summe (alle Monate).
// Bei showForecast=false: on-the-fly Summe nur über Non-Forecast-Monate — sonst
// würde die YTD-Spalte Forecast-Werte mit IST verrechnen (Bug: YTD wächst auf
// Full-Year-Plan-Niveau an, obwohl User nur abgelaufene Monate sehen will).
function getAnnualEffective(year) {
  if (showForecast || year !== activeYear) return getAnnual(year);
  const out = {};
  const months = getMonths(year);
  for (const m of months) {
    const row = getRow(year, m);
    if (row._is_forecast) continue;
    for (const k in row) {
      const v = row[k];
      if (typeof v === 'number') out[k] = (out[k] || 0) + v;
    }
  }
  return out;
}

// Gleiche Forecast-Filter-Semantik für Plan-Summen. Plan gilt nur für Monate
// mit _has_plan. Wenn Forecast-OFF, werden Forecast-Monate zusätzlich ausgelassen,
// damit YTD-IST und YTD-Plan den gleichen Zeitraum vergleichen.
function includeMonthInYtd(row) {
  if (!row) return false;
  if (!showForecast && row._is_forecast) return false;
  return true;
}

// ─── Controls ──────────────────────────────────────────────────────
function renderYearTabs() {
  document.getElementById('yearTabs').innerHTML = DATA.years.map(y =>
    `<button class="year-tab ${y === activeYear ? 'active' : ''}" onclick="switchYear('${y}')">${y}</button>`
  ).join('');
}
function switchYear(year) { activeYear = year; _persistToggles(); renderYearTabs(); renderAll(); }
function toggleYoY() { showYoY = !showYoY; _persistToggles(); document.getElementById('yoyToggle').classList.toggle('active', showYoY); document.body.classList.toggle('show-yoy', showYoY); renderAll(); }
function togglePlan() {
  showPlan = !showPlan;
  _persistToggles();
  document.getElementById('planToggle').classList.toggle('active', showPlan);
  document.body.classList.toggle('show-plan', showPlan);
}
function toggleForecast() {
  showForecast = !showForecast;
  _persistToggles();
  document.getElementById('forecastToggle').classList.toggle('active', showForecast);
  document.body.classList.toggle('hide-forecast', !showForecast);
  // YTD- und KPI-Aggregate hängen von showForecast ab → Re-render erzwingen.
  renderAll();
}
// Helper: Forecast-Attribut für <th>/<td> anhand Monatszeile
function fc(row) { return row && row._is_forecast ? ' data-forecast="true"' : ''; }
// Label für die YTD/FC-Spalte. „FY" sobald das Jahr abgeschlossen ist (kleiner
// als das aktuelle Kalenderjahr); sonst „FC" bei aktivem Forecast, „YTD" sonst.
function ytdLabel(year) {
  if (parseInt(year) < new Date().getFullYear()) return 'FY';
  return showForecast ? 'FC' : 'YTD';
}
// Toggle-Konvention: Label statisch, `active`-Klasse spiegelt den
// aktuellen State (analog zu yoyToggle/planToggle/forecastToggle).
// Highlight = "ist gerade an", nicht "klick wechselt zu".
function toggleRevenueByType() {
  showRevenueByType = !showRevenueByType;
  _persistToggles();
  document.getElementById('revTypeToggle').classList.toggle('active', showRevenueByType);
  renderAll();
  // Section nach dem Re-render aufklappen — der Toggle ändert die Children
  // der ERLÖSE-Zeile, und der User soll die geänderte Sicht sofort sehen
  // (sonst wirkt der Klick „nichts passiert"). renderAll setzt den
  // Section-Header neu, also greifen wir den frischen DOM-Knoten danach.
  const row = document.querySelector('tr[data-section="revenue"]');
  if (row) {
    const toggle = row.querySelector('.section-toggle');
    if (toggle && toggle.classList.contains('collapsed')) toggleChildren(row);
  }
}
function toggleGkvUkv() {
  showUKV = !showUKV;
  _persistToggles();
  document.getElementById('gkvUkvToggle').classList.toggle('active', showUKV);
  document.getElementById('guvTitle').textContent = showUKV
    ? 'Gewinn- und Verlustrechnung (UKV)'
    : 'Gewinn- und Verlustrechnung (GKV)';
  renderAll();
}
function toggleSection(id) {
  const s = document.getElementById(id + 'Section');
  const t = document.getElementById(id + 'Toggle');
  if (s.style.display === 'none') { s.style.display = ''; t.textContent = '▾'; }
  else { s.style.display = 'none'; t.textContent = '▸'; }
}
function toggleChildren(row) {
  const toggle = row.querySelector('.section-toggle');
  let next = row.nextElementSibling;
  const expanding = next && !next.classList.contains('visible');
  while (next && next.classList.contains('child-row')) {
    next.classList.toggle('visible', expanding);
    next = next.nextElementSibling;
  }
  if (toggle) toggle.classList.toggle('collapsed', !expanding);
}

// ─── Table Helpers ─────────────────────────────────────────────────
// Einheitliche Spaltenbreiten — wird von makeHeader an den Anfang jeder
// Tabelle gehängt. Identisch für GuV/CF/BS, sodass sich die Monats-Spalten
// über alle drei Tabellen exakt untereinander reihen (zusammen mit
// table-layout:fixed in CSS).
function makeColgroup(months) {
  let h = '<colgroup>';
  h += '<col class="col-label"/>';
  for (const m of months) {
    h += '<col class="col-month"/>';
    if (showYoY) h += '<col class="col-month yoy"/>';
  }
  h += '<col class="col-ytd"/>';
  if (showYoY) h += '<col class="col-ytd yoy"/>';
  return h + '</colgroup>';
}

function makeHeader(months, year) {
  const py = prevYear(year);
  let h = makeColgroup(months) + '<tr><th>Position</th>';
  for (const m of months) {
    const mn = ['','Jan','Feb','Mär','Apr','Mai','Jun','Jul','Aug','Sep','Okt','Nov','Dez'][parseInt(m)];
    const row = getRow(year, m);
    h += `<th${fc(row)}>${mn} ${year}</th>`;
    if (showYoY) h += `<th class="yoy">${mn} ${py}</th>`;
  }
  // YTD-Header: bei aktivem Forecast-Toggle zeigt die Summe den hochgerechneten
  // Jahresverlauf (IST-Monate + PF-Monate) — dann ist „FC YYYY" ehrlicher als
  // „YTD YYYY". Bei Forecast-OFF bleibt es eine reine YTD-Summe. Wir nutzen
  // bewusst das Kürzel „FC" statt „Forecast", damit die Spalten-Breite beim
  // Toggle nicht springt (YTD und FC sind beide 2–3 Zeichen vor dem Jahr).
  // Spalten-Label:
  //  - abgeschlossene Jahre (< aktuelles Kalenderjahr) → „FY" (Full Year)
  //  - aktuelles Jahr + Forecast an   → „FC" (hochgerechnet auf Full-Year)
  //  - aktuelles Jahr + Forecast aus  → „YTD" (nur abgelaufene Monate)
  h += `<th class="ytd-col">${ytdLabel(year)} ${year}</th>`;
  if (showYoY) h += `<th class="yoy ytd-col">${ytdLabel(py)} ${py}</th>`;
  return h + '</tr>';
}

// Plan/IST delta sub-span.
// Konvention: plan-pos (grün) = "besser als Plan", plan-neg (rot) = "schlechter als Plan".
//   - Umsatzzeilen (invert=false): "besser" = IST > Plan.
//   - Kostenzeilen (invert=true): "besser" = |IST| < |Plan| (weniger ausgegeben).
//   - Gemischte Summenzeilen wie EBITDA (invert=false): "besser" = v > planV
//     (funktioniert auch bei negativen Plan/IST, z.B. Plan -100 / IST -50 → +50%).
function planSpan(v, planV, invert) {
  invert = !!invert;
  const absPlan = Math.abs(planV || 0);
  const absV = Math.abs(v || 0);
  // Beide nahezu null → keine Plan-Info nötig.
  if (absPlan < 0.005 && absV < 0.005) return '';

  // Plan-Wert darstellen (mit Vorzeichen wie im Ist-Wert)
  const planSign = (planV || 0) < 0 ? '-' : '';
  const planFK = absPlan.toLocaleString('de-DE', {minimumFractionDigits: 2, maximumFractionDigits: 2});
  const planTxt = `${planSign}${planFK}`;

  let dcls = 'plan-neu';
  let pctTxt = '';
  if (absPlan < 0.005) {
    // Plan war 0, IST aber nicht → unendliche Abweichung, Farbe per Invert-Logik:
    //   Umsatz: v>0 = gut (plan-pos), Kosten: jede Abweichung = schlecht (plan-neg).
    dcls = invert ? 'plan-neg' : (v > 0 ? 'plan-pos' : 'plan-neg');
    pctTxt = '∞';
  } else {
    // Kostenzeile: (|Plan|-|IST|)/|Plan| → positiv = unter Plan geblieben = gut.
    // Sonst: (IST-Plan)/|Plan| → positiv = über Plan = gut.
    const pct = invert
      ? (absPlan - absV) / absPlan * 100
      : ((v || 0) - (planV || 0)) / absPlan * 100;
    if (Math.abs(pct) < 0.5) dcls = 'plan-neu';
    else if (pct > 0)        dcls = 'plan-pos';
    else                     dcls = 'plan-neg';
    pctTxt = `${pct > 0 ? '+' : ''}${pct.toFixed(0)}%`;
  }
  return `<div class="plan-sub"><span class="plan-val">${planTxt}</span><span class="plan-delta ${dcls}">${pctTxt}</span></div>`;
}
function getPlanVal(row, key) { return row['plan_' + key] || 0; }

// YTD-Plan-Beitrag eines Monats zur grauen Plan-Summe.
// - Monat außerhalb des YTD-Zeitraums (Forecast-Monat bei Forecast-OFF) → null.
// - Monat mit eigenem Plan (_has_plan) → sein Plan-Wert.
// - Forecast-Monat bei Forecast-ON → sein Forecast-Wert selbst: die Proforma IST
//   der Forecast/Plan für nicht-abgelaufene Monate. Ohne das bliebe die graue
//   YTD-Plan-Summe auf dem Stand der abgelaufenen Ist-Monate stehen, während die
//   grüne YTD-Summe schon die Forecast-Monate enthält (Plan/Ist-Vergleich über
//   verschiedene Zeiträume — der gemeldete Bug).
// planVal / actualVal sind bereits mit Vorzeichen+Faktor der jeweiligen Zeile
// berechnet. Rückgabe: der zu addierende Betrag, oder null (kein Beitrag).
function ytdPlanContrib(row, planVal, actualVal) {
  if (!includeMonthInYtd(row)) return null;
  if (row._has_plan) return planVal;
  if (showForecast && row._is_forecast) return actualVal;
  return null;
}

// cells for a single key (invert = show as negative, signalisiert Kostenzeile)
function cells(months, key, invert) {
  const py = prevYear(activeYear);
  const annual = getAnnualEffective(activeYear);
  let h = '';
  for (const m of months) {
    const row = getRow(activeYear, m);
    const v = getVal(row, key) * (invert ? -1 : 1);
    const pv = row._has_plan ? getPlanVal(row, key) * (invert ? -1 : 1) : null;
    h += `<td${fc(row)}>${fmt(v)}${pv !== null ? planSpan(v, pv, invert) : ''}</td>`;
    if (showYoY) h += `<td class="yoy">${fmt(getVal(getRow(py, m), key) * (invert ? -1 : 1))}</td>`;
  }
  // YTD: sum plan values for months that have plan (gleicher Forecast-Filter wie YTD-IST)
  const ytdV = getVal(annual, key) * (invert ? -1 : 1);
  let ytdPlan = 0; let hasPlanAny = false;
  for (const m of months) {
    const r = getRow(activeYear, m);
    const sgn = invert ? -1 : 1;
    const c = ytdPlanContrib(r, getPlanVal(r, key) * sgn, getVal(r, key) * sgn);
    if (c !== null) { hasPlanAny = true; ytdPlan += c; }
  }
  h += `<td>${fmt(ytdV)}${hasPlanAny ? planSpan(ytdV, ytdPlan, invert) : ''}</td>`;
  if (showYoY) h += `<td class="yoy">${fmt(getVal(getAnnual(py), key) * (invert ? -1 : 1))}</td>`;
  return h;
}

// cells with multiplier on a single key.
// factor<0 (z.B. -0.6 für "Material 60% in COGS") signalisiert Kostenzeile → invert.
function cellsScaled(months, key, factor) {
  const py = prevYear(activeYear);
  const annual = getAnnualEffective(activeYear);
  const invert = factor < 0;
  let h = '';
  let ytdPlan = 0; let hasPlanAny = false;
  for (const m of months) {
    const row = getRow(activeYear, m);
    const v = getVal(row, key) * factor;
    let pHtml = '';
    const c = ytdPlanContrib(row, getPlanVal(row, key) * factor, v);
    if (c !== null) { hasPlanAny = true; ytdPlan += c; }
    if (row._has_plan) {
      pHtml = planSpan(v, getPlanVal(row, key) * factor, invert);
    }
    h += `<td${fc(row)}>${fmt(v)}${pHtml}</td>`;
    if (showYoY) h += `<td class="yoy">${fmt(getVal(getRow(py, m), key) * factor)}</td>`;
  }
  const ytdV = getVal(annual, key) * factor;
  h += `<td>${fmt(ytdV)}${hasPlanAny ? planSpan(ytdV, ytdPlan, invert) : ''}</td>`;
  if (showYoY) h += `<td class="yoy">${fmt(getVal(getAnnual(py), key) * factor)}</td>`;
  return h;
}

// computed cells from keys + signs arrays.
// `hidePlan=true` unterdrückt die Plan-Sub-Zeile — sinnvoll für Zeilen wie
// „Abweichung zur Kasse", wo Plan-Daten strukturell unvollständig sind
// (Bilanzpositionen werden nicht separat geplant) und die Plan-CF-Abweichung
// nur ein Daten-Artefakt darstellt, kein echter Befund.
function computedCells(months, keys, signs, hidePlan) {
  const py = prevYear(activeYear);
  const annual = getAnnualEffective(activeYear);
  let h = '';
  let ytdPlan = 0; let hasPlanAny = false;
  for (const m of months) {
    const row = getRow(activeYear, m);
    let v = 0; keys.forEach((k,i) => v += getVal(row, k) * signs[i]);
    let pHtml = '';
    if (!hidePlan) {
      let pv = 0; keys.forEach((k,i) => pv += getPlanVal(row, k) * signs[i]);
      const c = ytdPlanContrib(row, pv, v);
      if (c !== null) { hasPlanAny = true; ytdPlan += c; }
      if (row._has_plan) pHtml = planSpan(v, pv);
    }
    h += `<td${fc(row)}>${fmt(v)}${pHtml}</td>`;
    if (showYoY) {
      const pr = getRow(py, m);
      let prv = 0; keys.forEach((k,i) => prv += getVal(pr, k) * signs[i]);
      h += `<td class="yoy">${fmt(prv)}</td>`;
    }
  }
  let ytd = 0; keys.forEach((k,i) => ytd += getVal(annual, k) * signs[i]);
  h += `<td>${fmt(ytd)}${hasPlanAny ? planSpan(ytd, ytdPlan) : ''}</td>`;
  if (showYoY) {
    const pyAn = getAnnual(py);
    let pyYtd = 0; keys.forEach((k,i) => pyYtd += getVal(pyAn, k) * signs[i]);
    h += `<td class="yoy">${fmt(pyYtd)}</td>`;
  }
  return h;
}

// UKV-Bucket-Summenzeile: Σ über [bucketKey (Personal) + alle Sachkosten-Positions]
// als Kostenzeile (invert=true → Negativ-Darstellung + Plan-Delta mit unter-Plan-ist-gut).
// Rendert Monatszellen + Plan-Sub + YTD (forecast-aware) + optional YoY.
function ukvBucketCells(months, bucketKey, positions) {
  const py = prevYear(activeYear);
  const annual = getAnnualEffective(activeYear);
  const sumOf = (row, prefix) => {
    if (!row) return 0;
    let s = (row[(prefix||'')+bucketKey] || 0);
    for (const p of positions) s += (row[(prefix||'')+p] || 0);
    return s;
  };
  let h = '';
  let ytdPlan = 0, hasPlanAny = false;
  for (const m of months) {
    const row = getRow(activeYear, m);
    const v = -sumOf(row);  // als Kostenzeile negativ darstellen
    let pHtml = '';
    const pv = -sumOf(row, 'plan_');
    const c = ytdPlanContrib(row, pv, v);
    if (c !== null) { hasPlanAny = true; ytdPlan += c; }
    if (row._has_plan) {
      pHtml = planSpan(v, pv, true);
    }
    h += `<td${fc(row)}>${fmt(v)}${pHtml}</td>`;
    if (showYoY) {
      h += `<td class="yoy">${fmt(-sumOf(getRow(py, m)))}</td>`;
    }
  }
  const ytd = -sumOf(annual);
  h += `<td>${fmt(ytd)}${hasPlanAny ? planSpan(ytd, ytdPlan, true) : ''}</td>`;
  if (showYoY) h += `<td class="yoy">${fmt(-sumOf(getAnnual(py)))}</td>`;
  return h;
}

// margin % row (= computed / base * 100)
function marginCells(months, numKeys, numSigns, denKeys, denSigns) {
  const py = prevYear(activeYear);
  const annual = getAnnualEffective(activeYear);
  let h = '';
  function calc(row) {
    let n=0, d=0;
    numKeys.forEach((k,i) => n += getVal(row,k)*numSigns[i]);
    denKeys.forEach((k,i) => d += getVal(row,k)*denSigns[i]);
    return d !== 0 ? (n/d)*100 : 0;
  }
  for (const m of months) {
    const row = getRow(activeYear, m);
    h += `<td${fc(row)}>${fmtPct(calc(row))}</td>`;
    if (showYoY) h += `<td class="yoy">${fmtPct(calc(getRow(py, m)))}</td>`;
  }
  h += `<td>${fmtPct(calc(annual))}</td>`;
  if (showYoY) h += `<td class="yoy">${fmtPct(calc(getAnnual(py)))}</td>`;
  return h;
}

function emptyCells(months) {
  let h = '';
  for (const m of months) {
    const row = getRow(activeYear, m);
    h += `<td${fc(row)}></td>`;
    if (showYoY) h += '<td class="yoy"></td>';
  }
  h += '<td></td>';  // YTD
  if (showYoY) h += '<td class="yoy"></td>';
  return h;
}

// ─── KPI Cards ─────────────────────────────────────────────────────
function renderKPIs() {
  const a = getAnnualEffective(activeYear);
  // Für YoY-Sub: effektive Monats-Anzahl. Seit fester 12-Spalten-Ansicht
  // liefert getMonths() immer 12; Monate ohne Buchungen sind aber leer. Also
  // anhand DATA.months[year] zählen — das enthält nur tatsächlich gelieferte
  // Perioden. Ohne Forecast zusätzlich _is_forecast-Monate rausfiltern.
  const _existingMonths = Object.keys(DATA.months[activeYear] || {});
  const nM = showForecast
    ? _existingMonths.length
    : _existingMonths.filter(m => !getRow(activeYear, m)._is_forecast).length;
  const rev = getVal(a,'umsatzErloese') + getVal(a,'sonstBetrieblich');
  const _matCosts = MATERIAL_KEYS.reduce((s,k) => s + getVal(a,k), 0);
  const allCosts = _matCosts + getVal(a,'fremdleistungen')
    + getVal(a,'personalkosten') + getVal(a,'raumkosten') + getVal(a,'werbekosten')
    + getVal(a,'reisekosten') + getVal(a,'itLizenzen') + getVal(a,'beratungskosten')
    + getVal(a,'buchfuehrungskosten') + getVal(a,'sonstigeAufwand');
  const ebitda = rev - allCosts;
  const ebt = ebitda - getVal(a,'abschreibungen') - getVal(a,'finanzergebnis');
  const py = prevYear(activeYear);
  const pyA = getAnnual(py);
  const pyRev = getVal(pyA,'umsatzErloese') + getVal(pyA,'sonstBetrieblich');
  const fK = v => { if(!v) return '–'; return (v<0?'-':'') + Math.abs(v/1000).toLocaleString('de-DE',{maximumFractionDigits:0}) + ' T€'; };
  const yoy = (c,p) => { if(!p) return ''; const d=((c-p)/Math.abs(p))*100; if(!isFinite(d)) return ''; return `<div class="sub">${d>0?'+':''}${d.toFixed(1)}% ggü. VJ (${nM} Mon.)</div>`; };
  // Gross Margin = Umsatz - COGS-Bucket-Inhalt (Personal-COGS + alle UKV_SACH.pexCOGS-Positionen).
  // Mapping ist konfigurierbar (Admin-GUI), deshalb dynamisch summieren.
  let cogs = getVal(a,BKT.cogs);
  for (const p of (UKV_SACH[BKT.cogs] || [])) cogs += getVal(a, p);
  const gross = getVal(a,'umsatzErloese') - cogs;
  const gm = getVal(a,'umsatzErloese') ? (gross/getVal(a,'umsatzErloese'))*100 : 0;

  document.getElementById('kpiGrid').innerHTML = `
    <div class="kpi-card"><div class="label">Umsatzerlöse ${activeYear} (YTD)</div><div class="value">${fK(rev)}</div>${yoy(rev,pyRev)}</div>
    <div class="kpi-card"><div class="label">EBITDA ${activeYear} (YTD)</div><div class="value" style="color:${ebitda>=0?'var(--green)':'var(--red)'}">${fK(ebitda)}</div></div>
    <div class="kpi-card"><div class="label">EBT ${activeYear} (YTD)</div><div class="value" style="color:${ebt>=0?'var(--green)':'var(--red)'}">${fK(ebt)}</div></div>
    ${showUKV
      ? `<div class="kpi-card"><div class="label">Gross Margin ${activeYear}</div><div class="value" style="color:${gm>=0?'var(--green)':'var(--red)'}">${gm.toFixed(1)}%</div></div>`
      : `<div class="kpi-card"><div class="label">Personalkosten ${activeYear} (YTD)</div><div class="value">${fK(getVal(a,'personalkosten'))}</div></div>`
    }
  `;
}

// KPI-Kacheln für dashboard_mode=generic. Rechnet mit denselben Kategorien
// und Vorzeichen wie renderGuVGeneric(), damit Kachel und Tabellenzeile
// (EBITDA, EBT, YTD-Spalte) immer dieselbe Zahl zeigen.
function renderKPIsGeneric() {
  const el = document.getElementById('kpiGrid');
  if (!el) return;
  const catsOf = cats => POSITIONS_META.filter(p => cats.includes(p.category)
    || (cats.includes('opex') && !KPI_KNOWN_CATS.includes(p.category)));
  const signed = (row, cats) => catsOf(cats).reduce(
    (acc, p) => acc + (p.sign === 'debit' ? -1 : 1) * (getVal(row, p.id) || 0), 0);
  const ebitdaCats = ['revenue','inventory_change','own_work_capitalized','other_income',
                      'ilv_revenue','cogs','personnel','ilv_expense','opex'];
  const ebtCats = [...ebitdaCats, 'depreciation', 'financial'];

  const a = getAnnualEffective(activeYear);
  const pa = getAnnual(prevYear(activeYear));
  const rev = signed(a, ['revenue']);
  const ebitda = signed(a, ebitdaCats);
  const ebt = signed(a, ebtCats);
  const pers = -signed(a, ['personnel']);

  const istMonths = Object.keys(DATA.months[activeYear] || {})
    .filter(m => showForecast || !getRow(activeYear, m)._is_forecast).sort();
  const span = istMonths.length
    ? `${MONTH_SHORT[+istMonths[0] - 1]}–${MONTH_SHORT[+istMonths[istMonths.length - 1] - 1]} ${activeYear}`
    : '';
  const fK = v => (v ? (v < 0 ? '−' : '') + Math.abs(v / 1000)
    .toLocaleString('de-DE', {maximumFractionDigits: 0}) + ' T€' : '–');
  const col = v => `style="color:${v >= 0 ? 'var(--green)' : 'var(--red)'}"`;
  const pct = v => v.toLocaleString('de-DE', {minimumFractionDigits: 1, maximumFractionDigits: 1});
  const vj = (c, p) => {
    if (!p) return '';
    const d = (c - p) / Math.abs(p) * 100;
    return isFinite(d) ? ` · ${d > 0 ? '+' : ''}${pct(d)} % ggü. VJ` : '';
  };
  const marge = v => (rev ? `${pct(v / rev * 100)} % vom Umsatz` : '');
  const card = (label, value, sub, style = '') =>
    `<div class="kpi-card"><div class="label">${label}</div>`
    + `<div class="value" ${style}>${value}</div><div class="sub">${sub}</div></div>`;

  el.innerHTML =
      card('Umsatzerlöse (YTD)', fK(rev), span + vj(rev, signed(pa, ['revenue'])))
    + card('EBITDA (YTD)', fK(ebitda), marge(ebitda), col(ebitda))
    + card('EBT (YTD)', fK(ebt), marge(ebt), col(ebt))
    + card('Personalkosten (YTD)', fK(pers), marge(pers));
}
const KPI_KNOWN_CATS = ['revenue','inventory_change','own_work_capitalized','other_income',
  'ilv_revenue','cogs','personnel','ilv_expense','opex','depreciation','financial'];
const MONTH_SHORT = ['Jan','Feb','Mär','Apr','Mai','Jun','Jul','Aug','Sep','Okt','Nov','Dez'];

// ─── GuV Table ─────────────────────────────────────────────────────
function renderGuV() {
  const months = getMonths(activeYear);
  const header = makeHeader(months, activeYear);

  // Revenue keys
  const revK = ['umsatzErloese','sonstBetrieblich'];
  const revS = [1,1];

  // All OPEX keys (Material tenant-getrieben via MATERIAL_KEYS)
  const opexK = [...MATERIAL_KEYS,'fremdleistungen','personalkosten','raumkosten',
                 'werbekosten','reisekosten','itLizenzen','beratungskosten','buchfuehrungskosten','sonstigeAufwand'];
  const opexS = opexK.map(() => 1);

  // EBITDA
  const ebitdaK = [...revK, ...opexK];
  const ebitdaS = [...revS, ...opexS.map(s => -s)];
  // EBIT
  const ebitK = [...ebitdaK, 'abschreibungen'];
  const ebitS = [...ebitdaS, -1];
  // EBT
  const ebtK = [...ebitK, 'finanzergebnis'];
  const ebtS = [...ebitS, -1];

  // EBITDA Margin % — analog zu Gross Margin %: EBITDA / Umsatzerlöse,
  // mit Plan-pp-Delta, wenn Plan-Umsatz vorhanden. Wiederverwendet in
  // GKV- und UKV-Branch.
  const _ebitdaMarginRow = () => {
    const _eb      = r => ebitdaK.reduce((s,k,i) => s + ebitdaS[i] *  getVal(r,k),            0);
    const _planEb  = r => ebitdaK.reduce((s,k,i) => s + ebitdaS[i] * (r['plan_'+k] || 0),     0);
    const _planEbPp = (row, istEb) => {
      const planRev = row['plan_umsatzErloese'] || 0;
      if (Math.abs(planRev) < 0.005) return '';
      const planEb = _planEb(row)/planRev*100;
      const dpp = istEb - planEb;
      const dcls = Math.abs(dpp) < 0.1 ? 'plan-neu' : (dpp > 0 ? 'plan-pos' : 'plan-neg');
      return `<div class="plan-sub"><span class="plan-val">${planEb.toFixed(1)}%</span><span class="plan-delta ${dcls}">${dpp>0?'+':''}${dpp.toFixed(1)}pp</span></div>`;
    };
    let ebYtdPlan = 0; let ebHasPlanAny = false;
    let out = '<tr class="margin-row"><td>EBITDA Margin %</td>';
    for (const m of months) {
      const row = getRow(activeYear, m);
      const rev = getVal(row,'umsatzErloese');
      const eb  = rev ? _eb(row)/rev*100 : 0;
      let pHtml = '';
      if (row._has_plan) {
        ebHasPlanAny = true;
        ebYtdPlan += _planEb(row);
        pHtml = _planEbPp(row, eb);
      }
      out += `<td${fc(row)}>${fmtPct(eb)}${pHtml}</td>`;
      if (showYoY) {
        const pr = getRow(prevYear(activeYear), m);
        const prevRev = getVal(pr,'umsatzErloese');
        out += `<td class="yoy">${fmtPct(prevRev ? _eb(pr)/prevRev*100 : 0)}</td>`;
      }
    }
    const a = getAnnualEffective(activeYear);
    const ytdRev = getVal(a,'umsatzErloese');
    const ytdEb  = ytdRev ? _eb(a)/ytdRev*100 : 0;
    const ytdPlanRev = a['plan_umsatzErloese'] || 0;
    let ytdPlanEbHtml = '';
    if (ebHasPlanAny && Math.abs(ytdPlanRev) > 0.005) {
      const ytdPlanEb = ebYtdPlan/ytdPlanRev*100;
      const dpp = ytdEb - ytdPlanEb;
      const dcls = Math.abs(dpp) < 0.1 ? 'plan-neu' : (dpp > 0 ? 'plan-pos' : 'plan-neg');
      ytdPlanEbHtml = `<div class="plan-sub"><span class="plan-val">${ytdPlanEb.toFixed(1)}%</span><span class="plan-delta ${dcls}">${dpp>0?'+':''}${dpp.toFixed(1)}pp</span></div>`;
    }
    out += `<td>${fmtPct(ytdEb)}${ytdPlanEbHtml}</td>`;
    if (showYoY) {
      const pa2 = getAnnual(prevYear(activeYear));
      const pyRev2 = getVal(pa2,'umsatzErloese');
      out += `<td class="yoy">${fmtPct(pyRev2 ? _eb(pa2)/pyRev2*100 : 0)}</td>`;
    }
    out += '</tr>';
    return out;
  };

  let b = '';

  // Legacy-Renderer: Erlös-Keys sind fest verdrahtet (umsatzErloese +
  // sonstBetrieblich), beide credit. Helper liefert null, wenn weder
  // revenue_types-share noch Σ-Modus → Caller rendert die zwei Zeilen wie
  // bisher (das war hier eh schon der Fall).
  const _legacyRevChildren = renderRevenueChildren(
    ['umsatzErloese'], [1], ['sonstBetrieblich'], [1], months
  );
  const _legacyDefaultRevRows =
    `<tr class="child-row"><td>Umsatzerlöse</td>${cells(months,'umsatzErloese')}</tr>`
    + `<tr class="child-row"><td>Sonstige betr. Erträge</td>${cells(months,'sonstBetrieblich')}</tr>`;
  if (!showUKV) {
    // ═══ GKV ═══════════════════════════════════════════════════════════
    b += `<tr class="section-header collapsible" data-section="revenue" onclick="toggleChildren(this)"><td class="section-toggle collapsed">ERLÖSE</td>${computedCells(months,revK,revS)}</tr>`;
    b += _legacyRevChildren !== null ? _legacyRevChildren : _legacyDefaultRevRows;

    b += `<tr class="section-header"><td>AUFWENDUNGEN</td>${emptyCells(months)}</tr>`;
    for (const mk of MATERIAL_KEYS) {
      b += `<tr><td>${MATERIAL_LABELS[mk]}</td>${cells(months,mk,true)}</tr>`;
    }
    b += `<tr><td>Fremdleistungen</td>${cells(months,'fremdleistungen',true)}</tr>`;
    b += `<tr class="collapsible" onclick="toggleChildren(this)"><td class="section-toggle">Personalkosten</td>${cells(months,'personalkosten',true)}</tr>`;
    // "davon"-Zeilen nur rendern, wenn der jeweilige Bucket im Tenant existiert
    // UND Daten führt — vermeidet leere Zeilen bei Tenants, die z.B. keine
    // Production/Dev-Trennung machen.
    if (bucketHasData(BKT.cogs, UKV_SACH[BKT.cogs]))
      b += `<tr class="child-row sub-row"><td>davon ${LBL.cogs} (${CODES.cogs})</td>${cells(months,BKT.cogs,true)}</tr>`;
    if (bucketHasData(BKT.gad, UKV_SACH[BKT.gad]))
      b += `<tr class="child-row sub-row"><td>davon ${LBL.gad} (${CODES.gad})</td>${cells(months,BKT.gad,true)}</tr>`;
    if (bucketHasData(BKT.sal, UKV_SACH[BKT.sal]))
      b += `<tr class="child-row sub-row"><td>davon ${LBL.sal} (${CODES.sal})</td>${cells(months,BKT.sal,true)}</tr>`;
    if (bucketHasData(BKT.ops, UKV_SACH[BKT.ops]))
      b += `<tr class="child-row sub-row"><td>davon ${LBL.ops} (${CODES.ops})</td>${cells(months,BKT.ops,true)}</tr>`;
    if (bucketHasData(BKT.dev, UKV_SACH[BKT.dev]))
      b += `<tr class="child-row sub-row"><td>davon ${LBL.prd} (${CODES.prd})</td>${cells(months,BKT.dev,true)}</tr>`;
    b += `<tr><td>Raumkosten</td>${cells(months,'raumkosten',true)}</tr>`;
    b += `<tr><td>Werbekosten</td>${cells(months,'werbekosten',true)}</tr>`;
    b += `<tr><td>Reisekosten</td>${cells(months,'reisekosten',true)}</tr>`;
    b += `<tr><td>IT & Lizenzen</td>${cells(months,'itLizenzen',true)}</tr>`;
    b += `<tr><td>Beratungskosten</td>${cells(months,'beratungskosten',true)}</tr>`;
    b += `<tr><td>Buchführung & JA</td>${cells(months,'buchfuehrungskosten',true)}</tr>`;
    b += `<tr><td>Sonstige betr. Aufwand</td>${cells(months,'sonstigeAufwand',true)}</tr>`;

    b += `<tr class="highlight"><td>EBITDA</td>${computedCells(months,ebitdaK,ebitdaS)}</tr>`;
    b += _ebitdaMarginRow();
    b += `<tr><td>Abschreibungen</td>${cells(months,'abschreibungen',true)}</tr>`;
    b += `<tr class="highlight"><td>EBIT</td>${computedCells(months,ebitK,ebitS)}</tr>`;
    b += `<tr><td>Finanzergebnis</td>${cells(months,'finanzergebnis',true)}</tr>`;
    b += `<tr class="highlight"><td>EBT (Ergebnis vor Steuern)</td>${computedCells(months,ebtK,ebtS)}</tr>`;

  } else {
    // ═══ UKV ═══════════════════════════════════════════════════════════
    // COGS-Inhalt: Personal-COGS + alle Sachkosten in UKV_SACH.pexCOGS
    // (z. B. "Material – Serie" per #2.2-Default-Mapping).

    // Erlöse-Block: alle Umsatzarten (inkl. sonstige betr. Erträge) oben
    // gebündelt als klickbarer Summenheader — Kinder eingeklappt wie die
    // Kostenblöcke darunter.
    b += `<tr class="section-header collapsible" data-section="revenue" onclick="toggleChildren(this)"><td class="section-toggle collapsed">ERLÖSE</td>${computedCells(months,revK,revS)}</tr>`;
    b += _legacyRevChildren !== null ? _legacyRevChildren : _legacyDefaultRevRows;

    // ── COGS ──────────────────────────────────────────────────────────
    // Bucket-Inhalt komplett dynamisch aus UKV_SACH (#3.2 + #2.2).
    // Section-Header zeigt Σ (Personal-Bucket + alle zugeordneten Sachkosten) und
    // ist klickbar zum Ein-/Ausklappen der Details (child-row). Standardmäßig
    // eingeklappt, damit die Ansicht kompakt bleibt — der User expandiert
    // bewusst, was er vertiefen will.
    const _cogsPos = UKV_SACH[BKT.cogs] || [];
    const _hasCogs = bucketHasData(BKT.cogs, _cogsPos);
    if (_hasCogs) {
      b += `<tr class="section-header collapsible" onclick="toggleChildren(this)"><td class="section-toggle collapsed">HERSTELLUNGSKOSTEN (COGS)</td>${ukvBucketCells(months,BKT.cogs,_cogsPos)}</tr>`;
      b += `<tr class="child-row"><td>Personal ${CODES.cogs} (variable)</td>${cells(months,BKT.cogs,true)}</tr>`;
      for (const pos of _cogsPos) {
        b += `<tr class="child-row"><td>${UKV_POS_LABELS[pos]}</td>${cells(months,pos,true)}</tr>`;
      }
    }

    // Rohertrag = Umsatz - COGS (Personal-COGS + alle COGS-Positionen)
    // Nur sinnvoll, wenn Tenant einen COGS-Bucket deklariert hat und der auch
    // Daten führt — sonst wäre Rohertrag = Umsatz und Gross Margin = 100 %,
    // was nur Rauschen wäre (z.B. core: kein COGS-Bucket → kein Rohertrag).
    const _cogsPositions = UKV_SACH[BKT.cogs] || [];
    const _gp = r => {
      let s = getVal(r,'umsatzErloese') - getVal(r,BKT.cogs);
      for (const p of _cogsPositions) s -= getVal(r, p);
      return s;
    };
    const _planGp = r => {
      let s = (r['plan_umsatzErloese']||0) - (r[('plan_' + BKT.cogs)]||0);
      for (const p of _cogsPositions) s -= (r['plan_'+p]||0);
      return s;
    };
    let gpYtdPlan = 0; let gpHasPlanAny = false;
    if (_hasCogs) {
    b += '<tr class="highlight"><td>Rohertrag (Gross Profit)</td>';
    for (const m of months) {
      const row = getRow(activeYear, m);
      const v = _gp(row);
      let pHtml = '';
      const _pv = _planGp(row);
      const _c = ytdPlanContrib(row, _pv, v);
      if (_c !== null) { gpHasPlanAny = true; gpYtdPlan += _c; }
      if (row._has_plan) {
        pHtml = planSpan(v, _pv, false);
      }
      b += `<td${fc(row)}>${fmt(v)}${pHtml}</td>`;
      if (showYoY) {
        const pr = getRow(prevYear(activeYear), m);
        b += `<td class="yoy">${fmt(_gp(pr))}</td>`;
      }
    }
    // YTD: getAnnualEffective() respektiert den Forecast-Toggle (sonst würde
    // der Rohertrag YTD die Forecast-Monate Apr-Dez addieren, während die
    // einzelnen Zellen-Summanden bereits korrekt forecast-gefiltert sind —
    // Rohertrag käme auf >5 Mio, Umsatz auf 1,3 Mio → Rohertrag > Umsatz).
    const a = getAnnualEffective(activeYear);
    const gpYtd = _gp(a);
    b += `<td>${fmt(gpYtd)}${gpHasPlanAny ? planSpan(gpYtd, gpYtdPlan, false) : ''}</td>`;
    if (showYoY) {
      const pa = getAnnual(prevYear(activeYear));
      b += `<td class="yoy">${fmt(_gp(pa))}</td>`;
    }
    b += '</tr>';

    // Gross Margin % (mit Plan-pp-Delta, wenn Plan-Umsatz vorhanden)
    const _planGmPp = (row, istGm) => {
      const planRev = row['plan_umsatzErloese'] || 0;
      if (Math.abs(planRev) < 0.005) return '';
      const planGm = _planGp(row)/planRev*100;
      const dpp = istGm - planGm;
      const dcls = Math.abs(dpp) < 0.1 ? 'plan-neu' : (dpp > 0 ? 'plan-pos' : 'plan-neg');
      return `<div class="plan-sub"><span class="plan-val">${planGm.toFixed(1)}%</span><span class="plan-delta ${dcls}">${dpp>0?'+':''}${dpp.toFixed(1)}pp</span></div>`;
    };
    b += '<tr class="margin-row"><td>Gross Margin %</td>';
    for (const m of months) {
      const row = getRow(activeYear, m);
      const rev = getVal(row,'umsatzErloese');
      const gm = rev ? _gp(row)/rev*100 : 0;
      const pHtml = row._has_plan ? _planGmPp(row, gm) : '';
      b += `<td${fc(row)}>${fmtPct(gm)}${pHtml}</td>`;
      if (showYoY) {
        const pr = getRow(prevYear(activeYear), m);
        const prevRev = getVal(pr,'umsatzErloese');
        b += `<td class="yoy">${fmtPct(prevRev ? _gp(pr)/prevRev*100 : 0)}</td>`;
      }
    }
    const ytdRev = getVal(a,'umsatzErloese');
    const ytdGm = ytdRev ? gpYtd/ytdRev*100 : 0;
    const ytdPlanRev = a['plan_umsatzErloese'] || 0;
    let ytdPlanGmHtml = '';
    if (gpHasPlanAny && Math.abs(ytdPlanRev) > 0.005) {
      const ytdPlanGm = gpYtdPlan/ytdPlanRev*100;
      const dpp = ytdGm - ytdPlanGm;
      const dcls = Math.abs(dpp) < 0.1 ? 'plan-neu' : (dpp > 0 ? 'plan-pos' : 'plan-neg');
      ytdPlanGmHtml = `<div class="plan-sub"><span class="plan-val">${ytdPlanGm.toFixed(1)}%</span><span class="plan-delta ${dcls}">${dpp>0?'+':''}${dpp.toFixed(1)}pp</span></div>`;
    }
    b += `<td>${fmtPct(ytdGm)}${ytdPlanGmHtml}</td>`;
    if (showYoY) {
      const pa2 = getAnnual(prevYear(activeYear));
      const pyRev2 = getVal(pa2,'umsatzErloese');
      b += `<td class="yoy">${fmtPct(pyRev2 ? _gp(pa2)/pyRev2*100 : 0)}</td>`;
    }
    b += '</tr>';
    }  // end if (_hasCogs) — Rohertrag + Gross Margin
    // Sonstige betr. Erträge sind oben in der ERLÖSE-Section — keine zweite
    // Renderzeile hier (hatte sich historisch zwischen Gross Margin und GAD
    // festgesetzt, verletzt aber die Σ-Erlöse-Konvention).

    // ── GAD / SAL / OPS / PRD ──
    // Bucket-Reihenfolge fix; Personal-Zeile + zugeordnete Sachkosten dynamisch
    // aus UKV_SACH (#3.2 + #2.2). "Material – Prototyping/R&D" und
    // "Fremdleistungen" landen per Default in ProdEng/PRD.
    const _renderUkvSection = (sectionLabel, bucketKey, personalLabel) => {
      const positions = UKV_SACH[bucketKey] || [];
      // Leere Buckets werden gar nicht gerendert — kein Bucket dieses Kinds
      // im Tenant (bucketKey == '__none__') ODER null Personal- und
      // Sachkosten-Daten im aktiven Jahr. Hält die UKV-Ansicht sauber, wenn
      // ein Tenant bestimmte Bereiche nicht nutzt (z.B. kein R&D-Bucket).
      if (!bucketHasData(bucketKey, positions)) return;
      // Section-Header trägt die Summenzeile (Bucket-Personal + Σ Positions)
      // und ist klickbar: toggleChildren klappt die Detailzeilen ein/aus.
      // Default: eingeklappt (kompakte Übersicht). User expandiert bei Bedarf.
      b += `<tr class="section-header collapsible" onclick="toggleChildren(this)"><td class="section-toggle collapsed">${sectionLabel}</td>${ukvBucketCells(months,bucketKey,positions)}</tr>`;
      b += `<tr class="child-row"><td>${personalLabel}</td>${cells(months,bucketKey,true)}</tr>`;
      for (const pos of positions) {
        b += `<tr class="child-row"><td>${UKV_POS_LABELS[pos]}</td>${cells(months,pos,true)}</tr>`;
      }
    };
    _renderUkvSection(`GAD – ${LBL.gad}`, BKT.gad, `Personal ${CODES.gad}`);
    _renderUkvSection(`SAL – ${LBL.sal}`, BKT.sal, `Personal ${CODES.sal}`);
    _renderUkvSection(`OPS – ${LBL.ops}`, BKT.ops, `Personal ${CODES.ops}`);
    _renderUkvSection(`PRD – ${LBL.prd}`, BKT.dev, `Personal ${CODES.prd}`);

    // EBITDA, EBIT, EBT same formula
    b += `<tr class="highlight"><td>EBITDA</td>${computedCells(months,ebitdaK,ebitdaS)}</tr>`;
    b += _ebitdaMarginRow();
    b += `<tr><td>Abschreibungen</td>${cells(months,'abschreibungen',true)}</tr>`;
    b += `<tr class="highlight"><td>EBIT</td>${computedCells(months,ebitK,ebitS)}</tr>`;
    b += `<tr><td>Finanzergebnis</td>${cells(months,'finanzergebnis',true)}</tr>`;
    b += `<tr class="highlight"><td>EBT (Ergebnis vor Steuern)</td>${computedCells(months,ebtK,ebtS)}</tr>`;
  }

  document.getElementById('guvTable').innerHTML = header + b;
}

// ─── Cash Flow Table ───────────────────────────────────────────────
function renderCF() {
  const months = getMonths(activeYear);
  const header = makeHeader(months, activeYear);

  // EBT keys: bei dashboard_mode='generic' aus den tenant-spezifischen
  // GuV-Positionen ableiten (sonst werden Tenant-spezifische Aufwandsposten
  // wie 'sonstigeKosten' oder 'itKosten' (statt 'itLizenzen')
  // ignoriert → permanente "Abweichung zur Kasse" in Höhe dieser Aufwände).
  // Legacy-Mode behält das hardcoded Schema (rückwärtskompatibel falls
  // noch Tenants ohne dashboard_mode='generic' aktiv sind).
  // financial-Positionen (sonstSteuern, zinsaufwand, sonstNeutral) werden
  // mit per-Position-Vorzeichen integriert: credit=+1 (Ertrag, z.B.
  // sonstNeutral), debit=-1 (Aufwand, z.B. Zinsen, sonst. Steuern).
  // financial-Positionen für EBT (separat vom finK/finS unten für FinCF —
  // dort sind es BS-Δ-Keys für Darlehen/EK/VerbVU). Hier sind es die P&L-
  // Positionen aus POSITIONS_META.category='financial'.
  let revK, opexK, ebtFinK, ebtFinS;
  if (DASHBOARD_MODE === 'generic') {
    // inventory_change/own_work_capitalized gehören ins EBT. CF-Wirkung ist
    // netto null: das EBT steigt um den Bestandsaufbau, die WC-Veränderung
    // (bsVorraete_d) sinkt um denselben Betrag — vorausgesetzt, GuV-Buchung
    // und Bilanzbewegung liegen in derselben Periode.
    revK  = POSITIONS_META.filter(p => p.category === 'revenue' || p.category === 'inventory_change' || p.category === 'own_work_capitalized' || p.category === 'other_income' || p.category === 'ilv_revenue').map(p => p.id);
    // 'abschreibungen' wird unten als eigener Posten in ebtK/opPosK/opNegK
    // explizit angehängt; falls ein tenant.json es als category='opex'
    // deklariert, würde es hier doppelt gezählt → CF-Drift in Höhe der
    // Abschreibungen pro Periode (Vorfall: MFG/IND, Mai 2026).
    opexK = POSITIONS_META.filter(p => p.category === 'cogs' || p.category === 'personnel' || p.category === 'opex' || p.category === 'ilv_expense').map(p => p.id).filter(id => id !== 'abschreibungen');
    const finPos = POSITIONS_META.filter(p => p.category === 'financial');
    ebtFinK = finPos.map(p => p.id);
    ebtFinS = finPos.map(p => p.sign === 'debit' ? -1 : 1);
  } else {
    revK    = ['umsatzErloese','sonstBetrieblich'];
    opexK   = [...MATERIAL_KEYS,'fremdleistungen','personalkosten','raumkosten',
               'werbekosten','reisekosten','itLizenzen','beratungskosten','buchfuehrungskosten','sonstigeAufwand'];
    ebtFinK = ['finanzergebnis'];
    ebtFinS = [-1];
  }
  const ebtK = [...revK, ...opexK, 'abschreibungen', ...ebtFinK];
  const ebtS = [...revK.map(()=>1), ...opexK.map(()=>-1), -1, ...ebtFinS];

  // OpCF = EBT + D&A + WC changes
  // D&A appears in both pos (add-back) and neg (part of EBT costs) → cancels in total.
  // Net effect: OpCF = EBT + D&A + WC changes (D&A add-back to non-cash EBT).
  // ILV-Forderungen, Unfertige Leistungen, Passive RAP: zusätzliche WC-Posten,
  // die historisch fehlten und die "Abweichung zur Kasse" verursachten.
  // financial-Positionen werden mit ihren per-Position-Vorzeichen direkt in
  // opAllK/opAllS aufgenommen (statt nur über die Legacy-Sammelposition
  // 'finanzergebnis', die für generic-Tenants 0 ist).
  const opPosK = [...revK, 'abschreibungen', 'bsRueckst_d', 'bsVerbLL_d', 'bsUSt_d', 'bsLohnVerb_d', 'bsSonstVerb_d', 'bsPassRAP_d'];
  const opNegK = [...opexK, 'abschreibungen', 'bsFordLL_d', 'bsIlvForderungen_d', 'bsVorsteuer_d', 'bsSonstUV_d', 'bsVorraete_d', 'bsUnfertigeLstg_d'];
  const opAllK = [...opPosK, ...opNegK, ...ebtFinK];
  const opAllS = [...opPosK.map(()=>1), ...opNegK.map(()=>-1), ...ebtFinS];

  // FinCF. Konzern-Verbindlichkeiten (verbVerbUnt) zählen als Finanzierung
  // (Gesellschafter-Darlehen / verb. Unt.). Forschungszulage: nur für Tenants
  // mit entsprechender Forderung relevant; ohne Daten sind alle Werte 0
  // → no-op (data-gated). Wird in Phase 4 auf explizites Feature-Flag umgestellt.
  // Darlehen an verb. Unt. (aktiv-Seite): Aufbau = Mittelverwendung → -1.
  // Verb. verb. Unt. (passiv-Seite): Aufbau = Mittelaufnahme → +1.
  // Pärchen eliminiert sich in der Konzernsicht via eliminate_intercompany.
  // bsKonsDiff (nur GRP): Rest der Intercompany-Eliminierung, Haben-Saldo →
  // Aufbau wirkt wie eine Verbindlichkeit (+1). Ohne die Zeile landet z. B.
  // ein Konzerndarlehen, das Mutter und Tochter in verschiedenen Monaten
  // buchen, als „Abweichung zur Kasse".
  const finK = ['bsDarlehen_d', 'bsEigenkapital_d', 'bsVerbVerbUnt_d', 'bsDarlehenAnVU_d', 'bsForschungszulage_d', 'bsKonsDiff_d'];
  const finS = [1, 1, 1, -1, -1, 1];

  // InvestCF = -(ΔAnlage + ΔFinanzanlagen + D&A). Finanzanlagen (Beteiligungen,
  // Konten 800-899) waren historisch nicht im Modell; bei Acqui-Cos wie OPC/OPD
  // mit Anteilskauf an Tochtergesellschaften erschien der Cash-Abfluss als
  // Drift in "Abweichung zur Kasse".
  const invK = ['bsAnlage_d', 'bsFinanzanlagen_d', 'abschreibungen'];
  const invS = [-1, -1, -1];

  // Total = Op + Fin + Inv
  const totK = [...opAllK, ...finK, ...invK];
  const totS = [...opAllS, ...finS, ...invS];

  // Abweichung = ΔKasse - Total
  const devK = ['bsKasse_d', ...totK];
  const devS = [1, ...totS.map(s => -s)];

  let b = '';

  // OPERATIVER CASHFLOW — klickbarer Summenheader, Detailzeilen als child-row
  // (eingeklappt). Pattern analog zu den UKV-Bucket-Headern oben.
  b += `<tr class="section-header collapsible" data-section="cf-op" onclick="toggleChildren(this)"><td class="section-toggle collapsed">OPERATIVER CASHFLOW</td>${computedCells(months,opAllK,opAllS)}</tr>`;
  b += `<tr class="child-row"><td>EBT (Jahresüberschuss)</td>${computedCells(months,ebtK,ebtS)}</tr>`;
  b += `<tr class="child-row"><td>+ Abschreibungen (D&A)</td>${cells(months,'abschreibungen')}</tr>`;
  b += `<tr class="child-row"><td>± Δ Rückstellungen</td>${cells(months,'bsRueckst_d')}</tr>`;
  b += `<tr class="child-row"><td>± Δ Forderungen L+L</td>${cellsScaled(months,'bsFordLL_d',-1)}</tr>`;
  if (hasBsData(months, 'bsIlvForderungen')) {
    b += `<tr class="child-row"><td>± Δ ILV-Forderungen</td>${cellsScaled(months,'bsIlvForderungen_d',-1)}</tr>`;
  }
  b += `<tr class="child-row"><td>± Δ Vorräte</td>${cellsScaled(months,'bsVorraete_d',-1)}</tr>`;
  if (hasBsData(months, 'bsUnfertigeLstg')) {
    b += `<tr class="child-row"><td>± Δ Unfertige Leistungen</td>${cellsScaled(months,'bsUnfertigeLstg_d',-1)}</tr>`;
  }
  b += `<tr class="child-row"><td>± Δ Verbindlichkeiten L+L</td>${cells(months,'bsVerbLL_d')}</tr>`;
  b += `<tr class="child-row"><td>± Δ Vorsteuer</td>${cellsScaled(months,'bsVorsteuer_d',-1)}</tr>`;
  b += `<tr class="child-row"><td>± Δ USt-Verbindlichkeiten</td>${cells(months,'bsUSt_d')}</tr>`;
  b += `<tr class="child-row"><td>± Δ Lohnverbindlichkeiten</td>${cells(months,'bsLohnVerb_d')}</tr>`;
  b += `<tr class="child-row"><td>± Δ Sonst. Verbindlichkeiten</td>${cells(months,'bsSonstVerb_d')}</tr>`;
  if (hasBsData(months, 'bsPassRAP')) {
    b += `<tr class="child-row"><td>± Δ Passive Rechnungsabgrenzung</td>${cells(months,'bsPassRAP_d')}</tr>`;
  }
  b += `<tr class="child-row"><td>± Δ Sonstiges UV</td>${cellsScaled(months,'bsSonstUV_d',-1)}</tr>`;

  // FINANZIERUNGSTÄTIGKEIT
  b += `<tr class="section-header collapsible" data-section="cf-fin" onclick="toggleChildren(this)"><td class="section-toggle collapsed">FINANZIERUNGSTÄTIGKEIT</td>${computedCells(months,finK,finS)}</tr>`;
  b += `<tr class="child-row"><td>± Δ Darlehen / Mietkauf</td>${cells(months,'bsDarlehen_d')}</tr>`;
  b += `<tr class="child-row"><td>+ Δ Eigenkapital</td>${cells(months,'bsEigenkapital_d')}</tr>`;
  if (hasBsData(months, 'bsVerbVerbUnt')) {
    b += `<tr class="child-row"><td>± Δ Verb. verb. Unt. / Gesellschafter</td>${cells(months,'bsVerbVerbUnt_d')}</tr>`;
  }
  if (hasBsData(months, 'bsDarlehenAnVU')) {
    // Aktiv-Seite: Δ-Aufbau = Cash-Outflow → mit Vorzeichen -1 anzeigen,
    // damit Vergabe als negativer FinCF erscheint (analog zu bsForschungszulage).
    b += `<tr class="child-row"><td>± Δ Darlehen an verb. Unternehmen</td>${cellsScaled(months,'bsDarlehenAnVU_d',-1)}</tr>`;
  }
  if (hasForschungszulage(months)) {
    b += `<tr class="child-row"><td>± Δ Forschungszulage</td>${cellsScaled(months,'bsForschungszulage_d',-1)}</tr>`;
  }
  if (hasBsData(months, 'bsKonsDiff')) {
    b += `<tr class="child-row"><td>± Δ Konsolidierungsdifferenz Intercompany</td>${cells(months,'bsKonsDiff_d')}</tr>`;
  }

  // INVESTITIONSTÄTIGKEIT
  b += `<tr class="section-header collapsible" data-section="cf-inv" onclick="toggleChildren(this)"><td class="section-toggle collapsed">INVESTITIONSTÄTIGKEIT</td>${computedCells(months,invK,invS)}</tr>`;
  b += `<tr class="child-row"><td>Investitionen Anlagevermögen (−Capex)</td>${cellsScaled(months,'bsAnlage_d',-1)}</tr>`;
  if (hasBsData(months, 'bsFinanzanlagen')) {
    b += `<tr class="child-row"><td>Investitionen Finanzanlagen / Beteiligungen</td>${cellsScaled(months,'bsFinanzanlagen_d',-1)}</tr>`;
  }
  b += `<tr class="child-row"><td>+ Abschreibungen (Reverse aus OpCF)</td>${cellsScaled(months,'abschreibungen',-1)}</tr>`;

  b += `<tr class="highlight"><td>Berechneter Cashflow</td>${computedCells(months,totK,totS)}</tr>`;
  // Abweichung = ΔKasse_ist – modellierter CF_ist. Sub-Cent-Werte (z. B.
  // ±0,005 €) werden als "–" gerendert statt "0,00", weil sie reine
  // Rundungsdifferenzen sind und kein Lese-Mehrwert haben.
  b += '<tr><td>Abweichung zur Kasse</td>';
  for (const m of months) {
    const row = getRow(activeYear, m);
    let v = 0;
    devK.forEach((k, i) => v += getVal(row, k) * devS[i]);
    b += `<td${fc(row)}>${Math.abs(v) < 0.005 ? '<span class="zero">–</span>' : fmt(v)}</td>`;
    if (showYoY) {
      const pr = getRow(prevYear(activeYear), m);
      let pv = 0;
      devK.forEach((k, i) => pv += getVal(pr, k) * devS[i]);
      b += `<td class="yoy">${Math.abs(pv) < 0.005 ? '<span class="zero">–</span>' : fmt(pv)}</td>`;
    }
  }
  // YTD-Spalte: gleiche Sub-Cent-Schwelle.
  const ann = getAnnualEffective(activeYear);
  let ytdV = 0; devK.forEach((k, i) => ytdV += getVal(ann, k) * devS[i]);
  b += `<td>${Math.abs(ytdV) < 0.005 ? '<span class="zero">–</span>' : fmt(ytdV)}</td>`;
  if (showYoY) {
    const pa = getAnnual(prevYear(activeYear));
    let pyV = 0; devK.forEach((k, i) => pyV += getVal(pa, k) * devS[i]);
    b += `<td class="yoy">${Math.abs(pyV) < 0.005 ? '<span class="zero">–</span>' : fmt(pyV)}</td>`;
  }
  b += '</tr>';

  document.getElementById('cfTable').innerHTML = header + b;
}

// ─── Lfd. Jahresergebnis (Hilfsfunktionen für Bilanz) ──────────────
// Hintergrund: SuSa liefert bsEigenkapital direkt aus den SKR-EK-Konten.
// Wenn der Buchhalter das laufende Jahresergebnis nicht monatlich aufs EK
// bucht (üblich — passiert nur im Jahresabschluss durch StB), driftet die
// Bilanzgleichung Σ Aktiva = Σ Passiva unterjährig genau um Σ EBT_YTD.
// Wir blenden das laufende Ergebnis als eigene Passiva-Zeile ein, damit
// die Bilanz monatlich balanciert. Tenants, deren SuSa-EK das lfd.
// Ergebnis bereits enthält (Saldenvorträge 9000 oder explizite Bookings),
// können das via FEATURES.bs_running_result_in_ek=true abschalten.
function computeRowEBT(row) {
  if (DASHBOARD_MODE === 'generic') {
    let v = 0;
    for (const p of POSITIONS_META) {
      const sign = p.sign === 'debit' ? -1 : 1;
      v += sign * (row[p.id] || 0);
    }
    return v;
  }
  const revK = ['umsatzErloese','sonstBetrieblich'];
  const opexK = [...MATERIAL_KEYS,'fremdleistungen','personalkosten','raumkosten',
                 'werbekosten','reisekosten','itLizenzen','beratungskosten',
                 'buchfuehrungskosten','sonstigeAufwand'];
  let v = 0;
  for (const k of revK)  v += (row[k] || 0);
  for (const k of opexK) v -= (row[k] || 0);
  v -= (row['abschreibungen'] || 0);
  v -= (row['finanzergebnis'] || 0);
  return v;
}

function computeYTDResult(year, throughMonth) {
  let v = 0;
  for (const m of ALL_MONTHS) {
    if (m > throughMonth) break;
    v += computeRowEBT(getRow(year, m));
  }
  return v;
}

// Letzter Monat im Jahr mit IST-Daten (für YTD-Spalte der BS — Bilanz ist
// Punkt-in-Zeit, nicht Summe; getAnnualEffective summiert flow-Werte und
// liefert für BS-Stocks Unsinn). Default: '12' wenn nichts gefunden.
function lastIstMonth(year) {
  for (let i = ALL_MONTHS.length - 1; i >= 0; i--) {
    const row = getRow(year, ALL_MONTHS[i]);
    if (row && Object.keys(row).length && !row._is_forecast) return ALL_MONTHS[i];
  }
  return ALL_MONTHS[ALL_MONTHS.length - 1];
}

// Hat die Periode überhaupt Bilanzdaten? Schließt Forecast-Monate ohne
// projizierte BS aus — sonst würde die lfd.-Ergebnis-Zeile (und dadurch
// Σ Passiva + Bilanz-Differenz) für leere Monate Phantom-Werte zeigen.
function hasBilanzData(row) {
  if (!row) return false;
  for (const k in row) {
    if (k.startsWith('bs') && !k.endsWith('_d') && Math.abs(row[k] || 0) > 0.005) return true;
  }
  return false;
}

// BS-Σ-Zellen mit korrekter YTD-Spalte (Punkt-in-Zeit am Ende des letzten
// IST-Monats). Drop-in für Σ Aktiva und Σ Passiva.
function bsSumCells(months, keys) {
  const py = prevYear(activeYear);
  const lastM = lastIstMonth(activeYear);
  let h = '';
  for (const m of months) {
    const row = getRow(activeYear, m);
    let v = 0; keys.forEach(k => v += getVal(row, k));
    h += `<td${fc(row)}>${fmt(v)}</td>`;
    if (showYoY) {
      const pr = getRow(py, m);
      let prv = 0; keys.forEach(k => prv += getVal(pr, k));
      h += `<td class="yoy">${fmt(prv)}</td>`;
    }
  }
  const ytdRow = getRow(activeYear, lastM);
  let ytd = 0; keys.forEach(k => ytd += getVal(ytdRow, k));
  h += `<td>${fmt(ytd)}</td>`;
  if (showYoY) {
    const pyRow = getRow(py, lastIstMonth(py));
    let pyYtd = 0; keys.forEach(k => pyYtd += getVal(pyRow, k));
    h += `<td class="yoy">${fmt(pyYtd)}</td>`;
  }
  return h;
}

// Custom-Renderer: kumulatives Jahresergebnis bis einschl. der Periode.
// Für Perioden ohne Bilanzdaten "–" — sonst entstünden Phantom-Werte in
// Forecast-Monaten ohne projizierte Bilanz (lfd. EBT bleibt eingefroren
// auf letztem IST-Stand und reißt Σ Passiva + Bilanz-Differenz mit).
function jahresergebnisCells(months) {
  const py = prevYear(activeYear);
  const lastM = lastIstMonth(activeYear);
  let h = '';
  for (const m of months) {
    const row = getRow(activeYear, m);
    if (hasBilanzData(row)) {
      h += `<td${fc(row)}>${fmt(computeYTDResult(activeYear, m))}</td>`;
    } else {
      h += `<td${fc(row)}><span class="zero">–</span></td>`;
    }
    if (showYoY) {
      const pr = getRow(py, m);
      if (hasBilanzData(pr)) {
        h += `<td class="yoy">${fmt(computeYTDResult(py, m))}</td>`;
      } else {
        h += `<td class="yoy"><span class="zero">–</span></td>`;
      }
    }
  }
  h += `<td>${fmt(computeYTDResult(activeYear, lastM))}</td>`;
  if (showYoY) h += `<td class="yoy">${fmt(computeYTDResult(py, lastIstMonth(py)))}</td>`;
  return h;
}

// Σ Passiva inkl. optionalem lfd. Jahresergebnis (Drop-in für computedCells).
// YTD = Punkt-in-Zeit am Ende des letzten IST-Monats (nicht summiert).
// lfd. wird nur in Perioden mit Bilanzdaten addiert (sonst Phantom-Werte
// in Forecast-Monaten ohne projizierte BS).
function passivaSumCells(months, pasK, withLfd) {
  const py = prevYear(activeYear);
  const lastM = lastIstMonth(activeYear);
  let h = '';
  for (const m of months) {
    const row = getRow(activeYear, m);
    let v = 0; pasK.forEach(k => v += getVal(row, k));
    if (withLfd && hasBilanzData(row)) v += computeYTDResult(activeYear, m);
    h += `<td${fc(row)}>${fmt(v)}</td>`;
    if (showYoY) {
      const pr = getRow(py, m);
      let prv = 0; pasK.forEach(k => prv += getVal(pr, k));
      if (withLfd && hasBilanzData(pr)) prv += computeYTDResult(py, m);
      h += `<td class="yoy">${fmt(prv)}</td>`;
    }
  }
  const ytdRow = getRow(activeYear, lastM);
  let ytd = 0; pasK.forEach(k => ytd += getVal(ytdRow, k));
  if (withLfd && hasBilanzData(ytdRow)) ytd += computeYTDResult(activeYear, lastM);
  h += `<td>${fmt(ytd)}</td>`;
  if (showYoY) {
    const pyLast = lastIstMonth(py);
    const pyRow = getRow(py, pyLast);
    let pyYtd = 0; pasK.forEach(k => pyYtd += getVal(pyRow, k));
    if (withLfd && hasBilanzData(pyRow)) pyYtd += computeYTDResult(py, pyLast);
    h += `<td class="yoy">${fmt(pyYtd)}</td>`;
  }
  return h;
}

// Bilanzcheck: Σ Aktiva − Σ Passiva (inkl. lfd. Ergebnis falls aktiv).
// Idealerweise ≈ 0 — Sub-Cent als "–" rendern; signifikante Werte deuten
// auf Daten-Drift (unmappte Konten, fehlende BS-Position) hin.
// YTD = Punkt-in-Zeit am Ende des letzten IST-Monats.
function bilanzDiffCells(months, aktK, pasK, withLfd) {
  const py = prevYear(activeYear);
  const lastM = lastIstMonth(activeYear);
  // Diff nur für Perioden mit echten Bilanzdaten — sonst leerer Strich.
  const calcOrNull = (row, year, m) => {
    if (!hasBilanzData(row)) return null;
    let a = 0; aktK.forEach(k => a += getVal(row, k));
    let p = 0; pasK.forEach(k => p += getVal(row, k));
    if (withLfd) p += computeYTDResult(year, m);
    return a - p;
  };
  const renderCell = (val, cls) => {
    if (val === null || Math.abs(val) < 0.005) return `<td${cls ? ' class="'+cls+'"' : ''}><span class="zero">–</span></td>`;
    return `<td${cls ? ' class="'+cls+'"' : ''}>${fmt(val)}</td>`;
  };
  let h = '';
  for (const m of months) {
    const row = getRow(activeYear, m);
    h += renderCell(calcOrNull(row, activeYear, m), row && row._is_forecast ? 'forecast' : '');
    if (showYoY) h += renderCell(calcOrNull(getRow(py, m), py, m), 'yoy');
  }
  h += renderCell(calcOrNull(getRow(activeYear, lastM), activeYear, lastM));
  if (showYoY) {
    const pyLast = lastIstMonth(py);
    h += renderCell(calcOrNull(getRow(py, pyLast), py, pyLast), 'yoy');
  }
  return h;
}

// ─── Balance Sheet Table ───────────────────────────────────────────
function renderBS() {
  const months = getMonths(activeYear);
  const header = makeHeader(months, activeYear);

  function bsCells(key) {
    const py = prevYear(activeYear);
    const lastM = lastIstMonth(activeYear);
    let h = '';
    for (const m of months) {
      const row = getRow(activeYear, m);
      h += `<td${fc(row)}>${fmt(getVal(row, key))}</td>`;
      if (showYoY) h += `<td class="yoy">${fmt(getVal(getRow(py, m), key))}</td>`;
    }
    // YTD-Zelle: Punkt-in-Zeit am Ende des letzten IST-Monats. Vorher
    // fehlte sie, sodass td:last-child-Shading auf die Dez-Spalte fiel.
    h += `<td>${fmt(getVal(getRow(activeYear, lastM), key))}</td>`;
    if (showYoY) h += `<td class="yoy">${fmt(getVal(getRow(py, lastIstMonth(py)), key))}</td>`;
    return h;
  }

  const showForsch = hasForschungszulage(months);
  const showFinanz = hasBsData(months, 'bsFinanzanlagen');
  const showIlvF   = hasBsData(months, 'bsIlvForderungen');
  const showUnfL   = hasBsData(months, 'bsUnfertigeLstg');
  const showVerbVU = hasBsData(months, 'bsVerbVerbUnt');
  const showDarlVU = hasBsData(months, 'bsDarlehenAnVU');
  const showPRAP   = hasBsData(months, 'bsPassRAP');
  const showKonsD  = hasBsData(months, 'bsKonsDiff');

  // Aktiva-Σ-Keys: alle Positionen die gerendert werden, in derselben Reihenfolge.
  const aktK = ['bsAnlage'];
  if (showFinanz) aktK.push('bsFinanzanlagen');
  if (showDarlVU) aktK.push('bsDarlehenAnVU');
  aktK.push('bsVorraete');
  if (showUnfL) aktK.push('bsUnfertigeLstg');
  aktK.push('bsFordLL');
  if (showIlvF) aktK.push('bsIlvForderungen');
  aktK.push('bsVorsteuer');
  if (showForsch) aktK.push('bsForschungszulage');
  aktK.push('bsSonstUV', 'bsKasse');

  const pasK = ['bsEigenkapital', 'bsRueckst', 'bsVerbLL', 'bsDarlehen'];
  if (showVerbVU) pasK.push('bsVerbVerbUnt');
  pasK.push('bsUSt', 'bsLohnVerb', 'bsSonstVerb');
  if (showPRAP) pasK.push('bsPassRAP');
  if (showKonsD) pasK.push('bsKonsDiff');

  // Lfd. Jahresergebnis als eigene Passiva-Zeile, wenn SuSa-EK das nicht
  // bereits enthält (Default). Tenants mit FEATURES.bs_running_result_in_ek
  // bekommen die Zeile nicht — dort ist das Ergebnis schon im EK gebucht.
  const showLfd = !FEATURES.bs_running_result_in_ek;

  let b = '';
  // AKTIVA als klappbarer Σ-Header (Default eingeklappt). Kinder werden
  // als child-row gerendert; tr.child-row hat per Default display:none.
  b += `<tr class="section-header collapsible" data-section="bs-aktiva" onclick="toggleChildren(this)"><td class="section-toggle collapsed">AKTIVA</td>${bsSumCells(months, aktK)}</tr>`;
  b += `<tr class="child-row"><td>Anlagevermögen</td>${bsCells('bsAnlage')}</tr>`;
  if (showFinanz) {
    b += `<tr class="child-row"><td>Finanzanlagen / Beteiligungen</td>${bsCells('bsFinanzanlagen')}</tr>`;
  }
  if (showDarlVU) {
    b += `<tr class="child-row"><td>Darlehen an verbundene Unternehmen</td>${bsCells('bsDarlehenAnVU')}</tr>`;
  }
  b += `<tr class="child-row"><td>Vorräte</td>${bsCells('bsVorraete')}</tr>`;
  if (showUnfL) {
    b += `<tr class="child-row"><td>Unfertige Leistungen</td>${bsCells('bsUnfertigeLstg')}</tr>`;
  }
  b += `<tr class="child-row"><td>Forderungen aus L+L</td>${bsCells('bsFordLL')}</tr>`;
  if (showIlvF) {
    b += `<tr class="child-row"><td>ILV-Forderungen (Intercompany)</td>${bsCells('bsIlvForderungen')}</tr>`;
  }
  b += `<tr class="child-row"><td>Vorsteuer</td>${bsCells('bsVorsteuer')}</tr>`;
  if (showForsch) {
    b += `<tr class="child-row"><td>Forschungszulage</td>${bsCells('bsForschungszulage')}</tr>`;
  }
  b += `<tr class="child-row"><td>Sonstiges Umlaufvermögen</td>${bsCells('bsSonstUV')}</tr>`;
  b += `<tr class="child-row"><td>Kassenbestand / Bank</td>${bsCells('bsKasse')}</tr>`;

  // PASSIVA als klappbarer Σ-Header. Σ enthält lfd. Ergebnis (analog
  // zur bisherigen Summe-Passiva-Zeile via passivaSumCells).
  b += `<tr class="section-header collapsible" data-section="bs-passiva" onclick="toggleChildren(this)"><td class="section-toggle collapsed">PASSIVA</td>${passivaSumCells(months, pasK, showLfd)}</tr>`;
  b += `<tr class="child-row"><td>Eigenkapital</td>${bsCells('bsEigenkapital')}</tr>`;
  if (showLfd) {
    b += `<tr class="child-row"><td>Jahresergebnis (lfd.)</td>${jahresergebnisCells(months)}</tr>`;
  }
  b += `<tr class="child-row"><td>Rückstellungen</td>${bsCells('bsRueckst')}</tr>`;
  b += `<tr class="child-row"><td>Verbindlichkeiten L+L</td>${bsCells('bsVerbLL')}</tr>`;
  b += `<tr class="child-row"><td>Darlehen & Mietkauf</td>${bsCells('bsDarlehen')}</tr>`;
  if (showVerbVU) {
    b += `<tr class="child-row"><td>Verb. verb. Unt. / Gesellschafter</td>${bsCells('bsVerbVerbUnt')}</tr>`;
  }
  b += `<tr class="child-row"><td>USt-Verbindlichkeiten</td>${bsCells('bsUSt')}</tr>`;
  b += `<tr class="child-row"><td>Lohn-Verbindlichkeiten</td>${bsCells('bsLohnVerb')}</tr>`;
  b += `<tr class="child-row"><td>Sonstige Verbindlichkeiten</td>${bsCells('bsSonstVerb')}</tr>`;
  if (showPRAP) {
    b += `<tr class="child-row"><td>Passive Rechnungsabgrenzung</td>${bsCells('bsPassRAP')}</tr>`;
  }
  if (showKonsD) {
    b += `<tr class="child-row"><td>Konsolidierungsdifferenz Intercompany</td>${bsCells('bsKonsDiff')}</tr>`;
  }
  // Bilanz-Differenz bleibt sichtbar — Watchdog für Daten-Drifts.
  b += `<tr><td>Bilanz-Differenz (Aktiva − Passiva)</td>${bilanzDiffCells(months, aktK, pasK, showLfd)}</tr>`;

  document.getElementById('bsTable').innerHTML = header + b;
}

// Erlöse-Children: Detailzeilen unter dem klickbaren ERLÖSE-Header. Deckt
// die Σ-Sicht und die share-basierte Umsatzart-Sicht ab — beides erzeugt
// virtuelle Zeilen aus mehreren Positionen und ist deshalb in allen drei
// Renderern (Legacy, Generic-GKV, Generic-UKV) identisch. Der Default-Fall
// (alle Positionen einzeln) bleibt im jeweiligen Renderer, weil dessen
// Detailzeilen-Stil (UKV-Sicht rückt ILV-Zeilen z. B. zusätzlich ein)
// lokal verdrahtet ist.
//
// Inputs: zwei Key/Sign-Arrays — operative Erlöse (revenue + ilv_revenue)
// und Sonstige (other_income). Caller bauen die selbst, weil die drei
// Renderer unterschiedlich an die Position-Listen kommen.
//
// Liefert null, wenn der Caller den Default-Pfad selbst rendern soll.
function renderRevenueChildren(opKeys, opSigns, otherKeys, otherSigns, months) {
  const otherRow = otherKeys.length
    ? `<tr class="child-row"><td>Sonstige betriebliche Erträge</td>${computedCells(months, otherKeys, otherSigns)}</tr>`
    : '';

  if (!showRevenueByType) {
    // Σ-Sicht: zwei Zeilen.
    let b = '';
    if (opKeys.length) {
      b += `<tr class="child-row"><td>Umsatzerlöse</td>${computedCells(months, opKeys, opSigns)}</tr>`;
    }
    return b + otherRow;
  }

  // showRevenueByType=true mit revenue_types-accounts: Konten-Untergliederung.
  // Werte stehen im row als `revtype_<id>` (Pipeline-seitig aus den Konten-
  // Detaillisten der category=revenue-Positionen aggregiert). Sign ist credit
  // (positive Erlöse, kein invert).
  const acctTypes = (Array.isArray(REVENUE_TYPES) ? REVENUE_TYPES : [])
    .filter(rt => Array.isArray(rt.accounts));
  if (acctTypes.length && opKeys.length) {
    let b = '';
    for (const rt of acctTypes) {
      const k = [`revtype_${rt.id}`];
      b += `<tr class="child-row"><td>${esc(rt.label || rt.id)}</td>${computedCells(months, k, [1])}</tr>`;
    }
    return b + otherRow;
  }

  // showRevenueByType=true mit revenue_types-share: Annahme-Splits.
  const shareTypes = (Array.isArray(REVENUE_TYPES) ? REVENUE_TYPES : [])
    .filter(rt => typeof rt.share === 'number');
  if (shareTypes.length && opKeys.length) {
    let b = '';
    for (const rt of shareTypes) {
      const signs = opSigns.map(s => s * rt.share);
      const pct = Math.round(rt.share * 100);
      const label = `${esc(rt.label || rt.id)} <span class="muted">(Annahme ${pct}%)</span>`;
      b += `<tr class="child-row"><td>${label}</td>${computedCells(months, opKeys, signs)}</tr>`;
    }
    return b + otherRow;
  }

  // Default-Pfad: Caller rendert die Einzelpositionen selbst.
  return null;
}

// ─── Render All ────────────────────────────────────────────────────
// ─── Generic Renderer (dashboard_mode=generic, GKV-Sicht) ───────────
// Iteriert POSITIONS_META (siehe Python-Seite) gruppiert nach category.
// ILV-Zeilen werden kursiv/eingerückt dargestellt; EBITDA/EBIT/EBT als
// Zwischensummen aus den jeweiligen Kategorie-Summen berechnet.
function renderGuVGeneric() {
  const months = getMonths(activeYear);
  const header = makeHeader(months, activeYear);

  // Positionen nach Kategorie gruppieren (Reihenfolge bleibt GuV-Order innerhalb
  // der Gruppe). Jede Kategorie wird als eigene Sektion gerendert.
  const groups = {
    revenue: [], inventory_change: [], own_work_capitalized: [],
    other_income: [], ilv_revenue: [],
    cogs: [], personnel: [], ilv_expense: [], opex: [],
    depreciation: [], financial: [],
  };
  for (const p of POSITIONS_META) {
    if (groups[p.category]) groups[p.category].push(p);
    else groups.opex.push(p);
  }

  // Signed-Beiträge für Zwischensummen: Erträge +, Aufwand −.
  // inventory_change/own_work_capitalized sind Ertragspositionen (+1), dürfen
  // aber negativ werden (Bestandsabbau) — deshalb nirgends abs() oder ein
  // "credit ⇒ positiv"-Kurzschluss.
  const SIGN = {
    revenue: +1, inventory_change: +1, own_work_capitalized: +1,
    other_income: +1, ilv_revenue: +1,
    cogs: -1, personnel: -1, ilv_expense: -1, opex: -1,
    depreciation: -1, financial: -1,
  };

  // Summe einer Kategorie-Gruppe für eine einzelne Monats-Row.
  const sumGroup = (row, group) => group.reduce(
    (acc, p) => acc + (getVal(row, p.id) || 0), 0
  );

  // EBITDA = Erträge − betriebliche Aufwendungen (ohne AfA, ohne Finanz).
  // Bestandsveränderung + aktivierte Eigenleistungen zählen IMMER mit, auch
  // wenn FEATURES.gesamtleistung aus ist — das Flag steuert nur die
  // Darstellung. Sonst verschwänden gebuchte Beträge lautlos aus dem Ergebnis.
  const ebitdaCats = ['revenue','inventory_change','own_work_capitalized','other_income','ilv_revenue','cogs','personnel','ilv_expense','opex'];
  const ebitRow    = 'depreciation';
  const ebtRow     = 'financial';

  // financial-Gruppe darf gemischt sein (Aufwand + neutrale Erträge), daher
  // pro-Position-Vorzeichen statt Kategorie-Pauschal-Sign nutzen.
  const signedSum = (row, positions) => positions.reduce(
    (acc, p) => acc + (p.sign === 'debit' ? -1 : 1) * (getVal(row, p.id) || 0), 0
  );
  const sumRowByCats = (row, cats) => cats.reduce(
    (acc, c) => acc + signedSum(row, groups[c] || []), 0
  );

  // Einzelne Position-Zeile rendern. ``extraCls`` ergänzt z.B. ``child-row``
  // für Zeilen unter einem klickbaren Summenheader.
  const renderPosRow = (pos, extraCls = '') => {
    const parts = [];
    if (extraCls) parts.push(extraCls);
    if (pos.ilv) parts.push('sub-row', 'ilv-row');
    const cls = parts.join(' ');
    let b = `<tr class="${cls}"><td>${esc(pos.name)}</td>`;
    for (const m of months) {
      const row = getRow(activeYear, m);
      const v = getVal(row, pos.id);
      b += `<td${fc(row)}>${fmt(v)}</td>`;
      if (showYoY) {
        const pr = getRow(prevYear(activeYear), m);
        b += `<td class="yoy">${fmt(getVal(pr, pos.id))}</td>`;
      }
    }
    const a = getAnnualEffective(activeYear);
    b += `<td>${fmt(getVal(a, pos.id))}</td>`;
    if (showYoY) {
      const pa = getAnnual(prevYear(activeYear));
      b += `<td class="yoy">${fmt(getVal(pa, pos.id))}</td>`;
    }
    b += '</tr>';
    return b;
  };

  // Section-Header mit Summen-Cells einer Kategorie-Gruppe.
  const renderGroupTotal = (label, group) => {
    if (!group.length) return '';
    let b = `<tr class="subtotal"><td>${esc(label)}</td>`;
    for (const m of months) {
      const row = getRow(activeYear, m);
      b += `<td${fc(row)}>${fmt(sumGroup(row, group))}</td>`;
      if (showYoY) {
        const pr = getRow(prevYear(activeYear), m);
        b += `<td class="yoy">${fmt(sumGroup(pr, group))}</td>`;
      }
    }
    const a = getAnnualEffective(activeYear);
    b += `<td>${fmt(sumGroup(a, group))}</td>`;
    if (showYoY) {
      const pa = getAnnual(prevYear(activeYear));
      b += `<td class="yoy">${fmt(sumGroup(pa, group))}</td>`;
    }
    b += '</tr>';
    return b;
  };

  // Berechnete Subtotal-Zeile (EBITDA/EBIT/EBT).
  const renderSubtotalCalc = (label, cats, cssClass = 'highlight') => {
    let b = `<tr class="${cssClass}"><td>${esc(label)}</td>`;
    for (const m of months) {
      const row = getRow(activeYear, m);
      b += `<td${fc(row)}>${fmt(sumRowByCats(row, cats))}</td>`;
      if (showYoY) {
        const pr = getRow(prevYear(activeYear), m);
        b += `<td class="yoy">${fmt(sumRowByCats(pr, cats))}</td>`;
      }
    }
    const a = getAnnualEffective(activeYear);
    b += `<td>${fmt(sumRowByCats(a, cats))}</td>`;
    if (showYoY) {
      const pa = getAnnual(prevYear(activeYear));
      b += `<td class="yoy">${fmt(sumRowByCats(pa, cats))}</td>`;
    }
    b += '</tr>';
    return b;
  };

  // Sektion mit Section-Header + Positionszeilen.
  const renderSection = (headerLabel, cats) => {
    const positions = cats.flatMap(c => groups[c] || []);
    if (!positions.length) return '';
    let b = `<tr class="section-header"><td>${esc(headerLabel)}</td>${emptyCells(months)}</tr>`;
    for (const p of positions) b += renderPosRow(p);
    return b;
  };

  let b = '';

  // ── Ertragsblock ────────────────────────────────────────────────────
  // Zwei Darstellungen, je nach FEATURES.gesamtleistung:
  //
  //   aus  → ein Block "ERLÖSE" wie bisher (revenue + other_income +
  //          ilv_revenue). Bestandsveränderung/aktivierte Eigenleistungen
  //          hängen als Detailzeilen mit drin, aber nur wenn sie Werte
  //          führen — sonst wären es dauerhafte Null-Zeilen.
  //   an   → "GESAMTLEISTUNG" nach § 275 Abs. 2 Nr. 1–3 (Umsatzerlöse +
  //          Bestandsveränderung + aktivierte Eigenleistungen) als eigener
  //          Block, sonstige betriebliche Erträge (Nr. 4) darunter separat.
  //
  // In beiden Fällen sind dieselben Positionen im EBITDA (ebitdaCats) —
  // das Flag verschiebt nur, wo sie stehen.
  const opRev    = [...(groups.revenue || []), ...(groups.ilv_revenue || [])];
  const otherRev = groups.other_income || [];
  const gesamtl  = [...(groups.inventory_change || []), ...(groups.own_work_capitalized || [])];
  const gesamtlWithData = gesamtl.filter(p => hasBsData(months, p.id));
  const sig = ps => ps.map(p => p.sign === 'debit' ? -1 : 1);

  if (FEATURES.gesamtleistung && (opRev.length || gesamtl.length)) {
    const glPos  = [...opRev, ...gesamtl];
    const glKeys = glPos.map(p => p.id);
    b += `<tr class="section-header collapsible" data-section="revenue" onclick="toggleChildren(this)"><td class="section-toggle collapsed">GESAMTLEISTUNG</td>${computedCells(months, glKeys, sig(glPos))}</tr>`;
    // Umsatz-Children respektieren den Umsatzarten-Toggle; die beiden
    // Gesamtleistungs-Positionen kommen immer einzeln darunter (sie sind
    // der Punkt der Ansicht, auch bei Wert 0).
    const revChildren = renderRevenueChildren(
      opRev.map(p => p.id), sig(opRev), [], [], months
    );
    if (revChildren !== null) {
      b += revChildren;
    } else {
      for (const p of opRev) b += renderPosRow(p, 'child-row');
    }
    for (const p of gesamtl) b += renderPosRow(p, 'child-row');

    // Sonstige betriebliche Erträge (§ 275 Abs. 2 Nr. 4) — bei genau einer
    // Position als schlichte Zeile, sonst als aufklappbarer Block. Ein
    // Summenheader über einem einzigen gleichnamigen Kind wäre Dopplung.
    if (otherRev.length === 1) {
      b += renderPosRow(otherRev[0]);
    } else if (otherRev.length > 1) {
      const oKeys = otherRev.map(p => p.id);
      b += `<tr class="section-header collapsible" onclick="toggleChildren(this)"><td class="section-toggle collapsed">SONSTIGE BETRIEBLICHE ERTRÄGE</td>${computedCells(months, oKeys, sig(otherRev))}</tr>`;
      for (const p of otherRev) b += renderPosRow(p, 'child-row');
    }
  } else {
    // Aggregiert-Sicht (showRevenueByType=false): Detailzeilen werden zu zwei
    // Σ-Zeilen verdichtet — operative Umsatzerlöse (revenue + ilv_revenue) und
    // Sonstige betriebliche Erträge (other_income). Die Section-Header-Σ
    // bleibt identisch, nur die Children sind anders zusammengesetzt.
    const allRevenue = [...groups.revenue, ...gesamtlWithData, ...groups.other_income, ...groups.ilv_revenue];
    if (allRevenue.length) {
      b += `<tr class="section-header collapsible" data-section="revenue" onclick="toggleChildren(this)"><td class="section-toggle collapsed">ERLÖSE</td>${computedCells(months, allRevenue.map(p => p.id), sig(allRevenue))}</tr>`;
      const revChildren = renderRevenueChildren(
        opRev.map(p => p.id), sig(opRev),
        otherRev.map(p => p.id), sig(otherRev),
        months
      );
      if (revChildren !== null) {
        // Σ-/Umsatzarten-Sicht kennt die beiden Sonderpositionen nicht —
        // separat anhängen, damit sie nicht aus der Ansicht fallen.
        b += revChildren;
        for (const p of gesamtlWithData) b += renderPosRow(p, 'child-row');
      } else {
        for (const p of allRevenue) b += renderPosRow(p, 'child-row');
      }
    }
  }

  // AUFWAND (cogs + personnel + opex + ilv_expense)
  b += renderSection('AUFWENDUNGEN', ['cogs','personnel','opex','ilv_expense']);

  // EBITDA
  b += renderSubtotalCalc('EBITDA', ebitdaCats, 'highlight');

  // EBITDA Margin % — analog zu Gross Margin % (legacy): EBITDA / Revenue,
  // mit Plan-pp-Delta wenn Plan-Werte vorhanden.
  if ((groups.revenue || []).length) {
    const revPositions = groups.revenue || [];
    const _rev      = row => sumGroup(row, revPositions);
    const _planRev  = row => revPositions.reduce((s,p) => s + (row['plan_'+p.id] || 0), 0);
    const _eb       = row => sumRowByCats(row, ebitdaCats);
    const _planEb   = row => ebitdaCats.reduce(
      (acc, c) => acc + SIGN[c] * (groups[c] || []).reduce(
        (a, p) => a + (row['plan_'+p.id] || 0), 0), 0);
    let ebYtdPlan = 0; let ebHasPlanAny = false;
    let out = '<tr class="margin-row"><td>EBITDA Margin %</td>';
    for (const m of months) {
      const row = getRow(activeYear, m);
      const rev = _rev(row);
      const eb  = Math.abs(rev) > 0.005 ? _eb(row)/rev*100 : 0;
      let pHtml = '';
      if (row._has_plan) {
        const planRev = _planRev(row);
        if (Math.abs(planRev) > 0.005) {
          ebHasPlanAny = true;
          ebYtdPlan += _planEb(row);
          const planEb = _planEb(row)/planRev*100;
          const dpp = eb - planEb;
          const dcls = Math.abs(dpp) < 0.1 ? 'plan-neu' : (dpp > 0 ? 'plan-pos' : 'plan-neg');
          pHtml = `<div class="plan-sub"><span class="plan-val">${planEb.toFixed(1)}%</span><span class="plan-delta ${dcls}">${dpp>0?'+':''}${dpp.toFixed(1)}pp</span></div>`;
        }
      }
      out += `<td${fc(row)}>${fmtPct(eb)}${pHtml}</td>`;
      if (showYoY) {
        const pr = getRow(prevYear(activeYear), m);
        const prevRev = _rev(pr);
        out += `<td class="yoy">${fmtPct(Math.abs(prevRev) > 0.005 ? _eb(pr)/prevRev*100 : 0)}</td>`;
      }
    }
    const a = getAnnualEffective(activeYear);
    const ytdRev = _rev(a);
    const ytdEb  = Math.abs(ytdRev) > 0.005 ? _eb(a)/ytdRev*100 : 0;
    const ytdPlanRev = _planRev(a);
    let ytdPlanEbHtml = '';
    if (ebHasPlanAny && Math.abs(ytdPlanRev) > 0.005) {
      const ytdPlanEb = ebYtdPlan/ytdPlanRev*100;
      const dpp = ytdEb - ytdPlanEb;
      const dcls = Math.abs(dpp) < 0.1 ? 'plan-neu' : (dpp > 0 ? 'plan-pos' : 'plan-neg');
      ytdPlanEbHtml = `<div class="plan-sub"><span class="plan-val">${ytdPlanEb.toFixed(1)}%</span><span class="plan-delta ${dcls}">${dpp>0?'+':''}${dpp.toFixed(1)}pp</span></div>`;
    }
    out += `<td>${fmtPct(ytdEb)}${ytdPlanEbHtml}</td>`;
    if (showYoY) {
      const pa = getAnnual(prevYear(activeYear));
      const pyRev = _rev(pa);
      out += `<td class="yoy">${fmtPct(Math.abs(pyRev) > 0.005 ? _eb(pa)/pyRev*100 : 0)}</td>`;
    }
    out += '</tr>';
    b += out;
  }

  // Abschreibungen
  if ((groups.depreciation || []).length) {
    for (const p of groups.depreciation) b += renderPosRow(p);
  }

  // EBIT
  b += renderSubtotalCalc('EBIT', [...ebitdaCats, ebitRow], 'subtotal');

  // Finanz- & neutrales Ergebnis (klickbarer Summenheader, Kinder eingeklappt
  // wie die Aufwandsblöcke darunter — gemischte Vorzeichen sind möglich, wenn
  // sonstNeutral (credit) neben sonstSteuern/Zinsen (debit) liegt).
  const finFin = groups.financial || [];
  if (finFin.length) {
    const finKeys  = finFin.map(p => p.id);
    const finSigns = finFin.map(p => p.sign === 'debit' ? -1 : 1);
    b += `<tr class="section-header collapsible" data-section="financial" onclick="toggleChildren(this)"><td class="section-toggle collapsed">FINANZ- & NEUTRALES ERGEBNIS</td>${computedCells(months, finKeys, finSigns)}</tr>`;
    for (const p of finFin) b += renderPosRow(p, 'child-row');
  }

  // EBT / Ergebnis vor Steuern
  b += renderSubtotalCalc('EBT (Ergebnis vor Steuern)', [...ebitdaCats, ebitRow, ebtRow], 'highlight');

  document.getElementById('guvTable').innerHTML = header + b;
}

// ─── Generic UKV Renderer (dashboard_mode=generic, UKV-Sicht) ───────
// Ertrags-Sektionen identisch zu renderGuVGeneric; Aufwände aggregiert pro
// Bucket aus tenant.ukv_buckets (Personal je KSt + Sachkosten je Position).
// ILV-Aufwand, Abschreibungen, Finanzergebnis bleiben als eigene Blöcke.
function renderGuVGenericUKV() {
  const months = getMonths(activeYear);
  const header = makeHeader(months, activeYear);

  const groups = {};
  for (const p of POSITIONS_META) (groups[p.category] = groups[p.category] || []).push(p);

  // Je Bucket die Personal-Detailzeilen: {ks, key, share}. Eine 1:1 gemappte
  // Kostenstelle taucht unter genau einem Bucket auf (key `personal_<ks>`),
  // eine gesplittete unter jedem beteiligten (key `personal_<ks>__<bucket>`).
  const kstByBucket = {};
  const pushKst = (bkt, entry) => (kstByBucket[bkt] = kstByBucket[bkt] || []).push(entry);
  for (const [ks, bkt] of Object.entries(UKV_KST_MAPPING)) {
    pushKst(bkt, { ks, key: `personal_${ks}`, share: 1 });
  }
  for (const [ks, shares] of Object.entries(UKV_CC_SPLITS || {})) {
    for (const [bkt, share] of Object.entries(shares)) {
      pushKst(bkt, { ks, key: `personal_${ks}__${bkt}`, share });
    }
  }

  // Aktivierungsabzug: nur aktiv, wenn Flag UND Konfiguration da sind.
  // {bucket: [positionId, …]} — mehrere Buckets möglich, wenn der Tenant
  // getrennte HK-Blöcke führt (Produkt-Bestände vs. Aufträge in Arbeit).
  const invOffsetByBucket = {};
  const invOffsetIds = new Set();
  // `hidden` blendet die Detailzeile aus, lässt den Betrag aber in der
  // Bucket-Summe: die Aktivierung wirkt auf die Herstellungskosten, ohne dass
  // eine Bestandsveränderungs-Zeile in der UKV auftaucht (die gehört in die GKV).
  const invOffsetHidden = new Set();
  if (FEATURES.ukv_hk_model) {
    for (const e of (UKV_INV_OFFSET || [])) {
      if (!e || !e.bucket) continue;
      const ids = (e.positions || []).filter(id => POSITIONS_META.some(p => p.id === id));
      if (!ids.length) continue;
      invOffsetByBucket[e.bucket] = (invOffsetByBucket[e.bucket] || []).concat(ids);
      ids.forEach(id => { invOffsetIds.add(id); if (e.hidden) invOffsetHidden.add(id); });
    }
  }
  const hasInvOffset = invOffsetIds.size > 0;

  // Normalkalkulation: je COGS-Bucket ein Block; Entlastungsziele separat.
  const stdByBucket = {};
  const reliefTargets = new Set();
  for (const blk of (UKV_STD_COST || [])) {
    if (!blk || !blk.bucket) continue;
    stdByBucket[blk.bucket] = blk;
    for (const s of (blk.surcharges || [])) {
      reliefTargets.add(s.variance_bucket || blk.variance_bucket);
    }
  }

  // Zeile für einzelne Position (Revenue/AfA/Financial).
  const renderPosRow = (p, cls) => {
    const row = cls ? `<tr class="${cls}">` : '<tr>';
    const debit = p.sign === 'debit';
    return `${row}<td>${esc(p.name)}</td>${cells(months, p.id, debit)}</tr>`;
  };

  let b = '';

  // ═══ ERLÖSE ═══════════════════════════════════════════════════════
  // Klickbarer Summenheader mit eingeklappten Positionen — konsistent zu
  // den Kostenblöcken darunter (kein separates Σ-Subtotal mehr nötig).
  // Aggregiert-Sicht: zwei Σ-Children (operative Umsatzerlöse + Sonstige
  // betr. Erträge) statt aller Einzelpositionen.
  // Data-Gate: blende Positionen aus, die im aktiven Jahr durchgängig 0 sind.
  // Bei period-aware Mandanten (2025-IDs vs. 2026-IDs in POSITIONS_META)
  // sonst doppelte Zeilen-Sets — eines davon stets leer für die Periode.
  // ILV-Erlöse rendern als reguläre child-rows (vorher 'sub-row ilv-row' mit
  // Pfeil + kursiv + Extra-Indent, was sie wie verschachtelte Sub-Posten der
  // Zeile darüber aussehen ließ).
  // inventory_change/own_work_capitalized müssen hier mit rein: EBITDA wird
  // in dieser Ansicht als (revenueKeys − costKeys) gerechnet: fehlten sie,
  // wiche das UKV-EBITDA vom GKV-EBITDA ab.
  // Bis `ukv_hk_model` steht, ist diese Ansicht eine umgegliederte GKV, kein
  // echtes UKV — die Bestandsveränderung gehört daher (noch) oben zu den
  // Erträgen und nicht als Aktivierungsabzug in die Herstellungskosten.
  const revenueRows = [
    ...(groups.revenue || []).map(p => ({ p, cls: 'child-row' })),
    ...(groups.inventory_change || []).map(p => ({ p, cls: 'child-row' })),
    ...(groups.own_work_capitalized || []).map(p => ({ p, cls: 'child-row' })),
    ...(groups.ilv_revenue || []).map(p => ({ p, cls: 'child-row' })),
    ...(groups.other_income || []).map(p => ({ p, cls: 'child-row' })),
  ].filter(r => hasBsData(months, r.p.id))
   // Mit aktivem Aktivierungsabzug stehen diese Positionen unten in den
   // Herstellungskosten, nicht oben bei den Erträgen — sonst doppelt.
   .filter(r => !invOffsetIds.has(r.p.id));
  let revenueKeys = [];
  if (revenueRows.length) {
    revenueKeys = revenueRows.map(r => r.p.id);
    const glRows = revenueRows.filter(
      r => r.p.category === 'inventory_change' || r.p.category === 'own_work_capitalized'
    );
    // Header-Label folgt dem Inhalt: sobald Bestandsveränderung oder
    // aktivierte Eigenleistungen mit drinstecken, ist es nicht mehr nur
    // "Erlöse" (§ 275 Abs. 2 Nr. 1–3).
    // Mit Aktivierungsabzug stehen Bestandsveränderung/Eigenleistungen unten
    // in den Herstellungskosten — oben bleibt dann echter Umsatz, also "ERLÖSE".
    const revLabel = (FEATURES.gesamtleistung && glRows.length && !hasInvOffset)
      ? 'GESAMTLEISTUNG' : 'ERLÖSE';
    b += `<tr class="section-header collapsible" data-section="revenue" onclick="toggleChildren(this)"><td class="section-toggle collapsed">${revLabel}</td>${computedCells(months, revenueKeys, revenueKeys.map(() => 1))}</tr>`;
    const opRev = [...(groups.revenue || []), ...(groups.ilv_revenue || [])];
    const otherRev = groups.other_income || [];
    const revChildren = renderRevenueChildren(
      opRev.map(p => p.id),
      opRev.map(p => p.sign === 'debit' ? -1 : 1),
      otherRev.map(p => p.id),
      otherRev.map(p => p.sign === 'debit' ? -1 : 1),
      months
    );
    if (revChildren !== null) {
      // Σ-/Umsatzarten-Sicht verdichtet nur Umsatz + sonstige Erträge; die
      // beiden Gesamtleistungs-Positionen kennt sie nicht — separat anhängen,
      // sonst fielen sie aus der Ansicht (nicht aber aus dem EBITDA).
      b += revChildren;
      for (const r of glRows) b += renderPosRow(r.p, r.cls);
    } else {
      for (const r of revenueRows) b += renderPosRow(r.p, r.cls);
    }
  }

  // Helper: Render einen einzelnen Bucket als collapsible Section. Liefert
  // {keys, signs} für die Σ-Aggregate weiter unten.
  //
  // Vorzeichen-Konvention: Kosten tragen −1 (Header-Σ und child-rows werden
  // negativ dargestellt). Der Aktivierungsabzug ist eine Ertragsposition und
  // trägt daher +1 — er MINDERT die Herstellungskosten. Deshalb reicht hier
  // keine "alle −1"-Liste mehr; Keys und Signs laufen paarweise.
  const renderBucket = (bdef) => {
    const ksts = kstByBucket[bdef.id] || [];
    const positions = UKV_SACH[bdef.id] || [];
    const offsets = invOffsetByBucket[bdef.id] || [];
    // Normalzuschläge: im Kalkulations-Bucket als Kostenzeilen (−1), im
    // Abweichungs-Bucket als Entlastung (+1) — Σ über beide ist null, das
    // Gesamtergebnis ändert sich also nicht.
    const blk = stdByBucket[bdef.id];
    const scRows = blk
      ? (blk.surcharges || []).map(s => ({
          key: `sc_${blk.id}__${s.id}`, label: s.label || s.id.toUpperCase(), sign: -1
        }))
      : [];
    // Entlastung: je Zielbucket ein Row-Key, über alle Blöcke aufsummiert.
    const reliefRows = reliefTargets.has(bdef.id)
      ? [{ key: `sc_relief__${bdef.id}`, label: bdef.relief_label || './. verrechnete Herstellungskosten', sign: +1 }]
      : [];
    const extraRows = [...scRows, ...reliefRows];
    const keys  = [...ksts.map(k => k.key), ...positions, ...offsets, ...extraRows.map(r => r.key)];
    const signs = [...ksts.map(() => -1), ...positions.map(() => -1), ...offsets.map(() => +1),
                   ...extraRows.map(r => r.sign)];
    if (keys.length === 0) return { keys: [], signs: [] };
    b += `<tr class="section-header collapsible" onclick="toggleChildren(this)"><td class="section-toggle collapsed">${esc(bdef.label)}</td>${computedCells(months, keys, signs)}</tr>`;
    for (const k of ksts) {
      const lbl = KST_LABELS[k.ks] || k.ks;
      // Bei gesplitteter Kostenstelle den Anteil ausweisen — sonst wäre nicht
      // erkennbar, warum dieselbe KSt unter mehreren Blöcken auftaucht.
      const pct = k.share < 1
        ? ` <span class="muted">(${(k.share * 100).toFixed(1).replace('.', ',')} %)</span>` : '';
      b += `<tr class="child-row"><td>Personal ${esc(lbl)} (${esc(k.ks)})${pct}</td>${cells(months, k.key, true)}</tr>`;
    }
    for (const pos of positions) {
      b += `<tr class="child-row"><td>${esc(UKV_POS_LABELS[pos] || pos)}</td>${cells(months, pos, true)}</tr>`;
    }
    for (const id of offsets) {
      if (invOffsetHidden.has(id)) continue;
      const meta = POSITIONS_META.find(p => p.id === id);
      b += `<tr class="child-row"><td>./. ${esc(meta ? meta.name : id)}</td>${cells(months, id, false)}</tr>`;
    }
    for (const r of extraRows) {
      b += `<tr class="child-row"><td>${esc(r.label)}</td>${cells(months, r.key, r.sign < 0)}</tr>`;
    }
    return { keys, signs };
  };

  // Zwischensumme (Rohertrag, Deckungsbeitragsstufen …) + zugehörige
  // Margen-Zeile. `keys`/`signs` tragen bereits ihre Vorzeichen (Kosten −1,
  // Aktivierungsabzug/Entlastung +1) — hier wird nichts mehr negiert.
  // Nenner der Marge ist immer Σ Erlöse, damit die Stufen vergleichbar sind.
  const renderSubtotal = (label, marginLabel, keys, signs) => {
    b += `<tr class="highlight"><td>${esc(label)}</td>${computedCells(months, keys, signs)}</tr>`;
    if (!marginLabel) return;
    const _rev     = row => revenueKeys.reduce((s,k) => s + getVal(row,k), 0);
    const _planRev = row => revenueKeys.reduce((s,k) => s + (row['plan_'+k] || 0), 0);
    const _v       = row => keys.reduce((s,k,i) => s + signs[i] * getVal(row,k), 0);
    const _planV   = row => keys.reduce((s,k,i) => s + signs[i] * (row['plan_'+k] || 0), 0);
    let ytdPlanV = 0, hasPlanAny = false;
    let out = `<tr class="margin-row"><td>${esc(marginLabel)}</td>`;
    for (const m of months) {
      const row = getRow(activeYear, m);
      const rev = _rev(row);
      const pct = Math.abs(rev) > 0.005 ? _v(row)/rev*100 : 0;
      let pHtml = '';
      if (row._has_plan) {
        const planRev = _planRev(row);
        if (Math.abs(planRev) > 0.005) {
          hasPlanAny = true;
          ytdPlanV += _planV(row);
          const planPct = _planV(row)/planRev*100;
          const dpp = pct - planPct;
          const dcls = Math.abs(dpp) < 0.1 ? 'plan-neu' : (dpp > 0 ? 'plan-pos' : 'plan-neg');
          pHtml = `<div class="plan-sub"><span class="plan-val">${planPct.toFixed(1)}%</span><span class="plan-delta ${dcls}">${dpp>0?'+':''}${dpp.toFixed(1)}pp</span></div>`;
        }
      }
      out += `<td${fc(row)}>${fmtPct(pct)}${pHtml}</td>`;
      if (showYoY) {
        const pr = getRow(prevYear(activeYear), m);
        const prevRev = _rev(pr);
        out += `<td class="yoy">${fmtPct(Math.abs(prevRev) > 0.005 ? _v(pr)/prevRev*100 : 0)}</td>`;
      }
    }
    const a = getAnnualEffective(activeYear);
    const ytdRev = _rev(a);
    const ytdPct = Math.abs(ytdRev) > 0.005 ? _v(a)/ytdRev*100 : 0;
    const ytdPlanRev = _planRev(a);
    let ytdPlanHtml = '';
    if (hasPlanAny && Math.abs(ytdPlanRev) > 0.005) {
      const ytdPlanPct = ytdPlanV/ytdPlanRev*100;
      const dpp = ytdPct - ytdPlanPct;
      const dcls = Math.abs(dpp) < 0.1 ? 'plan-neu' : (dpp > 0 ? 'plan-pos' : 'plan-neg');
      ytdPlanHtml = `<div class="plan-sub"><span class="plan-val">${ytdPlanPct.toFixed(1)}%</span><span class="plan-delta ${dcls}">${dpp>0?'+':''}${dpp.toFixed(1)}pp</span></div>`;
    }
    out += `<td>${fmtPct(ytdPct)}${ytdPlanHtml}</td>`;
    if (showYoY) {
      const pa = getAnnual(prevYear(activeYear));
      const pyRev = _rev(pa);
      out += `<td class="yoy">${fmtPct(Math.abs(pyRev) > 0.005 ? _v(pa)/pyRev*100 : 0)}</td>`;
    }
    out += '</tr>';
    b += out;
  };

  // ═══ HERSTELLUNGSKOSTEN (COGS) — Buckets mit kind='cogs' separat ══
  // Werden vor den übrigen Bucket-Sektionen gerendert, damit direkt
  // darunter Rohertrag + Gross Margin als Zwischensumme stehen.
  const cogsBucketDefs  = UKV_BUCKETS.filter(d => d.kind === 'cogs');
  const otherBucketDefs = UKV_BUCKETS.filter(d => d.kind !== 'cogs');
  const cogsKeys = [], cogsSigns = [];
  for (const bdef of cogsBucketDefs) {
    const r = renderBucket(bdef);
    cogsKeys.push(...r.keys); cogsSigns.push(...r.signs);
  }

  // ═══ ROHERTRAG + GROSS MARGIN % — nur wenn COGS-Bucket Daten hat ═══
  if (cogsKeys.length) {
    renderSubtotal('Rohertrag (Gross Profit)', 'Gross Margin %',
      [...revenueKeys, ...cogsKeys],
      [...revenueKeys.map(() => 1), ...cogsSigns]);
  }

  // ═══ Übrige Bucket-Sektionen (GAD/SAL/OPS/DEV etc.) ═════════════
  // Kein eigener Sektions-Header mehr — die Bucket-Labels sprechen für sich.
  // Ein Bucket mit `subtotal` zieht danach eine Zwischensumme über Erlöse
  // minus alle bis dahin gerenderten Kosten — damit lässt sich eine
  // gestaffelte Deckungsbeitragsrechnung rein über die Konfiguration bauen.
  const otherCostKeys = [], otherCostSigns = [];
  for (const bdef of otherBucketDefs) {
    const r = renderBucket(bdef);
    otherCostKeys.push(...r.keys); otherCostSigns.push(...r.signs);
    if (bdef.subtotal && (r.keys.length || otherCostKeys.length)) {
      renderSubtotal(bdef.subtotal, bdef.subtotal_margin || '',
        [...revenueKeys, ...cogsKeys, ...otherCostKeys],
        [...revenueKeys.map(() => 1), ...cogsSigns, ...otherCostSigns]);
    }
  }
  // für EBITDA-Rechnung — Signs laufen paarweise mit (Aktivierungsabzug +1)
  const costKeys  = [...cogsKeys, ...otherCostKeys];
  const costSigns = [...cogsSigns, ...otherCostSigns];

  // ═══ ILV-AUFWAND (Intercompany-Bezüge, eigener Block) ════════════
  // Period-aware Filter: blende ILV-Positions aus, die im aktiven Jahr
  // durchgängig 0 sind (z. B. 2026 hat ilvAufwandHausverw/Helpdesk/Software,
  // 2025 nutzt stattdessen ilvLizenzen/ilvBesLeistungen).
  const ilvExp = (groups.ilv_expense || []).filter(p => hasBsData(months, p.id));
  if (ilvExp.length) {
    const ilvKeys = ilvExp.map(p => p.id);
    b += `<tr class="section-header collapsible" onclick="toggleChildren(this)"><td class="section-toggle collapsed">ILV-AUFWAND</td>${computedCells(months, ilvKeys, ilvKeys.map(() => -1))}</tr>`;
    for (const p of ilvExp) {
      b += `<tr class="child-row"><td>${esc(p.name)}</td>${cells(months, p.id, true)}</tr>`;
    }
    costKeys.push(...ilvKeys);
    costSigns.push(...ilvKeys.map(() => -1));
  }

  // EBITDA = Revenue − (Bucket-Σ + ILV-Σ)
  const ebitdaKeys  = [...revenueKeys, ...costKeys];
  const ebitdaSigns = [...revenueKeys.map(() => 1), ...costSigns];
  b += `<tr class="highlight"><td>EBITDA</td>${computedCells(months, ebitdaKeys, ebitdaSigns)}</tr>`;

  // EBITDA Margin % — analog zu Gross Margin % (legacy): EBITDA / Revenue,
  // Plan-pp-Delta wenn Plan-Daten vorhanden.
  if ((groups.revenue || []).length) {
    const revPositions = groups.revenue || [];
    const _rev     = row => revPositions.reduce((s,p) => s +  getVal(row,p.id),         0);
    const _planRev = row => revPositions.reduce((s,p) => s + (row['plan_'+p.id] || 0),  0);
    const _eb      = row => ebitdaKeys.reduce(
      (s,k,i) => s + ebitdaSigns[i] * getVal(row, k), 0);
    const _planEb  = row => ebitdaKeys.reduce(
      (s,k,i) => s + ebitdaSigns[i] * (row['plan_'+k] || 0), 0);
    let ebYtdPlan = 0; let ebHasPlanAny = false;
    let out = '<tr class="margin-row"><td>EBITDA Margin %</td>';
    for (const m of months) {
      const row = getRow(activeYear, m);
      const rev = _rev(row);
      const eb  = Math.abs(rev) > 0.005 ? _eb(row)/rev*100 : 0;
      let pHtml = '';
      if (row._has_plan) {
        const planRev = _planRev(row);
        if (Math.abs(planRev) > 0.005) {
          ebHasPlanAny = true;
          ebYtdPlan += _planEb(row);
          const planEb = _planEb(row)/planRev*100;
          const dpp = eb - planEb;
          const dcls = Math.abs(dpp) < 0.1 ? 'plan-neu' : (dpp > 0 ? 'plan-pos' : 'plan-neg');
          pHtml = `<div class="plan-sub"><span class="plan-val">${planEb.toFixed(1)}%</span><span class="plan-delta ${dcls}">${dpp>0?'+':''}${dpp.toFixed(1)}pp</span></div>`;
        }
      }
      out += `<td${fc(row)}>${fmtPct(eb)}${pHtml}</td>`;
      if (showYoY) {
        const pr = getRow(prevYear(activeYear), m);
        const prevRev = _rev(pr);
        out += `<td class="yoy">${fmtPct(Math.abs(prevRev) > 0.005 ? _eb(pr)/prevRev*100 : 0)}</td>`;
      }
    }
    const a = getAnnualEffective(activeYear);
    const ytdRev = _rev(a);
    const ytdEb  = Math.abs(ytdRev) > 0.005 ? _eb(a)/ytdRev*100 : 0;
    const ytdPlanRev = _planRev(a);
    let ytdPlanEbHtml = '';
    if (ebHasPlanAny && Math.abs(ytdPlanRev) > 0.005) {
      const ytdPlanEb = ebYtdPlan/ytdPlanRev*100;
      const dpp = ytdEb - ytdPlanEb;
      const dcls = Math.abs(dpp) < 0.1 ? 'plan-neu' : (dpp > 0 ? 'plan-pos' : 'plan-neg');
      ytdPlanEbHtml = `<div class="plan-sub"><span class="plan-val">${ytdPlanEb.toFixed(1)}%</span><span class="plan-delta ${dcls}">${dpp>0?'+':''}${dpp.toFixed(1)}pp</span></div>`;
    }
    out += `<td>${fmtPct(ytdEb)}${ytdPlanEbHtml}</td>`;
    if (showYoY) {
      const pa = getAnnual(prevYear(activeYear));
      const pyRev = _rev(pa);
      out += `<td class="yoy">${fmtPct(Math.abs(pyRev) > 0.005 ? _eb(pa)/pyRev*100 : 0)}</td>`;
    }
    out += '</tr>';
    b += out;
  }

  // Abschreibungen
  const depr = groups.depreciation || [];
  for (const p of depr) b += renderPosRow(p);
  const deprKeys  = depr.map(p => p.id);
  const ebitKeys  = [...ebitdaKeys, ...deprKeys];
  const ebitSigns = [...ebitdaSigns, ...deprKeys.map(() => -1)];
  b += `<tr class="highlight"><td>EBIT</td>${computedCells(months, ebitKeys, ebitSigns)}</tr>`;

  // Finanz- & neutrales Ergebnis (klickbarer Summenheader, Kinder eingeklappt
  // wie die UKV-Blöcke oben). Gemischte Vorzeichen erlaubt — sonstNeutral
  // (credit/income) neben Zinsen/Steuern (debit/expense).
  const fin = groups.financial || [];
  const finKeys  = fin.map(p => p.id);
  const finSigns = fin.map(p => p.sign === 'debit' ? -1 : 1);
  if (fin.length) {
    b += `<tr class="section-header collapsible" data-section="financial" onclick="toggleChildren(this)"><td class="section-toggle collapsed">FINANZ- & NEUTRALES ERGEBNIS</td>${computedCells(months, finKeys, finSigns)}</tr>`;
    for (const p of fin) b += renderPosRow(p, 'child-row');
  }
  const ebtKeys  = [...ebitKeys, ...finKeys];
  const ebtSigns = [...ebitSigns, ...finSigns];
  b += `<tr class="highlight"><td>EBT (Ergebnis vor Steuern)</td>${computedCells(months, ebtKeys, ebtSigns)}</tr>`;

  document.getElementById('guvTable').innerHTML = header + b;
}

// HTML-Escaping für User-generierte Labels (Position-Namen aus tenant.json).
function esc(s) {
  return String(s ?? '').replace(/[&<>"']/g, c => ({
    '&':'&amp;', '<':'&lt;', '>':'&gt;', '"':'&quot;', "'":'&#39;'
  }[c]));
}

function renderAll() {
  // Generic-Mode: eigene data-driven Renderer für beide Sichten. Der Legacy-
  // renderGuV() bleibt ausschließlich für Mandanten mit dashboard_mode=ukv_legacy.
  if (DASHBOARD_MODE === "generic") {
    renderKPIsGeneric();
    if (showUKV && UKV_AVAILABLE) renderGuVGenericUKV();
    else renderGuVGeneric();
  } else {
    renderKPIs();
    renderGuV();
  }
  renderCF();
  renderBS();
  roundForecastDisplay();
}

// ─── Init ──────────────────────────────────────────────────────────
// Toggle-Buttons und Body-Klasse mit den Default-States synchronisieren,
// bevor das erste renderAll() läuft — sonst blendet z. B. showForecast=false
// die Forecast-Spalten erst nach einem User-Klick aus (CSS-Trigger via
// body.hide-forecast). Gleiches für UKV-Toggle-Label + GuV-Title.
document.getElementById('forecastToggle').classList.toggle('active', showForecast);
document.body.classList.toggle('hide-forecast', !showForecast);
document.getElementById('yoyToggle').classList.toggle('active', showYoY);
document.body.classList.toggle('show-yoy', showYoY);
document.getElementById('planToggle').classList.toggle('active', showPlan);
document.body.classList.toggle('show-plan', showPlan);
// Erlöse-Toggle: sinnvoll, wenn der Tenant entweder mehr als eine
// operative Umsatz-Position hat (`revenue` + `ilv_revenue` zusammen, z. B.
// eine Holding mit Verwaltungserlösen + mehreren ILV-Erlösen) ODER ein expliziter
// `revenue_types`-Sub-Breakdown definiert ist (z. B. mit fixen
// Annahme-Shares 50/30/20). Bei Single-Revenue ohne Types
// bleibt der Button ausgeblendet.
const REVENUE_HAS_TYPES =
  POSITIONS_META.filter(p => p.category === 'revenue' || p.category === 'ilv_revenue').length > 1
  || (Array.isArray(REVENUE_TYPES) && REVENUE_TYPES.length > 0);
if (!REVENUE_HAS_TYPES) {
  const t = document.getElementById('revTypeToggle');
  if (t) t.style.display = 'none';
  showRevenueByType = true;
} else {
  document.getElementById('revTypeToggle').classList.toggle('active', showRevenueByType);
}

// Toggle-Sichtbarkeit hängt an UKV_AVAILABLE (Daten-Frage), nicht am
// Dashboard-Mode. Fehlt `ukv_buckets.position_mapping`, wäre der Toggle
// leer — deshalb ausblenden, bis die Admin-Konfig steht.
if (!UKV_AVAILABLE) {
  const t = document.getElementById('gkvUkvToggle');
  if (t) t.style.display = 'none';
  showUKV = false;
  document.getElementById('guvTitle').textContent = 'Gewinn- und Verlustrechnung';
} else {
  document.getElementById('gkvUkvToggle').classList.toggle('active', showUKV);
  document.getElementById('guvTitle').textContent = showUKV
    ? 'Gewinn- und Verlustrechnung (UKV)'
    : 'Gewinn- und Verlustrechnung (GKV)';
}
renderYearTabs();
renderAll();