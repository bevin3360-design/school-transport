function esc(value) {
  return String(value ?? '').replace(/[&<>"']/g, c => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
  }[c]));
}

let schoolsCache = [];

document.addEventListener('click', (e) => {
  const btn = e.target.closest('.js-action');
  if (!btn) return;
  const { action, id, name } = btn.dataset;
  if (action === 'edit-school') { const s = schoolsCache.find(x => x.id == id); if (s) openEditSchool(s); }
  if (action === 'activate-school') openActivate(Number(id), name || '');
  if (action === 'reset-school-pw') openResetPw(Number(id), name || '');
  if (action === 'delete-school') deleteSchool(Number(id), name || '');
});

async function init() {
  const r = await fetch('/api/session');
  const d = await r.json();
  if (d.type !== 'super') { window.location.href = '/'; return; }
  document.getElementById('nav-user').textContent = d.name;
  loadAll();
  populateDrillSchools();
  // Set drill date to today
  document.getElementById('drill-date').value = new Date().toISOString().split('T')[0];
  // Service worker update
  if ('serviceWorker' in navigator) {
    navigator.serviceWorker.register('/static/sw.js').then(reg => {
      window._swReg = reg;
      reg.addEventListener('updatefound', () => {
        const nw = reg.installing;
        nw.addEventListener('statechange', () => {
          if (nw.state === 'installed' && navigator.serviceWorker.controller) {
            document.getElementById('update-banner').style.display = 'block';
          }
        });
      });
    });
    navigator.serviceWorker.addEventListener('controllerchange', () => location.reload());
  }
}

function applyUpdate() {
  if (window._swReg && window._swReg.waiting) {
    window._swReg.waiting.postMessage({ type: 'SKIP_WAITING' });
  }
}

function showSection(name, el) {
  document.querySelectorAll('.section').forEach(s => s.classList.remove('active'));
  document.querySelectorAll('.nav-item').forEach(i => i.classList.remove('active'));
  document.getElementById('section-' + name).classList.add('active');
  if (el) el.classList.add('active');
  if (name === 'schools')   loadSchools();
  if (name === 'payments')  loadPayments();
  if (name === 'logs')      loadLogs();
  if (name === 'dashboard') loadAll();
  if (name === 'settings')  { loadSettings(); loadTwoFactorStatus(); }
  if (name === 'drill')     populateDrillSchools();
  if (name === 'tracking')  initSuperTracking();
}

function openModal(id)  { document.getElementById(id).classList.remove('hidden'); }
function closeModal(id) { document.getElementById(id).classList.add('hidden'); }

// ── DASHBOARD ─────────────────────────
async function loadAll() {
  const r = await fetch('/api/super/stats');
  const d = await r.json();
  document.getElementById('stats-grid').innerHTML = `
    <div class="stat-card"><div class="stat-value" style="color:var(--sky)">${d.total_schools}</div><div class="stat-label">Total Schools</div></div>
    <div class="stat-card"><div class="stat-value" style="color:var(--success)">${d.active}</div><div class="stat-label">Active</div></div>
    <div class="stat-card"><div class="stat-value" style="color:var(--warn)">${d.trial}</div><div class="stat-label">On Trial</div></div>
    <div class="stat-card"><div class="stat-value" style="color:var(--red)">${d.expired}</div><div class="stat-label">Expired</div></div>
    <div class="stat-card"><div class="stat-value" style="color:var(--success)">KES ${d.total_revenue.toLocaleString()}</div><div class="stat-label">Total Revenue</div></div>
    <div class="stat-card"><div class="stat-value" style="color:var(--warn)">${d.pending_payments}</div><div class="stat-label">Pending Payments</div></div>
    <div class="stat-card"><div class="stat-value" style="color:var(--sky)">${d.total_teachers}</div><div class="stat-label">Total Teachers</div></div>
  `;
  const pending = document.getElementById('pending-alert');
  if (d.pending_payments > 0) {
    pending.style.display = 'block';
    document.getElementById('pending-count').textContent = d.pending_payments;
  } else {
    pending.style.display = 'none';
  }
}

