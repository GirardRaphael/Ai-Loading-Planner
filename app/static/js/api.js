/* ============================================================
   LOADPLANNER PRO — API Client & Shared Utilities
   ============================================================ */

// ── Auth helpers ──────────────────────────────────────────────
const Auth = {
  getToken: () => localStorage.getItem('lp_token'),
  getUser:  () => { try { return JSON.parse(localStorage.getItem('lp_user') || 'null'); } catch { return null; } },
  setSession(token, user) {
    localStorage.setItem('lp_token', token);
    localStorage.setItem('lp_user', JSON.stringify(user));
  },
  clearSession() {
    localStorage.removeItem('lp_token');
    localStorage.removeItem('lp_user');
  },
  isLoggedIn: () => !!localStorage.getItem('lp_token'),
  requireAuth(redirectTo = '/login') {
    if (!this.isLoggedIn()) { window.location.href = redirectTo; return false; }
    return true;
  },
  isRole(...roles) {
    const u = this.getUser();
    return u && roles.includes(u.role);
  },
};

// ── HTTP client ───────────────────────────────────────────────
const API = {
  async request(method, path, body, isForm = false) {
    const headers = { 'X-Auth-Token': Auth.getToken() || '' };
    if (!isForm && body) headers['Content-Type'] = 'application/json';

    const opts = { method, headers };
    if (body) opts.body = isForm ? body : JSON.stringify(body);

    const resp = await fetch(path, opts);

    if (resp.status === 401) {
      Auth.clearSession();
      window.location.href = '/login';
      return;
    }

    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) throw new Error(data.detail || `HTTP ${resp.status}`);
    return data;
  },

  get:    (path)         => API.request('GET',    path),
  post:   (path, body)   => API.request('POST',   path, body),
  put:    (path, body)   => API.request('PUT',    path, body),
  delete: (path)         => API.request('DELETE', path),
  form:   (path, formData) => API.request('POST', path, formData, true),
};

// ── Toast system ──────────────────────────────────────────────
const Toast = {
  _root: null,
  _get() {
    if (!this._root) {
      this._root = document.createElement('div');
      this._root.id = 'toast-root';
      document.body.appendChild(this._root);
    }
    return this._root;
  },
  show(message, type = '', duration = 3500) {
    const el = document.createElement('div');
    el.className = `toast ${type}`;
    el.innerHTML = `
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" width="16" height="16">
        ${type === 'success' ? '<path d="M20 6L9 17l-5-5"/>' : type === 'error' ? '<path d="M18 6L6 18M6 6l12 12"/>' : '<circle cx="12" cy="12" r="10"/><path d="M12 8v4m0 4h.01"/>'}
      </svg>
      <span>${message}</span>
    `;
    this._get().appendChild(el);
    setTimeout(() => { el.style.opacity = '0'; el.style.transition = 'opacity 200ms'; setTimeout(() => el.remove(), 200); }, duration);
  },
  success: (msg) => Toast.show(msg, 'success'),
  error:   (msg) => Toast.show(msg, 'error'),
  warning: (msg) => Toast.show(msg, 'warning'),
  info:    (msg) => Toast.show(msg),
};

// ── Modal helpers ─────────────────────────────────────────────
const Modal = {
  open(id) { document.getElementById(id)?.classList.remove('hidden'); },
  close(id) { document.getElementById(id)?.classList.add('hidden'); },
  create({ title, body, footer = '', onClose }) {
    const id = 'modal-' + Math.random().toString(36).slice(2);
    const el = document.createElement('div');
    el.className = 'modal-backdrop';
    el.id = id;
    el.innerHTML = `
      <div class="modal">
        <div class="modal-header">
          <span class="modal-title">${title}</span>
          <button class="modal-close" onclick="document.getElementById('${id}').remove()">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M18 6L6 18M6 6l12 12"/></svg>
          </button>
        </div>
        <div class="modal-body">${body}</div>
        ${footer ? `<div class="modal-footer">${footer}</div>` : ''}
      </div>`;
    document.body.appendChild(el);
    if (onClose) el.addEventListener('click', (e) => { if (e.target === el) { el.remove(); onClose(); } });
    else el.addEventListener('click', (e) => { if (e.target === el) el.remove(); });
    return id;
  },
};

