/* CRE Distress Radar — Full Institutional Alpha Terminal */

const state = {
  latest: null,
  changes: null,
  activeTab: 'changes',
  changeType: 'all',
  maturitySub: 'wall',
  tickerSector: 'all',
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

const fmtHaircut = (h) => {
  if (h === null || h === undefined) return '—';
  if (h > 0) return `-${h}%`;
  if (h < 0) return `+${Math.abs(h)}%`;
  return '0%';
};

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
    new_headline: ['Wire / Auction', 'badge-purple'],
  };
  return map[t] || [t, 'badge-muted'];
};

function matchesLoanBand(bal, band) {
  const v = bal || 0;
  if (band === 'direct') return v >= 2_000_000 && v < 10_000_000;
  if (band === '10m') return v >= 10_000_000;
  if (band === '25m') return v >= 25_000_000;
  if (band === '50m') return v >= 50_000_000;
  if (band === '100m') return v >= 100_000_000;
  return true;
}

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
  if (state.selectedPropertyId === propId) updateDrawerStarBtn(propId);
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
      `<div class="empty-state">Could not load <code>docs/data/latest.json</code>. Run <code>python3 scripts/update_data.py</code>.</div>`;
    return;
  }

  renderDigest();
  renderHeaderAndKpis();
  populateFilterDropdowns();
  renderChanges();
  renderPropertiesTable();
  renderMaturityTab();
  renderLossesTab();
  renderTickersTab();
  renderBanksTab();
  renderNews();
}

function renderDigest() {
  const d = state.latest?.daily_digest;
  if (!d) return;
  document.getElementById('digestHeadline').textContent = d.headline || 'Daily CRE Distress Brief';
  document.getElementById('digestEngine').textContent = d.engine || '';
  document.getElementById('digestBullets').innerHTML = (d.bullets || [])
    .map((b) => `<li>${escapeHtml(b)}</li>`)
    .join('');
  document.getElementById('digestAction').innerHTML = d.actionable_watch
    ? `<strong>Actionable Watch:</strong> ${escapeHtml(d.actionable_watch)}`
    : '';
}