// ── SCHOOLS ───────────────────────────
async function loadSchools() {
  const r = await fetch('/api/super/schools');
  const data = await r.json();
  schoolsCache = data;
  const statusBadge = s => ({
    active:    '<span class="badge-green">Active</span>',
    trial:     '<span class="badge-warn">Trial</span>',
    expired:   '<span class="badge-grey">Expired</span>',
    suspended: '<span class="badge-grey">Suspended</span>'
  }[s] || `<span class="badge-grey">${esc(s)}</span>`);

  document.getElementById('schools-body').innerHTML = data.length ? data.map(s => `
    <tr>
      <td><strong>${esc(s.name)}</strong><br/><small style="color:var(--muted)">${esc(s.county) || '—'}</small></td>
      <td><code>${esc(s.code)}</code></td>
      <td><span class="badge-sky">${esc(s.plan)}</span></td>
      <td>${statusBadge(s.status)}</td>
      <td>${Number(s.days_remaining)||0} days</td>
      <td>${Number(s.teachers)||0}</td>
      <td>${Number(s.routes)||0}</td>
      <td>
        <div style="display:flex;gap:.3rem;flex-wrap:wrap">
          <button class="btn-sm btn-edit js-action" data-action="edit-school" data-id="${Number(s.id)}">✏️ Edit</button>
          <button class="btn-sm btn-success js-action" data-action="activate-school" data-id="${Number(s.id)}" data-name="${esc(s.name)}">✅ Activate</button>
          <button class="btn-sm btn-warn js-action" data-action="reset-school-pw" data-id="${Number(s.id)}" data-name="${esc(s.name)}">🔑 Reset PW</button>
          <button class="btn-sm btn-del js-action" data-action="delete-school" data-id="${Number(s.id)}" data-name="${esc(s.name)}">🗄️ Archive</button>
        </div>
      </td>
    </tr>`).join('')
  : '<tr><td colspan="8" style="text-align:center;color:var(--muted);padding:2rem">No schools yet. Create one above.</td></tr>';
}

// ── CREATE SCHOOL ─────────────────────
function openCreateSchool() {
  ['cs-name','cs-code','cs-county','cs-phone','cs-email','cs-admin','cs-pw'].forEach(id => {
    document.getElementById(id).value = '';
  });
  document.getElementById('cs-plan').value = 'basic';
  document.getElementById('cs-days').value = '30';
  document.getElementById('cs-err').classList.add('hidden');
  openModal('create-school-modal');
}

async function createSchool() {
  const name           = document.getElementById('cs-name').value.trim();
  const code           = document.getElementById('cs-code').value.trim().toUpperCase();
  const county         = document.getElementById('cs-county').value.trim();
  const phone          = document.getElementById('cs-phone').value.trim();
  const email          = document.getElementById('cs-email').value.trim();
  const plan           = document.getElementById('cs-plan').value;
  const days           = document.getElementById('cs-days').value;
  const admin_username = document.getElementById('cs-admin').value.trim();
  const admin_password = document.getElementById('cs-pw').value;
  const err            = document.getElementById('cs-err');
  err.classList.add('hidden');

  if (!name || !code || !admin_username || !admin_password) {
    err.textContent = 'School name, code, admin username and password are required.';
    err.classList.remove('hidden'); return;
  }
  if (admin_password.length < 8) {
    err.textContent = 'Password must be at least 8 characters with letters and numbers.';
    err.classList.remove('hidden'); return;
  }

  const r = await fetch('/api/super/school/create', {
    method: 'POST', headers: {'Content-Type':'application/json'},
    body: JSON.stringify({name, code, county, phone, email, plan, days: parseInt(days), admin_username, admin_password})
  });
  const d = await r.json();
  if (d.success) {
    closeModal('create-school-modal');
    loadSchools(); loadAll();
    alert('✅ ' + d.message);
  } else {
    err.textContent = d.error || 'Failed to create school.';
    err.classList.remove('hidden');
  }
}

// ── EDIT SCHOOL ───────────────────────
function openEditSchool(s) {
  document.getElementById('es-id').value        = s.id;
  document.getElementById('es-name').value      = s.name;
  document.getElementById('es-county').value    = s.county || '';
  document.getElementById('es-phone').value     = s.phone  || '';
  document.getElementById('es-email').value     = s.email  || '';
  document.getElementById('es-plan').value      = s.plan;
  document.getElementById('es-status').value    = s.status;
  document.getElementById('es-subend').value    = s.subscription_end || '';
  document.getElementById('es-err').classList.add('hidden');
  openModal('edit-school-modal');
}