// ── Sidebar builder ───────────────────────────────────────────
function buildSidebar(activePage) {
  const user = Auth.getUser() || {};
  const nav = [
    { page: 'dashboard',  href: '/dashboard',      icon: 'grid',    label: 'Dashboard' },
    { page: 'inventory',  href: '/inventory-page',  icon: 'layers',  label: 'Inventory' },
    { page: 'plan',       href: '/plan-page',       icon: 'box',     label: 'Generate Plans' },
    { page: 'history',    href: '/history',         icon: 'clock',   label: 'History' },
    { page: 'reports',    href: '/reports',         icon: 'chart',   label: 'Reports' },
    { page: 'operator',   href: '/operator',        icon: 'user',    label: 'Operator Station' },
    { page: 'qr',         href: '/qr-labels',       icon: 'qr',      label: 'QR Labels' },
  ];

  const icons = {
    grid:     '<rect x="3" y="3" width="7" height="7"/><rect x="14" y="3" width="7" height="7"/><rect x="3" y="14" width="7" height="7"/><rect x="14" y="14" width="7" height="7"/>',
    layers:   '<polygon points="12 2 2 7 12 12 22 7 12 2"/><polyline points="2 17 12 22 22 17"/><polyline points="2 12 12 17 22 12"/>',
    box:      '<path d="M21 16V8a2 2 0 0 0-1-1.73l-7-4a2 2 0 0 0-2 0l-7 4A2 2 0 0 0 3 8v8a2 2 0 0 0 1 1.73l7 4a2 2 0 0 0 2 0l7-4A2 2 0 0 0 21 16z"/>',
    clock:    '<circle cx="12" cy="12" r="10"/><polyline points="12 6 12 12 16 14"/>',
    chart:    '<line x1="18" y1="20" x2="18" y2="10"/><line x1="12" y1="20" x2="12" y2="4"/><line x1="6" y1="20" x2="6" y2="14"/>',
    settings: '<circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 0 1 0 2.83 2 2 0 0 1-2.83 0l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 0 1-4 0v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 0 1-2.83-2.83l.06-.06A1.65 1.65 0 0 0 4.68 15a1.65 1.65 0 0 0-1.51-1H3a2 2 0 0 1 0-4h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 0 1 2.83-2.83l.06.06A1.65 1.65 0 0 0 9 4.68a1.65 1.65 0 0 0 1-1.51V3a2 2 0 0 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 0 1 2.83 2.83l-.06.06A1.65 1.65 0 0 0 19.4 9a1.65 1.65 0 0 0 1.51 1H21a2 2 0 0 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z"/>',
    user:     '<path d="M20 21v-2a4 4 0 0 0-4-4H8a4 4 0 0 0-4 4v2"/><circle cx="12" cy="7" r="4"/>',
    qr:       '<rect x="3" y="3" width="7" height="7" rx="1"/><rect x="14" y="3" width="7" height="7" rx="1"/><rect x="3" y="14" width="7" height="7" rx="1"/><path d="M14 14h3v3h-3zM18 18h3v3h-3z"/>',
  };

  const navItems = nav.map(({ page, href, icon, label }) => `
    <a href="${href}" class="nav-item${activePage === page ? ' active' : ''}">
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75">${icons[icon]}</svg>
      ${label}
    </a>`).join('');

  const initials = (user.full_name || user.username || 'U').charAt(0).toUpperCase();

  return `
    <aside class="sidebar">
      <div class="sidebar-logo">
        <div class="sidebar-logo-mark">
          <div class="sidebar-logo-icon">
            <svg viewBox="0 0 24 24"><path d="M21 16V8a2 2 0 0 0-1-1.73l-7-4a2 2 0 0 0-2 0l-7 4A2 2 0 0 0 3 8v8a2 2 0 0 0 1 1.73l7 4a2 2 0 0 0 2 0l7-4A2 2 0 0 0 21 16z"/></svg>
          </div>
          <div class="sidebar-logo-text">
            <div class="sidebar-logo-name">LoadPlanner Pro</div>
            <div class="sidebar-logo-sub">Loading Intelligence</div>
          </div>
        </div>
      </div>
      <nav class="sidebar-nav">
        <div class="nav-section-label">Operations</div>
        ${navItems}
      </nav>
      <div class="sidebar-footer">
        <div class="user-card" onclick="handleLogout()">
          <div class="user-avatar">${initials}</div>
          <div class="user-info">
            <div class="user-name">${user.full_name || user.username || 'User'}</div>
            <div class="user-role">${user.role || ''} · Sign out</div>
          </div>
        </div>
      </div>
    </aside>`;
}