function renderHeaderAndKpis() {
  const { updated_at, kpis } = state.latest;
  const dt = updated_at ? updated_at.replace('T', ' ').replace('Z', ' UTC') : '—';
  document.getElementById('updatedText').textContent = `Updated ${dt}`;

  document.getElementById('kpiDebt').textContent = fmtMoney(kpis.total_distressed_debt);
  document.getElementById('kpiDebtSub').textContent = `${fmtInt(kpis.total_properties)} distressed CMBS loans ≥ $2M`;
  document.getElementById('kpiDirect').textContent = fmtInt(kpis.direct_deals_count ?? 0);
  document.getElementById('kpiCritical').textContent = fmtInt(kpis.foreclosure_reo_count);
  document.getElementById('kpiHaircutSub').textContent =
    kpis.avg_valuation_haircut_pct > 0 ? `Avg haircut: -${kpis.avg_valuation_haircut_pct}%` : 'Highest severity tier';

  document.getElementById('kpiRecovery').textContent =
    kpis.avg_recovery_cents ? `${kpis.avg_recovery_cents}¢` : '—';
  document.getElementById('kpiMaturity').textContent = fmtMoney(kpis.maturity_wall_debt ?? 0);
  document.getElementById('kpiMaturitySub').textContent = `${fmtInt(kpis.maturity_wall_count ?? 0)} loans · ${fmtInt(kpis.tenant_cliffs_count ?? 0)} tenant cliffs`;

  const todayChanges = state.changes?.today_count ?? kpis.new_changes_today ?? 0;
  document.getElementById('kpiChanges').textContent = `+${todayChanges}`;
  document.getElementById('changesBadge').textContent = todayChanges;
  document.getElementById('propsBadge').textContent = kpis.total_properties;
  document.getElementById('maturityBadge').textContent = (kpis.maturity_wall_count ?? 0) + (kpis.tenant_cliffs_count ?? 0);
  document.getElementById('lossesBadge').textContent = kpis.realized_losses_count ?? 0;
  document.getElementById('tickersBadge').textContent = (state.latest.public_tickers || []).length;
  document.getElementById('banksBadge').textContent = (state.latest.fdic_banks || []).length;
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

  const lossTypes = [...new Set((state.latest.realized_losses || []).map((l) => l.property_type).filter(Boolean))].sort();
  document.getElementById('lossTypeFilter').innerHTML =
    '<option value="all">All Property Types</option>' +
    lossTypes.map((t) => `<option value="${escapeHtml(t)}">${escapeHtml(t)}</option>`).join('');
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
    container.innerHTML = `<div class="empty-state">No changes match your filter yet. Daily runs log new filings, escalations, and appraisal cuts here.</div>`;
    return;
  }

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
  const loanBand = document.getElementById('mapLoanBandFilter').value;
  const showMaturity = document.getElementById('mapShowMaturity').checked;
  const showNews = document.getElementById('mapShowNews').checked;

  let count = 0;

  for (const p of state.latest.properties || []) {
    if (p.lat == null || p.lon == null) continue;
    if (typeFilter !== 'all' && p.property_type !== typeFilter) continue;
    if (!matchesLoanBand(p.loan_balance, loanBand)) continue;
    if (stageFilter === 'critical' && p.severity < 5) continue;
    if (stageFilter === 'high' && (p.severity < 3 || p.severity >= 5)) continue;
    if (stageFilter === 'watch' && p.severity >= 3) continue;

    const color = p.severity >= 5 ? '#ef4444' : p.severity >= 3 ? '#f59e0b' : '#38bdf8';
    const radius = Math.max(5, Math.min(20, Math.sqrt((p.loan_balance || 2e6) / 1e6) * 1.15));

    const marker = L.circleMarker([p.lat, p.lon], {
      radius,
      fillColor: color,
      color: '#ffffff',
      weight: 1,
      opacity: 0.85,
      fillOpacity: 0.72,
    });

    marker.bindPopup(`
      <div class="popup-title">${escapeHtml(p.name)}</div>
      <div class="popup-meta">${escapeHtml(p.city)}, ${escapeHtml(p.state)} · ${escapeHtml(p.property_type)}</div>
      <div class="popup-stats">
        <strong>Stage:</strong> ${escapeHtml(p.distress_stage)}<br/>
        <strong>Loan Balance:</strong> ${fmtMoney(p.loan_balance)}<br/>
        <strong>Appraisal Haircut:</strong> ${fmtHaircut(p.haircut_pct)}<br/>
        <strong>DSCR / Occ:</strong> ${p.dscr ?? '—'}x / ${p.occupancy_pct != null ? p.occupancy_pct + '%' : '—'}
      </div>
      <button class="link-btn" onclick="openDrawer('${p.id}')">Open Full Details →</button>
    `);
    marker.addTo(state.markerLayer);
    count++;
  }

  if (showMaturity) {
    for (const m of state.latest.maturity_wall || []) {
      if (m.lat == null || m.lon == null) continue;
      if (typeFilter !== 'all' && m.property_type !== typeFilter) continue;
      if (!matchesLoanBand(m.loan_balance, loanBand)) continue;
      const radius = Math.max(5, Math.min(16, Math.sqrt((m.loan_balance || 5e6) / 1e6) * 1.0));
      const marker = L.circleMarker([m.lat, m.lon], {
        radius,
        fillColor: '#10b981',
        color: '#d1fae5',
        weight: 1,
        opacity: 0.9,
        fillOpacity: 0.68,
      });
      marker.bindPopup(`
        <div class="popup-title">${escapeHtml(m.name)}</div>
        <div class="popup-meta">Maturity Wall · ${escapeHtml(m.city)}, ${escapeHtml(m.state)} · ${escapeHtml(m.property_type)}</div>
        <div class="popup-stats">
          <strong>Loan Balance:</strong> ${fmtMoney(m.loan_balance)}<br/>
          <strong>Matures:</strong> ${escapeHtml(m.maturity_date)} (${m.months_to_maturity} mo)<br/>
          <strong>Coupon → 6.75% DSCR:</strong> ${m.coupon_pct ?? '—'}% → ${m.implied_refi_dscr ?? '—'}x<br/>
          <strong>Refi Stress Score:</strong> ${m.refi_stress_score}/100
        </div>
        <a class="link-btn" href="${escapeHtml(m.source_url)}" target="_blank" rel="noopener">SEC Filing ↗</a>
      `);
      marker.addTo(state.markerLayer);
      count++;
    }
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
  const loanBand = document.getElementById('propLoanBandFilter').value;
  const watchOnly = document.getElementById('propWatchlistOnly').checked;

  let rows = (state.latest.properties || []).filter((p) => {
    if (watchOnly && !state.watchlist.has(p.id)) return false;
    if (typeFilter !== 'all' && p.property_type !== typeFilter) return false;
    if (stageFilter !== 'all' && p.distress_stage !== stageFilter) return false;
    if (!matchesLoanBand(p.loan_balance, loanBand)) return false;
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
          ? `<span style="color:#6ee7b7">${fmtHaircut(p.haircut_pct)}</span>`
          : '—';
      const dscrTxt = p.dscr != null ? `${p.dscr}x` : '—';
      const occTxt = p.occupancy_pct != null ? `${p.occupancy_pct}%` : '—';
      const cliffBadge = p.tenant_cliff_flag ? ` <span class="badge badge-red">Tenant Cliff</span>` : '';

      return `
        <tr onclick="openDrawer('${p.id}')">
          <td>
            <button class="star-btn ${starred ? 'starred' : ''}" onclick="toggleWatch('${p.id}', event)" title="Toggle Watchlist">
              ${starred ? '★' : '☆'}
            </button>
          </td>
          <td>
            <div class="prop-name">${escapeHtml(p.name)}${cliffBadge}</div>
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

/* ---------- TAB 4: MATURITY WALL & TENANT CLIFFS ---------- */
function renderMaturityTab() {
  if (!state.latest) return;
  const q = (document.getElementById('maturitySearch').value || '').trim().toLowerCase();
  const isWall = state.maturitySub === 'wall';

  document.getElementById('maturityWallView').classList.toggle('hidden', !isWall);
  document.getElementById('tenantCliffsView').classList.toggle('hidden', isWall);

  if (isWall) {
    const rows = (state.latest.maturity_wall || []).filter((m) => {
      if (!q) return true;
      return `${m.name} ${m.city} ${m.state} ${m.property_type} ${m.trust_name} ${m.largest_tenant}`.toLowerCase().includes(q);
    });
    document.getElementById('maturityCountLabel').textContent = `${rows.length} maturing loans`;
    const tbody = document.getElementById('maturityTbody');
    if (!rows.length) {
      tbody.innerHTML = `<tr><td colspan="9" style="text-align:center;padding:36px;color:var(--text-muted)">No refi-stressed maturing loans match your filter.</td></tr>`;
      return;
    }
    tbody.innerHTML = rows
      .map((m) => {
        const s = m.refi_stress_score || 0;
        const barColor = s >= 70 ? '#ef4444' : s >= 50 ? '#f59e0b' : '#38bdf8';
        const dscrColor = m.implied_refi_dscr != null && m.implied_refi_dscr < 1.0 ? '#f87171' : '#fcd34d';
        return `
          <tr>
            <td>
              <div class="prop-name">${escapeHtml(m.name)}${m.tenant_cliff_flag ? ' <span class="badge badge-red">Cliff</span>' : ''}</div>
              <div class="prop-addr">${escapeHtml(m.trust_name || '')}</div>
            </td>
            <td><span class="badge badge-muted">${escapeHtml(m.property_type)}</span></td>
            <td>${escapeHtml(m.city)}, ${escapeHtml(m.state)}</td>
            <td class="num mono" style="font-weight:600">${fmtMoney(m.loan_balance)}</td>
            <td class="num mono">${escapeHtml(m.maturity_date)}<div class="prop-addr">${m.months_to_maturity} mo</div></td>
            <td class="num mono">
              ${m.coupon_pct != null ? m.coupon_pct + '%' : '—'} →
              <span style="color:${dscrColor};font-weight:600">${m.implied_refi_dscr != null ? m.implied_refi_dscr + 'x' : '—'}</span>
              <div class="prop-addr">Curr DSCR: ${m.dscr ?? '—'}x</div>
            </td>
            <td class="num mono">${m.occupancy_pct != null ? m.occupancy_pct + '%' : '—'}</td>
            <td>
              <div class="stress-wrap">
                <div class="stress-bar"><div class="stress-fill" style="width:${s}%;background:${barColor}"></div></div>
                <span class="mono" style="font-size:12px;font-weight:600">${s}</span>
              </div>
            </td>
            <td><a class="link-btn" href="${escapeHtml(m.source_url)}" target="_blank" rel="noopener">EDGAR ↗</a></td>
          </tr>
        `;
      })
      .join('');
  } else {
    const rows = (state.latest.tenant_cliffs || []).filter((c) => {
      if (!q) return true;
      return `${c.name} ${c.city} ${c.state} ${c.largest_tenant} ${c.property_type}`.toLowerCase().includes(q);
    });
    document.getElementById('maturityCountLabel').textContent = `${rows.length} anchor tenant cliffs`;
    const tbody = document.getElementById('cliffsTbody');
    if (!rows.length) {
      tbody.innerHTML = `<tr><td colspan="9" style="text-align:center;padding:36px;color:var(--text-muted)">No anchor tenant cliffs match your filter.</td></tr>`;
      return;
    }
    tbody.innerHTML = rows
      .map((c) => {
        const expColor = c.months_to_exp <= 6 ? '#f87171' : '#fcd34d';
        return `
          <tr>
            <td>
              <div class="prop-name">${escapeHtml(c.name)}</div>
              <div class="prop-addr">${escapeHtml(c.trust_name || '')}</div>
            </td>
            <td><span class="badge badge-muted">${escapeHtml(c.property_type)}</span></td>
            <td>${escapeHtml(c.city)}, ${escapeHtml(c.state)}</td>
            <td class="num mono" style="font-weight:600">${fmtMoney(c.loan_balance)}</td>
            <td style="font-weight:600">${escapeHtml(c.largest_tenant)}</td>
            <td class="num mono"><span class="badge badge-red">${c.tenant_pct}%</span></td>
            <td class="num mono" style="color:${expColor};font-weight:600">${escapeHtml(c.lease_exp_date)}<div class="prop-addr">${c.months_to_exp} mo</div></td>
            <td class="num mono">${c.dscr ?? '—'}x / ${c.occupancy_pct != null ? c.occupancy_pct + '%' : '—'}</td>
            <td><a class="link-btn" href="${escapeHtml(c.source_url)}" target="_blank" rel="noopener">EDGAR ↗</a></td>
          </tr>
        `;
      })
      .join('');
  }
}

/* ---------- TAB 5: REALIZED LOSSES & CLEARING PRICES ---------- */
function renderLossesTab() {
  if (!state.latest) return;
  const benches = state.latest.clearing_benchmarks || [];
  document.getElementById('benchmarksGrid').innerHTML = benches.length
    ? benches
        .map((b) => {
          const color = b.weighted_recovery_cents < 50 ? '#f87171' : b.weighted_recovery_cents < 75 ? '#fbbf24' : '#34d399';
          return `
            <div class="bench-card">
              <div class="bench-type">${escapeHtml(b.property_type)} · ${b.count} liquidations</div>
              <div class="bench-cents mono" style="color:${color}">${b.weighted_recovery_cents}¢ <small>/ $1</small></div>
              <div class="bench-meta">
                Weighted Loss Severity: <strong>${b.weighted_loss_severity_pct}%</strong><br/>
                Total Trust Loss: ${fmtMoney(b.total_loss)} on ${fmtMoney(b.orig_debt)}
              </div>
            </div>
          `;
        })
        .join('')
    : `<div class="empty-state">No realized CMBS losses extracted yet.</div>`;

  const q = (document.getElementById('lossSearch').value || '').trim().toLowerCase();
  const typeFilter = document.getElementById('lossTypeFilter').value;
  const rows = (state.latest.realized_losses || []).filter((l) => {
    if (typeFilter !== 'all' && l.property_type !== typeFilter) return false;
    if (q && !`${l.name} ${l.city} ${l.state} ${l.trust_name} ${l.liquidation_type}`.toLowerCase().includes(q)) return false;
    return true;
  });

  document.getElementById('lossCountLabel').textContent = `${rows.length} liquidations`;
  const tbody = document.getElementById('lossesTbody');
  if (!rows.length) {
    tbody.innerHTML = `<tr><td colspan="9" style="text-align:center;padding:36px;color:var(--text-muted)">No liquidated loans match your filter.</td></tr>`;
    return;
  }

  tbody.innerHTML = rows
    .map((l) => {
      const recColor = l.recovery_cents < 50 ? '#f87171' : l.recovery_cents < 75 ? '#fbbf24' : '#34d399';
      return `
        <tr>
          <td>
            <div class="prop-name">${escapeHtml(l.name)}</div>
            <div class="prop-addr">${escapeHtml(l.trust_name || '')} · <a class="link-btn" href="${escapeHtml(l.source_url)}" target="_blank" rel="noopener">EDGAR ↗</a></div>
          </td>
          <td><span class="badge badge-muted">${escapeHtml(l.property_type)}</span></td>
          <td>${escapeHtml(l.city)}, ${escapeHtml(l.state)}</td>
          <td><span class="badge badge-muted">${escapeHtml(l.liquidation_type)}</span></td>
          <td class="num mono">${fmtMoney(l.original_balance)}</td>
          <td class="num mono" style="color:#f87171;font-weight:600">-${fmtMoney(l.realized_loss)}</td>
          <td class="num mono">${l.loss_severity_pct}%</td>
          <td class="num mono" style="color:${recColor};font-weight:700">${l.recovery_cents}¢</td>
          <td class="mono" style="font-size:12px;color:var(--text-muted)">${escapeHtml(l.liquidation_date)}</td>
        </tr>
      `;
    })
    .join('');
}

/* ---------- TAB 6: PUBLIC CRE TICKERS ---------- */
function renderTickersTab() {
  if (!state.latest) return;
  const q = (document.getElementById('tickerSearch').value || '').trim().toLowerCase();
  const rows = (state.latest.public_tickers || []).filter((t) => {
    if (state.tickerSector !== 'all' && t.sector !== state.tickerSector) return false;
    if (q && !`${t.ticker} ${t.name} ${t.sector}`.toLowerCase().includes(q)) return false;
    return true;
  });

  const grid = document.getElementById('tickersGrid');
  if (!rows.length) {
    grid.innerHTML = `<div class="empty-state">No public CRE tickers match your filter.</div>`;
    return;
  }

  grid.innerHTML = rows
    .map((t) => {
      const filingsHtml = (t.recent_filings || [])
        .map(
          (f) => `
          <a class="filing-row ${f.is_alert ? 'alert-row' : ''}" href="${escapeHtml(f.url)}" target="_blank" rel="noopener">
            <span class="badge ${f.is_alert ? 'badge-red' : 'badge-muted'}">${escapeHtml(f.form)}</span>
            <span class="filing-items">${escapeHtml((f.items || []).join(', ') || 'Periodic / Event Filing')}</span>
            <span class="mono" style="font-size:11px;color:var(--text-dim)">${escapeHtml(f.date)}</span>
          </a>
        `
        )
        .join('');

      return `
        <article class="ticker-card ${t.has_distress_item ? 'alert-border' : ''}">
          <div class="ticker-head">
            <div>
              <div class="ticker-sym mono">${escapeHtml(t.ticker)} ${t.has_distress_item ? '<span class="badge badge-red">8-K Distress Item</span>' : ''}</div>
              <div class="ticker-name">${escapeHtml(t.name)}</div>
            </div>
            <span class="badge badge-muted">${escapeHtml(t.sector)}</span>
          </div>
          ${t.latest_snippet ? `<div class="ticker-snippet">"${escapeHtml(t.latest_snippet)}"</div>` : ''}
          <div class="filing-list">${filingsHtml || '<span class="meta-text">No 8-K/10-Q/10-K in last 90 days</span>'}</div>
          <div style="display:flex;justify-content:space-between;align-items:center;padding-top:4px">
            <span class="meta-text mono">CIK ${escapeHtml(t.cik)}</span>
            <a class="link-btn" href="${escapeHtml(t.edgar_page)}" target="_blank" rel="noopener">All SEC Filings ↗</a>
          </div>
        </article>
      `;
    })
    .join('');
}

/* ---------- TAB 7: FDIC BANKS & LIVE MACRO ---------- */
function renderBanksTab() {
  if (!state.latest) return;
  const macro = state.latest.macro || {};
  const t10 = macro.ten_year_treasury;
  const dff = macro.fed_funds;
  const hy = macro.hy_credit_spread;
  const refi = macro.implied_cre_refi_rate;

  document.getElementById('macroGrid').innerHTML = `
    <div class="macro-card">
      <div class="macro-label">10-Year US Treasury (FRED)</div>
      <div class="macro-val mono">${t10 ? t10.value + '%' : '—'}</div>
      <div class="macro-sub">${t10 ? `As of ${t10.date} (${t10.change >= 0 ? '+' : ''}${t10.change}%)` : 'Live rate'}</div>
    </div>
    <div class="macro-card" style="border-top:2px solid var(--amber)">
      <div class="macro-label">Implied CRE Refi Rate</div>
      <div class="macro-val mono" style="color:#fbbf24">${refi ? refi + '%' : '—'}</div>
      <div class="macro-sub">10Y Treasury + 225 bps (drives Maturity Wall)</div>
    </div>
    <div class="macro-card">
      <div class="macro-label">Fed Funds Effective Rate</div>
      <div class="macro-val mono">${dff ? dff.value + '%' : '—'}</div>
      <div class="macro-sub">${dff ? `As of ${dff.date}` : 'FRED DFF'}</div>
    </div>
    <div class="macro-card">
      <div class="macro-label">High-Yield Credit Spread (OAS)</div>
      <div class="macro-val mono">${hy ? hy.value + '%' : '—'}</div>
      <div class="macro-sub">${hy ? `As of ${hy.date}` : 'FRED BAMLH0A0HYM2'}</div>
    </div>
  `;

  const q = (document.getElementById('bankSearch').value || '').trim().toLowerCase();
  const over300 = document.getElementById('bankOver300Only').checked;
  const rows = (state.latest.fdic_banks || []).filter((b) => {
    if (over300 && (b.cre_to_equity_pct || 0) < 300) return false;
    if (q && !`${b.name} ${b.city} ${b.state}`.toLowerCase().includes(q)) return false;
    return true;
  });

  document.getElementById('bankCountLabel').textContent = `${rows.length} stressed US banks (FDIC Call Reports)`;
  const tbody = document.getElementById('banksTbody');
  if (!rows.length) {
    tbody.innerHTML = `<tr><td colspan="8" style="text-align:center;padding:36px;color:var(--text-muted)">No FDIC banks match your filter.</td></tr>`;
    return;
  }

  tbody.innerHTML = rows
    .map((b) => {
      const s = b.stress_score || 0;
      const barColor = s >= 70 ? '#ef4444' : s >= 45 ? '#f59e0b' : '#38bdf8';
      const creBadge =
        b.cre_to_equity_pct >= 300
          ? `<span class="badge badge-red mono">${b.cre_to_equity_pct}%</span>`
          : `<span class="mono">${b.cre_to_equity_pct}%</span>`;
      return `
        <tr>
          <td>
            <div class="prop-name">${escapeHtml(b.name)}</div>
            <div class="prop-addr">${escapeHtml(b.city)}, ${escapeHtml(b.state)} · Qtr: ${escapeHtml(b.report_date)}</div>
          </td>
          <td class="num mono">${fmtMoney(b.assets)}</td>
          <td class="num mono" style="font-weight:600">${fmtMoney(b.total_cre)}</td>
          <td class="num">${creBadge}</td>
          <td class="num mono" style="color:${b.ore_amount >= 25e6 ? '#f87171' : 'var(--text)'};font-weight:600">${fmtMoney(b.ore_amount)}</td>
          <td class="num mono">${b.noncurrent_ratio_pct}%</td>
          <td>
            <div class="stress-wrap">
              <div class="stress-bar"><div class="stress-fill" style="width:${s}%;background:${barColor}"></div></div>
              <span class="mono" style="font-size:12px;font-weight:600">${s}</span>
            </div>
          </td>
          <td><a class="link-btn" href="${escapeHtml(b.fdic_url)}" target="_blank" rel="noopener">FDIC ↗</a></td>
        </tr>
      `;
    })
    .join('');
}

/* ---------- TAB 8: DISTRESS WIRE & AUCTIONS ---------- */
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
    container.innerHTML = `<div class="empty-state">No distress wire or auction articles match your filter.</div>`;
    return;
  }

  container.innerHTML = filtered
    .map((n) => {
      const loc = [n.city, n.state].filter(Boolean).join(', ');
      const stageBadge = n.stage === 'Auction / Note Sale' ? 'badge-emerald' : 'badge-purple';
      return `
        <article class="news-card">
          <div class="news-top">
            <span class="badge ${stageBadge}">${escapeHtml(n.stage)}</span>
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
    ${prop.tenant_cliff_flag ? '<span class="badge badge-red">Anchor Tenant Cliff</span>' : ''}
  `;
  document.getElementById('drawerTitle').textContent = prop.name;
  document.getElementById('drawerAddress').textContent =
    [prop.address, prop.city, prop.state, prop.zip].filter(Boolean).join(', ');
  updateDrawerStarBtn(propId);

  document.getElementById('drawerBody').innerHTML = `
    <div class="detail-grid">
      <div class="detail-box">
        <label>Current Loan Balance</label>
        <span class="mono">${fmtMoney(prop.loan_balance)}</span>
      </div>
      <div class="detail-box">
        <label>Coupon / Orig Balance</label>
        <span class="mono">${prop.coupon_pct != null ? prop.coupon_pct + '%' : '—'} · ${fmtMoney(prop.original_balance)}</span>
      </div>
      <div class="detail-box">
        <label>Latest Valuation</label>
        <span class="mono">${fmtMoney(prop.valuation_recent)} (${fmtHaircut(prop.haircut_pct)})</span>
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
      <h3>Asset &amp; Tenant Profile</h3>
      <div class="kv-row"><span class="k">Net Rentable Sq Ft</span><span class="v mono">${fmtInt(prop.sqft)}</span></div>
      <div class="kv-row"><span class="k">Year Built</span><span class="v mono">${escapeHtml(prop.year_built || '—')}</span></div>
      <div class="kv-row"><span class="k">Largest Tenant</span><span class="v">${escapeHtml(prop.largest_tenant || '—')}${prop.largest_tenant_pct ? ` (${prop.largest_tenant_pct}%)` : ''}</span></div>
      <div class="kv-row"><span class="k">Anchor Lease Expiration</span><span class="v mono">${escapeHtml(prop.largest_tenant_exp || '—')}</span></div>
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
  document.getElementById('kpiRecoveryCard').addEventListener('click', () => switchTab('losses'));
  document.getElementById('kpiMaturityCard').addEventListener('click', () => switchTab('maturity'));
  document.getElementById('kpiDirectCard').addEventListener('click', () => {
    switchTab('properties');
    document.getElementById('propLoanBandFilter').value = 'direct';
    renderPropertiesTable();
  });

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
  ['mapTypeFilter', 'mapStageFilter', 'mapLoanBandFilter', 'mapShowMaturity', 'mapShowNews'].forEach((id) => {
    document.getElementById(id).addEventListener('change', renderMapMarkers);
  });

  // Properties filters & sorting
  ['propSearch', 'propTypeFilter', 'propStageFilter', 'propLoanBandFilter', 'propWatchlistOnly'].forEach((id) => {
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
        state.sortDir = ['name', 'property_type', 'state'].includes(f) ? 'asc' : 'desc';
      }
      renderPropertiesTable();
    });
  });

  // Maturity Wall / Tenant Cliffs
  document.querySelectorAll('#maturitySubPills .pill').forEach((p) => {
    p.addEventListener('click', () => {
      document.querySelectorAll('#maturitySubPills .pill').forEach((x) => x.classList.remove('active'));
      p.classList.add('active');
      state.maturitySub = p.dataset.sub;
      renderMaturityTab();
    });
  });
  document.getElementById('maturitySearch').addEventListener('input', renderMaturityTab);

  // Realized Losses
  document.getElementById('lossSearch').addEventListener('input', renderLossesTab);
  document.getElementById('lossTypeFilter').addEventListener('change', renderLossesTab);

  // Public Tickers
  document.querySelectorAll('#tickerSectorPills .pill').forEach((p) => {
    p.addEventListener('click', () => {
      document.querySelectorAll('#tickerSectorPills .pill').forEach((x) => x.classList.remove('active'));
      p.classList.add('active');
      state.tickerSector = p.dataset.sector;
      renderTickersTab();
    });
  });
  document.getElementById('tickerSearch').addEventListener('input', renderTickersTab);

  // Digest toggle
  document.getElementById('digestToggleBtn').addEventListener('click', () => {
    const body = document.getElementById('digestBody');
    const btn = document.getElementById('digestToggleBtn');
    const hidden = body.classList.toggle('hidden');
    btn.textContent = hidden ? 'Show' : 'Hide';
  });

  // FDIC Banks filters
  document.getElementById('bankSearch').addEventListener('input', renderBanksTab);
  document.getElementById('bankOver300Only').addEventListener('change', renderBanksTab);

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