async function saveEditSchool() {
  const id     = document.getElementById('es-id').value;
  const err    = document.getElementById('es-err');
  err.classList.add('hidden');
  const body = {
    name:             document.getElementById('es-name').value.trim(),
    county:           document.getElementById('es-county').value.trim(),
    phone:            document.getElementById('es-phone').value.trim(),
    email:            document.getElementById('es-email').value.trim(),
    plan:             document.getElementById('es-plan').value,
    status:           document.getElementById('es-status').value,
    subscription_end: document.getElementById('es-subend').value,
  };
  if (!body.name) { err.textContent='School name is required.'; err.classList.remove('hidden'); return; }

  const r = await fetch(`/api/super/school/${id}/edit`, {
    method: 'PUT', headers: {'Content-Type':'application/json'},
    body: JSON.stringify(body)
  });
  const d = await r.json();
  if (d.success) { closeModal('edit-school-modal'); loadSchools(); loadAll(); }
  else { err.textContent = d.error || 'Failed to save.'; err.classList.remove('hidden'); }
}

// ── ACTIVATE SCHOOL ───────────────────
function openActivate(id, name) {
  document.getElementById('activate-school-id').value   = id;
  document.getElementById('activate-school-name').value = name;
  openModal('activate-modal');
}

async function activateSchool() {
  const id   = document.getElementById('activate-school-id').value;
  const days = document.getElementById('activate-days').value;
  const r = await fetch(`/api/super/school/${id}/activate`, {
    method: 'POST', headers: {'Content-Type':'application/json'},
    body: JSON.stringify({days: parseInt(days)})
  });
  const d = await r.json();
  if (d.success) { closeModal('activate-modal'); loadSchools(); loadAll(); alert('✅ School activated!'); }
}

// ── SUSPEND ───────────────────────────
async function suspendSchool(id, name) {
  if (!confirm(`Suspend ${name}? They will lose access immediately.`)) return;
  await fetch(`/api/super/school/${id}/suspend`, {method:'POST'});
  loadSchools(); loadAll();
}

// ── RESET ADMIN PASSWORD ──────────────
function openResetPw(id, name) {
  document.getElementById('rp-id').value          = id;
  document.getElementById('rp-school-name').value = name;
  document.getElementById('rp-pw').value          = '';
  document.getElementById('rp-pw2').value         = '';
  document.getElementById('rp-err').classList.add('hidden');
  openModal('reset-pw-modal');
}

async function resetPassword() {
  const id  = document.getElementById('rp-id').value;
  const pw  = document.getElementById('rp-pw').value;
  const pw2 = document.getElementById('rp-pw2').value;
  const err = document.getElementById('rp-err');
  err.classList.add('hidden');

  if (pw.length < 8) { err.textContent='Password must be at least 8 characters with letters and numbers.'; err.classList.remove('hidden'); return; }
  if (pw !== pw2)    { err.textContent='Passwords do not match.'; err.classList.remove('hidden'); return; }

  const r = await fetch(`/api/super/school/${id}/reset-password`, {
    method: 'POST', headers: {'Content-Type':'application/json'},
    body: JSON.stringify({password: pw})
  });
  const d = await r.json();
  if (d.success) { closeModal('reset-pw-modal'); alert('✅ ' + d.message); }
  else { err.textContent = d.error || 'Failed to reset password.'; err.classList.remove('hidden'); }
}

// ── DELETE SCHOOL ─────────────────────
async function deleteSchool(id, name) {
  if (!confirm(`Archive "${name}"?\n\nAccess stops immediately for every admin, teacher, driver and parent. No records, rosters or payment history are deleted, and you can restore access with Activate.`)) return;
  const r = await fetch(`/api/super/school/${id}/delete`, {method:'DELETE'});
  const d = await r.json();
  if (d.success) { loadSchools(); loadAll(); alert(`${name} has been archived. Use Activate to restore it.`); }
  else alert('Archive failed: ' + (d.error || 'Unknown error'));
}