async function handleLogout() {
  try { await API.post('/auth/logout', {}); } catch {}
  Auth.clearSession();
  window.location.href = '/login';
}

// ── Formatting helpers ────────────────────────────────────────
const Fmt = {
  number: (n, decimals = 0) => (n ?? 0).toFixed(decimals).replace(/\B(?=(\d{3})+(?!\d))/g, ','),
  pct:  (n) => `${(n ?? 0).toFixed(1)}%`,
  kg:   (n) => `${Fmt.number(n)} kg`,
  date: (s) => s ? new Date(s).toLocaleDateString('en-CA') : '—',
  datetime: (s) => s ? new Date(s).toLocaleString('en-CA', { dateStyle: 'medium', timeStyle: 'short' }) : '—',
  age:  (days) => days === null || days === undefined ? '—' : days === 0 ? 'Today' : `${days}d ago`,
};

// ── Confirm dialog ────────────────────────────────────────────
function confirmDialog(message, onConfirm) {
  Modal.create({
    title: 'Confirm Action',
    body: `<p style="color:var(--text-secondary);font-size:.9rem;">${message}</p>`,
    footer: `
      <button class="btn btn-secondary btn-sm" onclick="document.querySelector('.modal-backdrop').remove()">Cancel</button>
      <button class="btn btn-danger btn-sm" id="confirm-ok-btn">Confirm</button>`,
  });
  setTimeout(() => {
    document.getElementById('confirm-ok-btn')?.addEventListener('click', () => {
      document.querySelector('.modal-backdrop')?.remove();
      onConfirm();
    });
  }, 0);
}

// ── DOM helpers ───────────────────────────────────────────────
const $ = (sel, ctx = document) => ctx.querySelector(sel);
const $$ = (sel, ctx = document) => [...ctx.querySelectorAll(sel)];

function setLoading(btn, loading, label = '') {
  if (!btn) return;
  if (loading) {
    btn._origHTML = btn.innerHTML;
    btn.disabled = true;
    btn.innerHTML = `<div class="spinner"></div> ${label || 'Loading...'}`;
  } else {
    btn.disabled = false;
    btn.innerHTML = btn._origHTML || label;
  }
}

