/* ============================================================
   Cloud Guardian - shared front-end helpers
   fetchJSON (CSRF aware) / toast / confirm / loading / charts
   ============================================================ */

/* ---------- fetch wrapper with CSRF + JSON handling ---------- */
async function fetchJSON(url, options = {}) {
  const opts = Object.assign({method: "GET", headers: {}}, options);
  opts.headers["X-Requested-With"] = "XMLHttpRequest";
  if (opts.body && typeof opts.body !== "string") {
    opts.body = JSON.stringify(opts.body);
  }
  if (opts.body) {
    opts.headers["Content-Type"] = "application/json";
  } 
  opts.headers["X-CSRF-Token"] = window.CSRF_TOKEN;
  
  const resp = await fetch(url, opts);
  let data = {};
  try { data = await resp.json(); } catch (e) { /* non-JSON response */ }
  if (resp.status === 401) {
    toast("Session expired - please log in again.", "warning");
    setTimeout(() => window.location.href = "/login", 1200);
    throw new Error("Unauthorized");
  }
  if (resp.status === 403) {
    throw new Error(data.error || "Administrator role required.");
  }
  if (!resp.ok && !data.error) {
    throw new Error(`HTTP ${resp.status}`);
  }
  return data;
}

/* ---------- toast notifications ---------- */
function toast(message, variant = "info", delay = 5200) {
  const colors = {
    success: "text-bg-success", danger: "text-bg-danger",
    warning: "text-bg-warning", info: "text-bg-info text-dark",
  };
  const icons = {
    success: "bi-check-circle-fill", danger: "bi-x-octagon-fill",
    warning: "bi-exclamation-triangle-fill", info: "bi-info-circle-fill",
  };
  const el = document.createElement("div");
  el.className = `toast align-items-center border-0 ${colors[variant] || colors.info}`;
  el.setAttribute("role", "alert");
  el.innerHTML = `
    <div class="d-flex">
      <div class="toast-body"><i class="bi ${icons[variant] || icons.info} me-2"></i>${escapeHtml(String(message ?? ""))}</div>
      <button type="button" class="btn-close ${variant === "info" ? "btn-close-dark" : "btn-close-white"} me-2 m-auto" data-bs-dismiss="toast"></button>
    </div>`;
  document.getElementById("toastContainer").appendChild(el);
  const t = new bootstrap.Toast(el, {delay});
  t.show();
  el.addEventListener("hidden.bs.toast", () => el.remove());
}

function escapeHtml(text) {
  const div = document.createElement("div");
  div.textContent = text;
  return div.innerHTML;
}

/* ---------- confirmation dialog ---------- */
let _confirmModal = null;
function confirmAction(title, message, onConfirm, okLabel = "Confirm") {
  _confirmModal = _confirmModal || new bootstrap.Modal(document.getElementById("confirmModal"));
  document.getElementById("confirmModalBody").innerHTML =
    `<h6 class="fw-bold">${escapeHtml(title)}</h6><p class="small text-secondary mb-0">${escapeHtml(message)}</p>`;
  const okBtn = document.getElementById("confirmModalOk");
  okBtn.textContent = okLabel;
  const handler = () => {
    okBtn.removeEventListener("click", handler);
    _confirmModal.hide();
    onConfirm();
  };
  okBtn.removeEventListener("click", handler);
  okBtn.addEventListener("click", handler);
  _confirmModal.show();
}

/* ---------- loading overlay ---------- */
function setLoading(show, text = "Working...") {
  const overlay = document.getElementById("loadingOverlay");
  document.getElementById("loadingOverlayText").textContent = text;
  overlay.classList.toggle("d-none", !show);
}

/* ---------- misc ---------- */
function toggle(id, show) {
  const el = document.getElementById(id);
  if (el) el.classList.toggle("d-none", !show);
}

/* ---------- Chart.js dark-theme helpers ---------- */
(function initChartTheme() {
  if (typeof Chart === "undefined") return;
  Chart.defaults.color = "#94a3b8";
  Chart.defaults.borderColor = "rgba(148,163,184,.15)";
  Chart.defaults.font.family = "'Segoe UI', system-ui, sans-serif";
  Chart.defaults.plugins.legend.labels.boxWidth = 12;
  Chart.defaults.plugins.tooltip.backgroundColor = "#16213a";
  Chart.defaults.plugins.tooltip.borderColor = "#24334f";
  Chart.defaults.plugins.tooltip.borderWidth = 1;
})();

const CHART_PALETTE = ["#22d3ee", "#a78bfa", "#34d399", "#fbbf24", "#f87171",
  "#38bdf8", "#f472b6", "#4ade80", "#fb923c", "#e879f9",
  "#60a5fa", "#facc15", "#2dd4bf", "#fca5a5", "#c084fc"];

function lineChart(canvasId, labels, datasets, yExtra = {}) {
  const ctx = document.getElementById(canvasId);
  if (!ctx) return null;
  return new Chart(ctx, {
    type: "line",
    data: {labels, datasets},
    options: {
      responsive: true, maintainAspectRatio: true,
      interaction: {mode: "index", intersect: false},
      scales: {
        x: {ticks: {maxTicksLimit: 12, maxRotation: 0}},
        y: Object.assign({beginAtZero: true}, yExtra),
      },
      plugins: {legend: {display: datasets.length > 1}},
    },
  });
}

function barChart(canvasId, labels, datasets, yExtra = {}) {
  const ctx = document.getElementById(canvasId);
  if (!ctx) return null;
  return new Chart(ctx, {
    type: "bar",
    data: {labels, datasets},
    options: {
      responsive: true,
      scales: {
        x: {ticks: {maxTicksLimit: 16, maxRotation: 0}},
        y: Object.assign({beginAtZero: true}, yExtra),
      },
      plugins: {legend: {display: datasets.length > 1}},
    },
  });
}

function groupedBarChart(canvasId, labels, series) {
  const ctx = document.getElementById(canvasId);
  if (!ctx) return null;
  return new Chart(ctx, {
    type: "bar",
    data: {
      labels,
      datasets: series.map((s, i) => ({
        label: s.label, data: s.data,
        backgroundColor: s.color || CHART_PALETTE[i % CHART_PALETTE.length],
        borderRadius: 3,
      })),
    },
    options: {
      responsive: true,
      scales: {x: {ticks: {maxTicksLimit: 20, maxRotation: 0}}, y: {beginAtZero: true}},
    },
  });
}

function pieChart(canvasId, labels, values) {
  const ctx = document.getElementById(canvasId);
  if (!ctx) return null;
  return new Chart(ctx, {
    type: "doughnut",
    data: {
      labels,
      datasets: [{
        data: values,
        backgroundColor: CHART_PALETTE,
        borderColor: "#111a2c", borderWidth: 2,
      }],
    },
    options: {
      responsive: true, cutout: "58%",
      plugins: {legend: {position: "right", labels: {boxWidth: 10, font: {size: 11}}}},
    },
  });
}

/* ---------- sidebar toggle (mobile) ---------- */
document.addEventListener("DOMContentLoaded", () => {
  const toggleBtn = document.getElementById("sidebarToggle");
  const sidebar = document.getElementById("sidebar");
  if (toggleBtn && sidebar) {
    toggleBtn.addEventListener("click", () => sidebar.classList.toggle("open"));
    document.addEventListener("click", (ev) => {
      if (sidebar.classList.contains("open") && !sidebar.contains(ev.target)
          && ev.target !== toggleBtn && !toggleBtn.contains(ev.target)) {
        sidebar.classList.remove("open");
      }
    });
  }
});