// ── PAYMENTS ──────────────────────────
async function loadPayments() {
  const r = await fetch('/api/super/payments');
  const data = await r.json();
  const statusBadge = s => ({
    pending:  '<span class="badge-warn">Pending</span>',
    verified: '<span class="badge-green">Verified</span>',
    rejected: '<span class="badge-grey">Rejected</span>'
  }[s] || esc(s));

  document.getElementById('payments-body').innerHTML = data.length ? data.map(p => `
    <tr>
      <td><strong>${esc(p.school)}</strong></td>
      <td><code>${esc(p.mpesa_code)}</code></td>
      <td><strong>KES ${Number(p.amount).toLocaleString()}</strong></td>
      <td>${esc(p.plan)}</td>
      <td>${esc(p.phone) || '—'}</td>
      <td>${statusBadge(p.status)}</td>
      <td style="font-size:.8rem">${esc(p.submitted_at)}</td>
      <td style="display:flex;gap:.3rem">
        ${p.status === 'pending' ? `
          <button class="btn-sm btn-success" onclick="verifyPayment(${Number(p.id)})">✅ Verify</button>
          <button class="btn-sm btn-del"     onclick="rejectPayment(${Number(p.id)})">✗ Reject</button>
        ` : '—'}
      </td>
    </tr>`).join('')
  : '<tr><td colspan="8" style="text-align:center;color:var(--muted);padding:2rem">No payments yet.</td></tr>';
}

async function verifyPayment(id) {
  if (!confirm('Verify this payment and activate the school?')) return;
  const r = await fetch(`/api/super/payment/${id}/verify`, {method:'POST'});
  const d = await r.json();
  if (d.success) { alert('✅ ' + d.message); loadPayments(); loadAll(); }
}

async function rejectPayment(id) {
  if (!confirm('Reject this payment?')) return;
  await fetch(`/api/super/payment/${id}/reject`, {method:'POST'});
  loadPayments();
}

// ── LOGS ──────────────────────────────
async function loadLogs() {
  const r = await fetch('/api/super/logs');
  const data = await r.json();
  document.getElementById('logs-body').innerHTML = data.length ? data.map(l => `
    <tr>
      <td style="white-space:nowrap;font-size:.82rem">${esc(l.time)}</td>
      <td><span class="badge-${l.user_type==='super'?'sky':l.user_type==='admin'?'red':'grey'}">${esc(l.user_type)}</span></td>
      <td>${esc(l.user_name)}</td>
      <td style="font-size:.85rem">${esc(l.action)}</td>
      <td style="color:var(--muted);font-size:.8rem">${esc(l.ip)}</td>
    </tr>`).join('')
  : '<tr><td colspan="5" style="text-align:center;color:var(--muted);padding:2rem">No logs yet.</td></tr>';
}

// ── SETTINGS ──────────────────────────
async function loadSettings() {
  const r = await fetch('/api/super/settings');
  const d = await r.json();
  if (d.error) return;
  document.getElementById('set-mpesa-number').value  = d.mpesa_number  || '';
  document.getElementById('set-mpesa-name').value    = d.mpesa_name    || '';
  document.getElementById('set-platform-name').value = d.platform_name || '';
  document.getElementById('set-trial-days').value    = d.trial_days    || 30;
  if (d.updated_at) {
    document.getElementById('set-updated').textContent = `Last updated: ${d.updated_at}`;
  }
}

async function saveSettings() {
  const err = document.getElementById('set-err');
  err.classList.add('hidden');
  const mpesa_number  = document.getElementById('set-mpesa-number').value.trim();
  const mpesa_name    = document.getElementById('set-mpesa-name').value.trim();
  const platform_name = document.getElementById('set-platform-name').value.trim();
  const trial_days    = parseInt(document.getElementById('set-trial-days').value) || 30;

  if (!mpesa_number || !mpesa_name) {
    err.textContent = 'M-Pesa number and name are required.';
    err.classList.remove('hidden'); return;
  }
  const r = await fetch('/api/super/settings', {
    method: 'PUT', headers: {'Content-Type':'application/json'},
    body: JSON.stringify({mpesa_number, mpesa_name, platform_name, trial_days})
  });
  const d = await r.json();
  if (d.success) {
    document.getElementById('set-updated').textContent = `✅ ${d.message}`;
  } else {
    err.textContent = d.error || 'Failed to save settings.';
    err.classList.remove('hidden');
  }
}