// ── Loading diagram renderer ──────────────────────────────────
const Diagram = {
  PALETTE: ['#14b8a6','#f59e0b','#6366f1','#ec4899','#22c55e','#f97316','#0ea5e9','#a855f7','#84cc16','#f43f5e','#06b6d4','#d946ef'],
  _colorMap: new Map(),
  _colorIdx: 0,

  getColor(baseId) {
    if (!this._colorMap.has(baseId)) {
      this._colorMap.set(baseId, this.PALETTE[this._colorIdx % this.PALETTE.length]);
      this._colorIdx++;
    }
    return this._colorMap.get(baseId);
  },

  reset() { this._colorMap.clear(); this._colorIdx = 0; },

  baseId: (rollId) => String(rollId).replace(/#\d+$/, ''),

  renderTopDown(placedRolls, dims, svgEl) {
    if (!placedRolls?.length || !dims) {
      svgEl.innerHTML = '<text x="50%" y="50%" text-anchor="middle" fill="#94a3b8" font-size="14">No rolls placed</text>';
      return;
    }

    const W = 900, H = 200, PAD = 28;
    const drawW = W - 2 * PAD, drawH = H - 2 * PAD;
    const scaleX = drawW / dims.internal_length_m;
    const scaleY = drawH / dims.internal_width_m;

    let svg = `<svg viewBox="0 0 ${W} ${H}" xmlns="http://www.w3.org/2000/svg" font-family="Inter,sans-serif">`;

    // Container body
    svg += `<rect x="${PAD}" y="${PAD}" width="${drawW}" height="${drawH}" fill="#f0fdfa" stroke="#0f766e" stroke-width="2" rx="3"/>`;

    // Nose label (left)
    svg += `<text x="${PAD - 6}" y="${H/2+4}" font-size="9" fill="#0f766e" text-anchor="end" font-weight="600">NOSE</text>`;
    // Door label (right)
    svg += `<text x="${W - PAD + 6}" y="${H/2+4}" font-size="9" fill="#0f766e" text-anchor="start" font-weight="600">DOOR</text>`;

    // Draw rolls (level 1 first, then stacked)
    const sorted = [...placedRolls].sort((a, b) => a.level - b.level);
    const tooltip_data = [];

    sorted.forEach((roll, idx) => {
      const base = this.baseId(roll.roll_id);
      const color = this.getColor(base);
      const cx = PAD + (roll.x_m + roll.footprint_length_m / 2) * scaleX;
      const cy = PAD + (roll.y_m + roll.footprint_width_m / 2) * scaleY;
      const r  = Math.max(4, (roll.footprint_length_m / 2) * Math.min(scaleX, scaleY));

      const isStacked = roll.level > 1;
      const opacity = isStacked ? 0.65 : 1;
      const strokeW = isStacked ? 1.5 : 1;
      const strokeColor = isStacked ? 'white' : 'rgba(0,0,0,0.2)';

      const tid = `r${idx}`;
      tooltip_data.push({ id: tid, roll });

      svg += `<circle id="${tid}" cx="${cx.toFixed(1)}" cy="${cy.toFixed(1)}" r="${r.toFixed(1)}" fill="${color}" fill-opacity="${opacity}" stroke="${strokeColor}" stroke-width="${strokeW}" style="cursor:pointer" data-tip="${tid}"/>`;

      if (isStacked) {
        svg += `<circle cx="${cx.toFixed(1)}" cy="${cy.toFixed(1)}" r="4" fill="white" opacity="0.8" pointer-events="none"/>`;
        svg += `<text x="${cx.toFixed(1)}" y="${(cy + 3.5).toFixed(1)}" font-size="5" text-anchor="middle" fill="#475569" pointer-events="none">${roll.level}</text>`;
      }

      if (r > 14) {
        const label = base.slice(-6);
        svg += `<text x="${cx.toFixed(1)}" y="${(cy + 3).toFixed(1)}" font-size="7" text-anchor="middle" fill="white" font-weight="600" pointer-events="none">${label}</text>`;
      }
    });

    svg += '</svg>';
    svgEl.innerHTML = svg;

    // Tooltips
    const tip = document.getElementById('diagram-tooltip');
    if (tip) {
      svgEl.querySelectorAll('[data-tip]').forEach(el => {
        const id = el.dataset.tip;
        const info = tooltip_data.find(d => d.id === id);
        if (!info) return;
        const r = info.roll;
        el.addEventListener('mouseenter', (e) => {
          tip.innerHTML = `<strong>${this.baseId(r.roll_id)}</strong><br>Ø ${r.diameter_cm} cm &nbsp;|&nbsp; W ${r.width_cm} cm<br>${r.weight_kg} kg &nbsp;·&nbsp; Row ${r.row} ${r.lane} L${r.level}`;
          tip.style.display = 'block';
          tip.style.left = (e.clientX + 12) + 'px';
          tip.style.top  = (e.clientY - 12) + 'px';
        });
        el.addEventListener('mousemove', (e) => {
          tip.style.left = (e.clientX + 12) + 'px';
          tip.style.top  = (e.clientY - 12) + 'px';
        });
        el.addEventListener('mouseleave', () => { tip.style.display = 'none'; });
      });
    }
  },

  renderSideElevation(placedRolls, dims, svgEl) {
    if (!placedRolls?.length || !dims) {
      svgEl.innerHTML = '<text x="50%" y="50%" text-anchor="middle" fill="#94a3b8" font-size="14">No rolls placed</text>';
      return;
    }

    const W = 900, H = 180, PAD = 28;
    const drawW = W - 2 * PAD, drawH = H - 2 * PAD;
    const scaleX = drawW / dims.internal_length_m;
    const scaleY = drawH / dims.internal_height_m;

    let svg = `<svg viewBox="0 0 ${W} ${H}" xmlns="http://www.w3.org/2000/svg" font-family="Inter,sans-serif">`;

    // Container side outline
    svg += `<rect x="${PAD}" y="${PAD}" width="${drawW}" height="${drawH}" fill="#f0fdfa" stroke="#0f766e" stroke-width="2" rx="3"/>`;
    svg += `<text x="${PAD - 6}" y="${H/2+4}" font-size="9" fill="#0f766e" text-anchor="end" font-weight="600">NOSE</text>`;
    svg += `<text x="${W - PAD + 6}" y="${H/2+4}" font-size="9" fill="#0f766e" text-anchor="start" font-weight="600">DOOR</text>`;

    // Draw rolls — side view shows the circle cross-section at the right height
    [...placedRolls].forEach(roll => {
      const base = this.baseId(roll.roll_id);
      const color = this.getColor(base);
      const diam_m = roll.diameter_cm / 100;
      const cx = PAD + (roll.x_m + roll.footprint_length_m / 2) * scaleX;
      // Level 1: center at diam/2 from floor. Level 2: diam + diam/2, etc.
      const heightFromFloor = (roll.level - 1) * diam_m + diam_m / 2;
      const cy = PAD + drawH - heightFromFloor * scaleY;
      const r  = Math.max(4, (diam_m / 2) * scaleY);
      const opacity = roll.level > 1 ? 0.7 : 1;

      svg += `<circle cx="${cx.toFixed(1)}" cy="${cy.toFixed(1)}" r="${r.toFixed(1)}" fill="${color}" fill-opacity="${opacity}" stroke="rgba(0,0,0,0.15)" stroke-width="1"/>`;
    });

    // Floor line
    svg += `<line x1="${PAD}" y1="${PAD + drawH}" x2="${PAD + drawW}" y2="${PAD + drawH}" stroke="#0f766e" stroke-width="1" stroke-dasharray="4,3"/>`;

    svg += '</svg>';
    svgEl.innerHTML = svg;
  },

  buildLegend(placedRolls, containerEl) {
    const seen = new Set();
    const items = [];
    placedRolls.forEach(r => {
      const base = this.baseId(r.roll_id);
      if (!seen.has(base)) {
        seen.add(base);
        items.push({ base, color: this._colorMap.get(base) || '#94a3b8' });
      }
    });
    containerEl.innerHTML = items.map(({ base, color }) =>
      `<div class="legend-item"><div class="legend-dot" style="background:${color}"></div><span>${base}</span></div>`
    ).join('');
  },
};

// ── Init page auth guard ──────────────────────────────────────
function initPage(activePage, requireAdmin = false) {
  if (!Auth.requireAuth()) return;
  if (requireAdmin && !Auth.isRole('admin', 'dispatcher')) {
    window.location.href = '/dashboard';
    return;
  }

  // Inject sidebar
  const shell = document.getElementById('app-shell');
  if (shell) {
    const sidebar = document.createElement('div');
    sidebar.innerHTML = buildSidebar(activePage);
    shell.prepend(sidebar.firstElementChild);
  }

  // Set user info in topbar
  const user = Auth.getUser();
  const userEl = document.getElementById('topbar-user');
  if (userEl && user) userEl.textContent = user.full_name || user.username;
}

// ── Ensure tooltip div exists ─────────────────────────────────
document.addEventListener('DOMContentLoaded', () => {
  if (!document.getElementById('diagram-tooltip')) {
    const tip = document.createElement('div');
    tip.id = 'diagram-tooltip';
    tip.className = 'diagram-tooltip';
    document.body.appendChild(tip);
  }
});
