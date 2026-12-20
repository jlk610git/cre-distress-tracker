/* CRE Distress Radar — Frontend Logic */

const state = {
  latest: null,
  changes: null,
  activeTab: 'changes',
  changeType: 'all',
  newsStage: 'all',
  sortField: 'loan_balance',
  sortDir: 'desc',
  watchlist: new Set(JSON.parse(localStorage.getItem('cre_watchlist') || '[]')),
  map: null,
  markerLayer: null,
  selectedPropertyId: null,
};

const fmtMoney = (n) => {
  if (n === null || n === undefined || Number.isNaN(n)) return '—';
  if (n >= 1e9) return `$${(n / 1e9).toFixed(2)}B`;
  if (n >= 1e6) return `$${(n / 1e6).toFixed(1)}M`;
  if (n >= 1e3) return `$${(n / 1e3).toFixed(0)}K`;
  return `$${n.toLocaleString()}`;
};

const fmtInt = (n) => (n === null || n === undefined ? '—' : Number(n).toLocaleString());

const escapeHtml = (str) =>
  String(str ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');

const severityBadgeClass = (sev) => {
  if (sev >= 5) return 'badge-red';
  if (sev >= 3) return 'badge-amber';
  return 'badge-cyan';
};

const changeTypeLabel = (t) => {
  const map = {
    new_property: ['New Property', 'badge-cyan'],
    status_escalation: ['Escalation', 'badge-red'],
    valuation_cut: ['Valuation Cut', 'badge-amber'],
    special_servicing: ['Special Servicing', 'badge-amber'],
    new_headline: ['Distress Wire', 'badge-purple'],
  };
  return map[t] || [t, 'badge-muted'];
};

function saveWatchlist() {
  localStorage.setItem('cre_watchlist', JSON.stringify([...state.watchlist]));
  document.getElementById('watchlistCount').textContent = state.watchlist.size;
}

function toggleWatch(propId, e) {
  if (e) e.stopPropagation();
  if (state.watchlist.has(propId)) {
    state.watchlist.delete(propId);
  } else {
    state.watchlist.add(propId);
  }
  saveWatchlist();
  renderPropertiesTable();
  if (state.selectedPropertyId === propId) {
    updateDrawerStarBtn(propId);
  }
}

async function init() {
  saveWatchlist();
  bindEvents();

  try {
    const [latestRes, changesRes] = await Promise.all([
      fetch('data/latest.json', { cache: 'no-store' }),
      fetch('data/changes.json', { cache: 'no-store' }),
    ]);
    state.latest = await latestRes.json();
    state.changes = await changesRes.json();
  } catch (err) {
    document.getElementById('updatedText').textContent = 'Data not loaded yet';
    document.getElementById('changesContainer').innerHTML =
      `<div class="empty-state">Could not load <code>docs/data/latest.json</code>. Run <code>python3 scripts/update_data.py</code> or serve via HTTP / GitHub Pages.</div>`;
    return;
  }

  renderHeaderAndKpis();
  populateFilterDropdowns();
  renderChanges();
  renderPropertiesTable();
  renderNews();
}

function renderHeaderAndKpis() {
  const { updated_at, kpis } = state.latest;
  const dt = updated_at ? updated_at.replace('T', ' ').replace('Z', ' UTC') : '—';
  document.getElementById('updatedText').textContent = `Updated ${dt}`;

  document.getElementById('kpiDebt').textContent = fmtMoney(kpis.total_distressed_debt);
  document.getElementById('kpiProps').textContent = fmtInt(kpis.total_properties);
  document.getElementById('kpiCritical').textContent = fmtInt(kpis.foreclosure_reo_count);
  document.getElementById('kpiHaircut').textContent =
    kpis.avg_valuation_haircut_pct > 0 ? `-${kpis.avg_valuation_haircut_pct}%` : '—';

  const todayChanges = state.changes?.today_count ?? kpis.new_changes_today ?? 0;
  document.getElementById('kpiChanges').textContent = `+${todayChanges}`;
  document.getElementById('changesBadge').textContent = todayChanges;
  document.getElementById('propsBadge').textContent = kpis.total_properties;
  document.getElementById('newsBadge').textContent = kpis.news_count;
}

function populateFilterDropdowns() {
  const props = state.latest.properties || [];
  const types = [...new Set(props.map((p) => p.property_type).filter(Boolean))].sort();
  const stages = [...new Set(props.map((p) => p.distress_stage).filter(Boolean))].sort();

  const typeOpts = '<option value="all">All Property Types</option>' +
    types.map((t) => `<option value="${escapeHtml(t)}">${escapeHtml(t)}</option>`).join('');
  document.getElementById('mapTypeFilter').innerHTML = typeOpts;
  document.getElementById('propTypeFilter').innerHTML = typeOpts;

  document.getElementById('propStageFilter').innerHTML =
    '<option value="all">All Distress Stages</option>' +
    stages.map((s) => `<option value="${escapeHtml(s)}">${escapeHtml(s)}</option>`).join('');
}

function switchTab(tabName) {
  state.activeTab = tabName;
  document.querySelectorAll('.tab').forEach((btn) => {
    btn.classList.toggle('active', btn.dataset.tab === tabName);
  });
  document.querySelectorAll('.tab-panel').forEach((panel) => {
    panel.classList.toggle('active', panel.id === `panel-${tabName}`);
  });
  if (tabName === 'map') {
    ensureMap();
    setTimeout(() => {
      state.map.invalidateSize();
      renderMapMarkers();
    }, 60);
  }
}

/* ---------- TAB 1: NEW CHANGES ---------- */
function renderChanges() {
  const container = document.getElementById('changesContainer');
  const all = state.changes?.changes || [];
  const q = (document.getElementById('changeSearch').value || '').trim().toLowerCase();

  const filtered = all.filter((c) => {
    if (state.changeType !== 'all' && c.type !== state.changeType) return false;
    if (q) {
      const hay = `${c.title} ${c.location} ${c.summary} ${c.property_type}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });

  if (!filtered.length) {
    container.innerHTML = `<div class="empty-state">No changes match your filter yet. Daily runs automatically log new distressed filings, escalations, and appraisal cuts here.</div>`;
    return;
  }

  // Group by date
  const byDate = {};
  for (const c of filtered) {
    const d = c.date || 'Unknown';
    if (!byDate[d]) byDate[d] = [];
    byDate[d].push(c);
  }

  const runDate = state.changes?.run_date;
  const propMap = new Map((state.latest?.properties || []).map((p) => [p.id, p]));

  container.innerHTML = Object.entries(byDate)
    .map(([date, items]) => {
      const label = date === runDate ? `${date} — Latest Run` : date;
      const cards = items
        .map((c) => {
          const [tLabel, tClass] = changeTypeLabel(c.type);
          const hasProp = propMap.has(c.property_id);
          return `
            <article class="change-card">
              <div class="change-main">
                <div class="change-top">
                  <span class="badge ${tClass}">${escapeHtml(tLabel)}</span>
                  ${c.property_type ? `<span class="badge badge-muted">${escapeHtml(c.property_type)}</span>` : ''}
                  <span class="meta-text">${escapeHtml(c.location || 'Nationwide')}</span>
                </div>
                <div class="change-title">${escapeHtml(c.title)}</div>
                <div class="change-summary">${escapeHtml(c.summary)}</div>
                <div class="change-diff">
                  <span class="change-old">${escapeHtml(c.old_value)}</span>
                  <span class="change-arrow">→</span>
                  <span class="change-new">${escapeHtml(c.new_value)}</span>
                </div>
              </div>
              <div class="change-actions">
                ${c.loan_balance ? `<div class="change-amount mono">${fmtMoney(c.loan_balance)}</div>` : ''}
                ${hasProp ? `<button class="link-btn" onclick="openDrawer('${c.property_id}')">Inspect Property →</button>` : ''}
                ${c.source_url ? `<a class="link-btn" href="${escapeHtml(c.source_url)}" target="_blank" rel="noopener">Source Filing ↗</a>` : ''}
              </div>
            </article>
          `;
        })
        .join('');
      return `
        <div class="changes-date-group">
          <div class="changes-date-header">${escapeHtml(label)} <span class="badge badge-muted">${items.length}</span></div>
          ${cards}
        </div>
      `;
    })
    .join('');
}

/* ---------- TAB 2: INTERACTIVE MAP ---------- */
function ensureMap() {
  if (state.map) return;
  state.map = L.map('map', { center: [39.5, -98.35], zoom: 4, minZoom: 3 });
  L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png', {
    attribution: '&copy; OpenStreetMap contributors',
    maxZoom: 19,
  }).addTo(state.map);
  state.markerLayer = L.layerGroup().addTo(state.map);
}

function renderMapMarkers() {
  if (!state.map || !state.latest) return;
  state.markerLayer.clearLayers();

  const typeFilter = document.getElementById('mapTypeFilter').value;
  const stageFilter = document.getElementById('mapStageFilter').value;
  const minLoan = Number(document.getElementById('mapMinLoanFilter').value || 0);
  const showNews = document.getElementById('mapShowNews').checked;

  let count = 0;

  for (const p of state.latest.properties || []) {
    if (p.lat == null || p.lon == null) continue;
    if (typeFilter !== 'all' && p.property_type !== typeFilter) continue;
    if ((p.loan_balance || 0) < minLoan) continue;
    if (stageFilter === 'critical' && p.severity < 5) continue;
    if (stageFilter === 'high' && (p.severity < 3 || p.severity >= 5)) continue;
    if (stageFilter === 'watch' && p.severity >= 3) continue;

    const color = p.severity >= 5 ? '#ef4444' : p.severity >= 3 ? '#f59e0b' : '#38bdf8';
    const radius = Math.max(6, Math.min(20, Math.sqrt((p.loan_balance || 10e6) / 1e6) * 1.15));

    const marker = L.circleMarker([p.lat, p.lon], {
      radius,
      fillColor: color,
      color: '#ffffff',
      weight: 1,
      opacity: 0.85,
      fillOpacity: 0.72,
    });

    const haircutTxt =
      p.haircut_pct == null
        ? '—'
        : p.haircut_pct > 0
        ? `-${p.haircut_pct}%`
        : p.haircut_pct < 0
        ? `+${Math.abs(p.haircut_pct)}%`
        : '0%';
    marker.bindPopup(`
      <div class="popup-title">${escapeHtml(p.name)}</div>
      <div class="popup-meta">${escapeHtml(p.city)}, ${escapeHtml(p.state)} · ${escapeHtml(p.property_type)}</div>
      <div class="popup-stats">
        <strong>Stage:</strong> ${escapeHtml(p.distress_stage)}<br/>
        <strong>Loan Balance:</strong> ${fmtMoney(p.loan_balance)}<br/>
        <strong>Appraisal Haircut:</strong> ${haircutTxt}<br/>
        <strong>DSCR / Occ:</strong> ${p.dscr ?? '—'}x / ${p.occupancy_pct != null ? p.occupancy_pct + '%' : '—'}
      </div>
      <button class="link-btn" onclick="openDrawer('${p.id}')">Open Full Details →</button>
    `);
    marker.addTo(state.markerLayer);
    count++;
  }

  if (showNews) {
    for (const n of state.latest.news || []) {
      if (n.lat == null || n.lon == null) continue;
      const marker = L.circleMarker([n.lat, n.lon], {
        radius: 6,
        fillColor: '#a855f7',
        color: '#f3e8ff',
        weight: 1,
        opacity: 0.9,
        fillOpacity: 0.75,
      });
      marker.bindPopup(`
        <div class="popup-title">${escapeHtml(n.title)}</div>
        <div class="popup-meta">${escapeHtml(n.publisher)} · ${escapeHtml(n.pub_date)} · ${escapeHtml(n.stage)}</div>
        <a class="link-btn" href="${escapeHtml(n.url)}" target="_blank" rel="noopener">Read Article ↗</a>
      `);
      marker.addTo(state.markerLayer);
      count++;
    }
  }

  document.getElementById('mapCountLabel').textContent = `${count} markers shown`;
}

/* ---------- TAB 3: ALL PROPERTIES TABLE ---------- */
function renderPropertiesTable() {
  if (!state.latest) return;
  const q = (document.getElementById('propSearch').value || '').trim().toLowerCase();
  const typeFilter = document.getElementById('propTypeFilter').value;
  const stageFilter = document.getElementById('propStageFilter').value;
  const minLoan = Number(document.getElementById('propMinLoanFilter').value || 0);
  const watchOnly = document.getElementById('propWatchlistOnly').checked;

  let rows = (state.latest.properties || []).filter((p) => {
    if (watchOnly && !state.watchlist.has(p.id)) return false;
    if (typeFilter !== 'all' && p.property_type !== typeFilter) return false;
    if (stageFilter !== 'all' && p.distress_stage !== stageFilter) return false;
    if ((p.loan_balance || 0) < minLoan) return false;
    if (q) {
      const hay = `${p.name} ${p.address} ${p.city} ${p.state} ${p.largest_tenant} ${(p.trusts || []).join(' ')}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });

  const f = state.sortField;
  const dir = state.sortDir === 'asc' ? 1 : -1;
  rows.sort((a, b) => {
    const va = a[f] ?? (typeof a[f] === 'number' ? -1e18 : '');
    const vb = b[f] ?? (typeof b[f] === 'number' ? -1e18 : '');
    if (typeof va === 'number' && typeof vb === 'number') return (va - vb) * dir;
    return String(va).localeCompare(String(vb)) * dir;
  });

  document.getElementById('propCountLabel').textContent = `${rows.length} properties`;
  const tbody = document.getElementById('propertiesTbody');

  if (!rows.length) {
    tbody.innerHTML = `<tr><td colspan="9" style="text-align:center;padding:36px;color:var(--text-muted)">No properties match your filters.</td></tr>`;
    return;
  }

  tbody.innerHTML = rows
    .map((p) => {
      const starred = state.watchlist.has(p.id);
      const haircutHtml =
        p.haircut_pct != null && p.haircut_pct > 0
          ? `<span style="color:#f87171;font-weight:600">-${p.haircut_pct}%</span>`
          : p.haircut_pct != null
          ? `<span style="color:#6ee7b7">${p.haircut_pct > 0 ? '-' : '+'}${Math.abs(p.haircut_pct)}%</span>`
          : '—';
      const dscrTxt = p.dscr != null ? `${p.dscr}x` : '—';
      const occTxt = p.occupancy_pct != null ? `${p.occupancy_pct}%` : '—';

      return `
        <tr onclick="openDrawer('${p.id}')">
          <td>
            <button class="star-btn ${starred ? 'starred' : ''}" onclick="toggleWatch('${p.id}', event)" title="Toggle Watchlist">
              ${starred ? '★' : '☆'}
            </button>
          </td>
          <td>
            <div class="prop-name">${escapeHtml(p.name)}</div>
            <div class="prop-addr">${escapeHtml(p.address || '')}${p.largest_tenant ? ` · Tenant: ${escapeHtml(p.largest_tenant)}` : ''}</div>
          </td>
          <td><span class="badge badge-muted">${escapeHtml(p.property_type)}</span></td>
          <td>${escapeHtml(p.city)}, ${escapeHtml(p.state)}</td>
          <td><span class="badge ${severityBadgeClass(p.severity)}">${escapeHtml(p.distress_stage)}</span></td>
          <td class="num mono" style="font-weight:600">${fmtMoney(p.loan_balance)}</td>
          <td class="num mono">${haircutHtml}</td>
          <td class="num mono">${dscrTxt} / ${occTxt}</td>
          <td class="mono" style="font-size:12px;color:var(--text-muted)">${escapeHtml(p.report_date || p.filing_date || '—')}</td>
        </tr>
      `;
    })
    .join('');
}

/* ---------- TAB 4: DISTRESS WIRE (NEWS) ---------- */
function renderNews() {
  const container = document.getElementById('newsContainer');
  const items = state.latest?.news || [];
  const q = (document.getElementById('newsSearch').value || '').trim().toLowerCase();

  const filtered = items.filter((n) => {
    if (state.newsStage !== 'all' && n.stage !== state.newsStage) return false;
    if (q) {
      const hay = `${n.title} ${n.summary} ${n.city} ${n.state} ${n.publisher}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });

  if (!filtered.length) {
    container.innerHTML = `<div class="empty-state">No distress wire articles match your filter.</div>`;
    return;
  }

  container.innerHTML = filtered
    .map((n) => {
      const loc = [n.city, n.state].filter(Boolean).join(', ');
      return `
        <article class="news-card">
          <div class="news-top">
            <span class="badge badge-purple">${escapeHtml(n.stage)}</span>
            ${n.amount ? `<span class="badge badge-amber mono">${fmtMoney(n.amount)}</span>` : ''}
            ${loc ? `<span class="badge badge-muted">${escapeHtml(loc)}</span>` : ''}
          </div>
          <a class="news-title" href="${escapeHtml(n.url)}" target="_blank" rel="noopener">${escapeHtml(n.title)}</a>
          <p class="news-desc">${escapeHtml(n.summary)}</p>
          <div class="news-footer">
            <span>${escapeHtml(n.publisher)}</span>
            <span class="mono">${escapeHtml(n.pub_date)}</span>
          </div>
        </article>
      `;
    })
    .join('');
}

/* ---------- SLIDE-OVER DRAWER ---------- */
function updateDrawerStarBtn(propId) {
  const btn = document.getElementById('drawerStarBtn');
  const starred = state.watchlist.has(propId);
  btn.textContent = starred ? '★ Watching' : '☆ Watch';
  btn.classList.toggle('active', starred);
}

window.openDrawer = function (propId) {
  const prop = (state.latest?.properties || []).find((p) => p.id === propId);
  if (!prop) return;
  state.selectedPropertyId = propId;

  document.getElementById('drawerBadges').innerHTML = `
    <span class="badge ${severityBadgeClass(prop.severity)}">${escapeHtml(prop.distress_stage)}</span>
    <span class="badge badge-muted">${escapeHtml(prop.property_type)}</span>
    <span class="badge badge-muted">${escapeHtml(prop.source)}</span>
  `;
  document.getElementById('drawerTitle').textContent = prop.name;
  document.getElementById('drawerAddress').textContent =
    [prop.address, prop.city, prop.state, prop.zip].filter(Boolean).join(', ');
  updateDrawerStarBtn(propId);

  const haircutStr =
    prop.haircut_pct != null ? `${prop.haircut_pct > 0 ? '-' : '+'}${Math.abs(prop.haircut_pct)}%` : '—';

  document.getElementById('drawerBody').innerHTML = `
    <div class="detail-grid">
      <div class="detail-box">
        <label>Current Loan Balance</label>
        <span class="mono">${fmtMoney(prop.loan_balance)}</span>
      </div>
      <div class="detail-box">
        <label>Original Balance</label>
        <span class="mono">${fmtMoney(prop.original_balance)}</span>
      </div>
      <div class="detail-box">
        <label>Latest Valuation</label>
        <span class="mono">${fmtMoney(prop.valuation_recent)} (${haircutStr})</span>
      </div>
      <div class="detail-box">
        <label>Securitization Valuation</label>
        <span class="mono">${fmtMoney(prop.valuation_orig)}</span>
      </div>
      <div class="detail-box">
        <label>DSCR / Occupancy</label>
        <span class="mono">${prop.dscr ?? '—'}x / ${prop.occupancy_pct != null ? prop.occupancy_pct + '%' : '—'}</span>
      </div>
      <div class="detail-box">
        <label>Appraisal Reduction (ARA)</label>
        <span class="mono">${fmtMoney(prop.ara)}</span>
      </div>
    </div>

    <div class="detail-section">
      <h3>Distress &amp; Servicing Details</h3>
      <div class="kv-row"><span class="k">Payment Status</span><span class="v">${escapeHtml(prop.payment_status || '—')}</span></div>
      <div class="kv-row"><span class="k">Property Status</span><span class="v">${escapeHtml(prop.property_status || '—')}</span></div>
      <div class="kv-row"><span class="k">Workout Strategy</span><span class="v">${escapeHtml(prop.workout_strategy || '—')}</span></div>
      <div class="kv-row"><span class="k">Special Servicer Transfer</span><span class="v mono">${escapeHtml(prop.special_servicer_date || '—')}</span></div>
      <div class="kv-row"><span class="k">Paid-Through Date</span><span class="v mono">${escapeHtml(prop.paid_through_date || '—')}</span></div>
      <div class="kv-row"><span class="k">Maturity Date</span><span class="v mono">${escapeHtml(prop.maturity_date || '—')}</span></div>
      <div class="kv-row"><span class="k">Primary Servicer</span><span class="v">${escapeHtml(prop.servicer || '—')}</span></div>
    </div>

    <div class="detail-section">
      <h3>Asset Profile</h3>
      <div class="kv-row"><span class="k">Net Rentable Sq Ft</span><span class="v mono">${fmtInt(prop.sqft)}</span></div>
      <div class="kv-row"><span class="k">Year Built</span><span class="v mono">${escapeHtml(prop.year_built || '—')}</span></div>
      <div class="kv-row"><span class="k">Largest Tenant</span><span class="v">${escapeHtml(prop.largest_tenant || '—')}</span></div>
      <div class="kv-row"><span class="k">CMBS Trust(s)</span><span class="v">${escapeHtml((prop.trusts || [prop.trust_name]).join(', '))}</span></div>
      <div class="kv-row"><span class="k">Latest Report Date</span><span class="v mono">${escapeHtml(prop.report_date || '—')}</span></div>
    </div>

    <div style="margin-top:16px">
      <a class="btn-ghost" href="${escapeHtml(prop.source_url)}" target="_blank" rel="noopener" style="text-decoration:none">
        Open SEC EDGAR Form ABS-EE Filing ↗
      </a>
    </div>
  `;

  document.getElementById('drawerBackdrop').classList.remove('hidden');
  document.getElementById('propertyDrawer').classList.remove('hidden');
};

function closeDrawer() {
  state.selectedPropertyId = null;
  document.getElementById('drawerBackdrop').classList.add('hidden');
  document.getElementById('propertyDrawer').classList.add('hidden');
}

function bindEvents() {
  document.querySelectorAll('.tab').forEach((btn) => {
    btn.addEventListener('click', () => switchTab(btn.dataset.tab));
  });

  document.getElementById('kpiChangesCard').addEventListener('click', () => switchTab('changes'));

  document.getElementById('watchlistQuickBtn').addEventListener('click', () => {
    switchTab('properties');
    const cb = document.getElementById('propWatchlistOnly');
    cb.checked = !cb.checked;
    renderPropertiesTable();
  });

  // Changes filters
  document.querySelectorAll('#changeTypePills .pill').forEach((p) => {
    p.addEventListener('click', () => {
      document.querySelectorAll('#changeTypePills .pill').forEach((x) => x.classList.remove('active'));
      p.classList.add('active');
      state.changeType = p.dataset.type;
      renderChanges();
    });
  });
  document.getElementById('changeSearch').addEventListener('input', renderChanges);

  // Map filters
  ['mapTypeFilter', 'mapStageFilter', 'mapMinLoanFilter', 'mapShowNews'].forEach((id) => {
    document.getElementById(id).addEventListener('change', renderMapMarkers);
  });

  // Table filters & sorting
  ['propSearch', 'propTypeFilter', 'propStageFilter', 'propMinLoanFilter', 'propWatchlistOnly'].forEach((id) => {
    const ev = id === 'propSearch' ? 'input' : 'change';
    document.getElementById(id).addEventListener(ev, renderPropertiesTable);
  });
  document.querySelectorAll('.data-table th.sortable').forEach((th) => {
    th.addEventListener('click', () => {
      const f = th.dataset.sort;
      if (state.sortField === f) {
        state.sortDir = state.sortDir === 'desc' ? 'asc' : 'desc';
      } else {
        state.sortField = f;
        state.sortDir = typeof f === 'string' && ['name', 'property_type', 'state'].includes(f) ? 'asc' : 'desc';
      }
      renderPropertiesTable();
    });
  });

  // News filters
  document.querySelectorAll('#newsStagePills .pill').forEach((p) => {
    p.addEventListener('click', () => {
      document.querySelectorAll('#newsStagePills .pill').forEach((x) => x.classList.remove('active'));
      p.classList.add('active');
      state.newsStage = p.dataset.stage;
      renderNews();
    });
  });
  document.getElementById('newsSearch').addEventListener('input', renderNews);

  // Drawer
  document.getElementById('drawerCloseBtn').addEventListener('click', closeDrawer);
  document.getElementById('drawerBackdrop').addEventListener('click', closeDrawer);
  document.getElementById('drawerStarBtn').addEventListener('click', () => {
    if (state.selectedPropertyId) toggleWatch(state.selectedPropertyId);
  });
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') closeDrawer();
  });
}

init();