// ── TWO-FACTOR AUTH ───────────────────
let _tfaSecret = '';

function tfaMessage(text, color) {
  const msg = document.getElementById('tfa-msg');
  msg.textContent = text;
  msg.style.color = color || 'var(--muted)';
}

async function loadTwoFactorStatus() {
  const status = document.getElementById('tfa-status');
  const setupBtn = document.getElementById('tfa-setup-btn');
  const setupPanel = document.getElementById('tfa-setup-panel');
  const disablePanel = document.getElementById('tfa-disable-panel');
  const r = await fetch('/api/super/2fa/status');
  const d = await r.json();
  if (d.error) { status.textContent = d.error; return; }
  if (d.enabled) {
    status.textContent = `✅ Enabled — ${d.recovery_codes_remaining} recovery code(s) remaining`;
    status.style.color = 'var(--success)';
    setupBtn.classList.add('hidden');
    setupPanel.classList.add('hidden');
    disablePanel.classList.remove('hidden');
  } else {
    status.textContent = '⚠️ Not enabled';
    status.style.color = 'var(--warn)';
    setupBtn.classList.remove('hidden');
    setupPanel.classList.add('hidden');
    disablePanel.classList.add('hidden');
  }
}

async function startTwoFactorSetup() {
  tfaMessage('');
  const r = await fetch('/api/super/2fa/setup', { method: 'POST' });
  const d = await r.json();
  if (!d.success) { tfaMessage(d.error || 'Could not start setup.', 'var(--red)'); return; }
  _tfaSecret = d.secret;
  document.getElementById('tfa-secret').value = d.secret;
  document.getElementById('tfa-setup-btn').classList.add('hidden');
  document.getElementById('tfa-setup-panel').classList.remove('hidden');
  document.getElementById('tfa-enable-code').focus();
  tfaMessage('Add the secret to your authenticator app, then enter its code.');
}

async function enableTwoFactor() {
  const code = document.getElementById('tfa-enable-code').value.trim();
  if (!code) { tfaMessage('Enter the 6-digit code from your authenticator app.', 'var(--red)'); return; }
  const enrollToken = document.getElementById('tfa-enroll-token').value.trim();
  const r = await fetch('/api/super/2fa/enable', {
    method: 'POST', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({ secret: _tfaSecret, code, enroll_token: enrollToken })
  });
  const d = await r.json();
  if (!d.success) { tfaMessage(d.error || 'Could not enable 2FA.', 'var(--red)'); return; }
  _tfaSecret = '';
  document.getElementById('tfa-setup-panel').classList.add('hidden');
  document.getElementById('tfa-recovery-codes').textContent = d.recovery_codes.join('\n');
  document.getElementById('tfa-recovery-panel').classList.remove('hidden');
  document.getElementById('tfa-enable-code').value = '';
  document.getElementById('tfa-enroll-token').value = '';
  tfaMessage(d.message, 'var(--success)');
  loadTwoFactorStatus();
}

async function disableTwoFactor() {
  const code = document.getElementById('tfa-disable-code').value.trim();
  if (!code) { tfaMessage('Enter a current authenticator or recovery code to disable 2FA.', 'var(--red)'); return; }
  if (!confirm('Disable two-factor authentication for this account?')) return;
  const r = await fetch('/api/super/2fa/disable', {
    method: 'POST', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({ code })
  });
  const d = await r.json();
  if (!d.success) { tfaMessage(d.error || 'Could not disable 2FA.', 'var(--red)'); return; }
  document.getElementById('tfa-disable-code').value = '';
  document.getElementById('tfa-recovery-panel').classList.add('hidden');
  tfaMessage(d.message, 'var(--success)');
  loadTwoFactorStatus();
}

// ── DRILL-DOWN ────────────────────────
async function populateDrillSchools() {
  const r = await fetch('/api/super/schools');
  const data = await r.json();
  const sel = document.getElementById('drill-school-select');
  sel.innerHTML = '<option value="">— Select a School —</option>' +
    data.map(s => `<option value="${Number(s.id)}">${esc(s.name)} (${esc(s.code)})</option>`).join('');
}

function showDrillTab(tab, btn) {
  document.querySelectorAll('.drill-panel').forEach(p => p.style.display = 'none');
  document.querySelectorAll('.drill-tab').forEach(b => b.classList.remove('active'));
  document.getElementById('drill-' + tab).style.display = 'block';
  btn.classList.add('active');
}

async function loadDrillData() {
  const sid  = document.getElementById('drill-school-select').value;
  const date = document.getElementById('drill-date').value;
  if (!sid) { alert('Please select a school.'); return; }

  // Show tabs
  document.getElementById('drill-tabs').style.display = 'flex';

  // Get school name
  const sel = document.getElementById('drill-school-select');
  document.getElementById('drill-school-name').textContent =
    '🏫 ' + sel.options[sel.selectedIndex].text;

  // Load all three in parallel
  const [rRoster, rTeachers, rRoutes] = await Promise.all([
    fetch(`/api/super/school/${sid}/roster?date=${date}`),
    fetch(`/api/super/school/${sid}/teachers`),
    fetch(`/api/super/school/${sid}/routes`)
  ]);

  const roster   = await rRoster.json();
  const teachers = await rTeachers.json();
  const routes   = await rRoutes.json();

  // Render roster
  document.getElementById('drill-roster-body').innerHTML = roster.length
    ? roster.map((a, i) => `<tr>
        <td>${i+1}</td>
        <td><strong>${esc(a.teacher_name)}</strong></td>
        <td><code>${esc(a.teaching_code)}</code></td>
        <td>${esc(a.route_name)}</td>
        <td>${a.is_morning ? '🌅 Morning' : '🌆 Evening'}</td>
        <td><span class="status-${esc(a.status)}">${esc(String(a.status || '').toUpperCase())}</span></td>
      </tr>`).join('')
    : '<tr><td colspan="6" style="text-align:center;color:var(--muted);padding:1.5rem">No roster for this date</td></tr>';

  // Render teachers
  document.getElementById('drill-teachers-body').innerHTML = teachers.length
    ? teachers.map(t => `<tr>
        <td><strong>${esc(t.name)}</strong></td>
        <td><code>${esc(t.teaching_code)}</code></td>
        <td>${t.authorised ? '<span style="color:var(--success)">✔ Yes</span>' : '<span style="color:var(--red)">✘ No</span>'}</td>
        <td>${t.active ? '<span style="color:var(--success)">Active</span>' : '<span style="color:var(--muted)">Inactive</span>'}</td>
      </tr>`).join('')
    : '<tr><td colspan="4" style="text-align:center;color:var(--muted);padding:1.5rem">No teachers</td></tr>';

  // Render routes
  document.getElementById('drill-routes-body').innerHTML = routes.length
    ? routes.map(r => `<tr>
        <td><strong>${esc(r.name)}</strong></td>
        <td>${esc(r.description) || '—'}</td>
        <td>${r.is_morning ? '🌅 Yes' : '—'}</td>
        <td>${r.active ? '<span style="color:var(--success)">Active</span>' : '<span style="color:var(--muted)">Inactive</span>'}</td>
      </tr>`).join('')
    : '<tr><td colspan="4" style="text-align:center;color:var(--muted);padding:1.5rem">No routes</td></tr>';
}

// ── LOGOUT ────────────────────────────
async function logout() {
  await fetch('/api/logout', {method:'POST'});
  window.location.href = '/';
}

init();

// ══════════════════════════════════════════════════════
// LIVE GPS TRACKING — SUPER ADMIN (ALL SCHOOLS)
// ══════════════════════════════════════════════════════
let superMap = null;
let superMarkers = {};
let superTrackingInterval = null;

function initSuperTracking() {
  setTimeout(() => {
    if (!superMap) {
      superMap = L.map('super-map').setView([-1.2921, 36.8219], 7);
      L.tileLayer('https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png', {
        attribution: '© OpenStreetMap contributors', maxZoom: 19
      }).addTo(superMap);
    }
    refreshSuperTracking();
    if (superTrackingInterval) clearInterval(superTrackingInterval);
    superTrackingInterval = setInterval(refreshSuperTracking, 15000);
  }, 100);
}

async function refreshSuperTracking() {
  try {
    const r = await fetch('/api/super/tracking');
    if (!r.ok) return;
    const drivers = await r.json();
    renderSuperCards(drivers);
    updateSuperMapMarkers(drivers);
  } catch (e) {
    console.error('Super tracking error:', e);
  }
}

function renderSuperCards(drivers) {
  const container = document.getElementById('super-tracking-cards');
  if (!container) return;

  const live = drivers.filter(d => d.is_tracking && d.latitude);
  const offline = drivers.filter(d => !d.is_tracking || !d.latitude);

  if (drivers.length === 0) {
    container.innerHTML = '<p style="color:var(--muted);">No drivers registered across any school yet.</p>';
    return;
  }

  // Summary bar
  let html = `
    <div style="width:100%;background:var(--white);border-radius:10px;padding:1rem;box-shadow:var(--sh);display:flex;gap:2rem;flex-wrap:wrap;">
      <div><span style="font-size:1.5rem;font-weight:700;color:#2ecc71;">${live.length}</span><div style="font-size:0.8rem;color:var(--muted);">Live Now</div></div>
      <div><span style="font-size:1.5rem;font-weight:700;color:var(--muted);">${offline.length}</span><div style="font-size:0.8rem;color:var(--muted);">Offline</div></div>
      <div><span style="font-size:1.5rem;font-weight:700;color:var(--primary);">${drivers.length}</span><div style="font-size:0.8rem;color:var(--muted);">Total Drivers</div></div>
    </div>`;

  // Live driver cards
  html += live.map(d => `
    <div onclick="focusSuperDriver(${d.id})" style="
      background:var(--white);border-radius:10px;padding:1rem;
      box-shadow:var(--sh);cursor:pointer;min-width:180px;flex:1;
      border-left:4px solid #2ecc71;">
      <div style="font-weight:700;font-size:0.9rem;">${esc(d.name)}</div>
      <div style="font-size:0.8rem;color:var(--muted);">${esc(d.school_name)}</div>
      <div style="font-size:0.8rem;color:var(--muted);">${esc(d.route_name) || 'No route'}</div>
      <div style="font-size:0.75rem;color:#2ecc71;margin-top:0.3rem;">● LIVE — tap to view</div>
    </div>`).join('');

  container.innerHTML = html;
}

function updateSuperMapMarkers(drivers) {
  if (!superMap) return;

  const busIcon = L.divIcon({
    html: '<div style="font-size:22px;filter:drop-shadow(0 2px 4px rgba(0,0,0,0.4));">🚌</div>',
    className: '', iconSize: [28, 28], iconAnchor: [14, 14]
  });

  drivers.forEach(d => {
    if (!d.is_tracking || !d.latitude || !d.longitude) {
      if (superMarkers[d.id]) {
        superMap.removeLayer(superMarkers[d.id]);
        delete superMarkers[d.id];
      }
      return;
    }

    const pos = [d.latitude, d.longitude];
    const popup = `<strong>${esc(d.name)}</strong><br>${esc(d.school_name)}<br>${esc(d.route_name) || 'No route'}<br><span style="color:#2ecc71;">● Live</span>`;

    if (superMarkers[d.id]) {
      superMarkers[d.id].setLatLng(pos);
      superMarkers[d.id].setPopupContent(popup);
    } else {
      superMarkers[d.id] = L.marker(pos, { icon: busIcon }).addTo(superMap).bindPopup(popup);
    }
  });

  const livePositions = drivers
    .filter(d => d.is_tracking && d.latitude && d.longitude)
    .map(d => [d.latitude, d.longitude]);

  if (livePositions.length === 1) superMap.setView(livePositions[0], 15);
  else if (livePositions.length > 1) superMap.fitBounds(livePositions, { padding: [50, 50] });
}

function focusSuperDriver(id) {
  if (!superMap || !superMarkers[id]) return;
  superMap.setView(superMarkers[id].getLatLng(), 16);
  superMarkers[id].openPopup();
}
