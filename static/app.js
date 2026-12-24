const CARRIER_META = {
  telecom: { label: "中国电信", cls: "badge-telecom" },
  unicom: { label: "中国联通", cls: "badge-unicom" },
  mobile: { label: "中国移动", cls: "badge-mobile" },
  mock: { label: "演示数据", cls: "badge-mock" },
};

const STATUS_META = {
  active: { label: "会话正常", cls: "status-active" },
  expired: { label: "登录已失效", cls: "status-expired" },
  error: { label: "请求异常", cls: "status-error" },
  unknown: { label: "待同步", cls: "status-unknown" },
  expiring: { label: "即将过期", cls: "status-error" },
};

let accounts = [];

function showToast(msg) {
  const el = document.getElementById("toast");
  el.textContent = msg;
  el.classList.remove("hidden");
  clearTimeout(window.__toastTimer);
  window.__toastTimer = setTimeout(() => el.classList.add("hidden"), 2800);
}

function fmtData(mb) {
  if (mb == null) return "--";
  if (mb >= 1024) return `${(mb / 1024).toFixed(2)} GB`;
  return `${Number(mb).toFixed(0)} MB`;
}

function fmtTime(iso) {
  if (!iso) return "从未";
  return iso.replace("T", " ").slice(0, 19);
}

function escapeHtml(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

async function api(path, options = {}) {
  const resp = await fetch(path, {
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
    ...options,
  });
  if (!resp.ok) {
    const err = await resp.json().catch(() => ({ detail: `HTTP ${resp.status}` }));
    throw new Error(err.detail || `请求失败 (${resp.status})`);
  }
  return resp.json();
}

function renderSummary() {
  const strip = document.getElementById("summaryStrip");
  const total = accounts.length;
  const active = accounts.filter((a) => a.session_status === "active").length;
  const expired = accounts.filter((a) => a.session_status === "expired").length;
  const totalBalance = accounts.reduce((acc, a) => acc + (a.latest_usage?.balance || 0), 0);

  strip.innerHTML = `
    <div class="summary-tile"><div class="label">监控号码</div><div class="val">${total}</div></div>
    <div class="summary-tile"><div class="label">会话正常</div><div class="val" style="color:#6ee7b7">${active}</div></div>
    <div class="summary-tile"><div class="label">待更新凭证</div><div class="val" style="color:${expired ? '#fca5a5' : '#94a3b8'}">${expired}</div></div>
    <div class="summary-tile"><div class="label">合计话费余额</div><div class="val">¥${totalBalance.toFixed(2)}</div></div>
  `;
}

function progressBarHtml(title, rem, total, formatter) {
  if (rem == null && total == null) return "";
  const pct = total > 0 ? Math.max(0, Math.min(100, (rem / total) * 100)) : 0;
  const lowCls = pct <= 15 ? "low" : "";
  return `
    <div class="progress-item">
      <div class="p-head">
        <span>${title}</span>
        <span>剩余 ${formatter(rem)} / ${formatter(total)}</span>
      </div>
      <div class="bar ${lowCls}"><i style="width:${pct.toFixed(1)}%"></i></div>
    </div>
  `;
}

function renderCards() {
  const grid = document.getElementById("cardsGrid");
  if (!accounts.length) {
    grid.innerHTML = `<div class="empty-state">还没有添加任何号码，点击右上角「+ 添加账号」开始使用。</div>`;
    return;
  }

  grid.innerHTML = accounts
    .map((a) => {
      const c = CARRIER_META[a.carrier] || { label: a.carrier, cls: "badge-mock" };
      const s = STATUS_META[a.session_status] || STATUS_META.unknown;
      const u = a.latest_usage || {};

      const credTags = [];
      if (a.has_cookie) credTags.push("Cookie");
      if (a.has_token) credTags.push("Token");
      if (a.has_open_id) credTags.push("OpenID");

      return `
        <article class="card">
          <div class="card-head">
            <div>
              <h3 class="card-title">${escapeHtml(a.name)}</h3>
              <div class="card-phone">${escapeHtml(a.phone || "未填写号码")}</div>
            </div>
            <div class="badges">
              <span class="badge ${c.cls}">${c.label}</span>
              <span class="badge ${s.cls}">${s.label}</span>
            </div>
          </div>

          <div class="metrics-row">
            <div class="metric-box">
              <div class="k">话费余额</div>
              <div class="v">${u.balance != null ? u.balance.toFixed(2) : "--"}<small>元</small></div>
            </div>
            <div class="metric-box">
              <div class="k">本月已消费</div>
              <div class="v">${u.current_bill != null ? u.current_bill.toFixed(2) : "--"}<small>元</small></div>
            </div>
          </div>

          <div class="progress-block">
            ${progressBarHtml("通用流量", u.general_data_remaining_mb, u.general_data_total_mb, fmtData)}
            ${progressBarHtml("定向流量", u.directed_data_remaining_mb, u.directed_data_total_mb, fmtData)}
            ${progressBarHtml("语音通话", u.voice_remaining_min, u.voice_total_min, (v) => (v == null ? "--" : `${v} 分钟`))}
          </div>

          ${a.last_error ? `<div class="error-box">${escapeHtml(a.last_error)}</div>` : ""}

          <div class="meta">
            <span>上次同步：${fmtTime(a.last_sync_at)} · 每 ${a.poll_interval_minutes} 分钟</span>
            <span>上次保活：${fmtTime(a.last_keep_alive_at)} · 每 ${a.keep_alive_interval_minutes} 分钟</span>
            <span>凭证：${credTags.length ? credTags.join(" / ") : "无"} · 设备指纹：<code>${escapeHtml((a.device_id || "").slice(0, 12))}</code></span>
          </div>

          <div class="card-actions">
            <button class="btn btn-ghost btn-sm" onclick="refreshAccount('${a.id}')">立即同步</button>
            <button class="btn btn-ghost btn-sm" onclick="keepAliveAccount('${a.id}')">保活</button>
            <button class="btn btn-ghost btn-sm" onclick="openSessionModal('${a.id}', '${escapeHtml(a.name)}')">更新凭证</button>
            <button class="btn btn-danger btn-sm" onclick="deleteAccount('${a.id}', '${escapeHtml(a.name)}')">删除</button>
          </div>
        </article>
      `;
    })
    .join("");
}

async function loadAccounts() {
  try {
    accounts = await api("/api/accounts");
    renderSummary();
    renderCards();
  } catch (err) {
    showToast(`加载失败：${err.message}`);
  }
}

async function refreshAccount(id) {
  showToast("正在同步...");
  try {
    await api(`/api/accounts/${id}/refresh`, { method: "POST" });
    await loadAccounts();
    showToast("同步完成");
  } catch (err) {
    showToast(`同步失败：${err.message}`);
  }
}

async function keepAliveAccount(id) {
  showToast("正在执行保活...");
  try {
    const res = await api(`/api/accounts/${id}/keep-alive`, { method: "POST" });
    await loadAccounts();
    if (res.ok) {
      showToast(res.session_updated ? "保活成功，已自动更新 Cookie/Token" : "保活成功，当前会话有效");
    } else {
      showToast(`保活未通过：${res.message}`);
    }
  } catch (err) {
    showToast(`保活失败：${err.message}`);
  }
}

async function deleteAccount(id, name) {
  if (!confirm(`确定删除账号「${name}」及其所有历史记录吗？`)) return;
  try {
    await api(`/api/accounts/${id}`, { method: "DELETE" });
    await loadAccounts();
    showToast("已删除");
  } catch (err) {
    showToast(`删除失败：${err.message}`);
  }
}

function openSessionModal(id, name) {
  const form = document.getElementById("sessionForm");
  form.reset();
  form.elements.account_id.value = id;
  document.getElementById("sessionModalTitle").textContent = `更新凭证 · ${name}`;
  document.getElementById("sessionModal").classList.remove("hidden");
}

function openModal(id) {
  document.getElementById(id).classList.remove("hidden");
}
function closeModal(id) {
  document.getElementById(id).classList.add("hidden");
}

document.querySelectorAll("[data-close]").forEach((btn) => {
  btn.addEventListener("click", () => closeModal(btn.dataset.close));
});

document.getElementById("btnAddAccount").addEventListener("click", () => {
  document.getElementById("addAccountForm").reset();
  openModal("addModal");
});

document.getElementById("btnRefreshAll").addEventListener("click", async () => {
  showToast("正在刷新全部账号...");
  await Promise.all(accounts.map((a) => api(`/api/accounts/${a.id}/refresh`, { method: "POST" }).catch(() => null)));
  await loadAccounts();
  showToast("全部刷新完成");
});

document.getElementById("addAccountForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const fd = new FormData(e.target);
  const payload = {
    name: fd.get("name"),
    carrier: fd.get("carrier"),
    phone: fd.get("phone") || "",
    poll_interval_minutes: Number(fd.get("poll_interval_minutes") || 30),
    keep_alive_interval_minutes: Number(fd.get("keep_alive_interval_minutes") || 180),
    balance_alert_threshold: fd.get("balance_alert_threshold") ? Number(fd.get("balance_alert_threshold")) : null,
    data_alert_threshold_mb: fd.get("data_alert_threshold_mb") ? Number(fd.get("data_alert_threshold_mb")) : null,
    cookie: fd.get("cookie") || "",
    token: fd.get("token") || "",
    open_id: fd.get("open_id") || "",
  };
  try {
    await api("/api/accounts", { method: "POST", body: JSON.stringify(payload) });
    closeModal("addModal");
    await loadAccounts();
    showToast("账号已添加");
  } catch (err) {
    showToast(`添加失败：${err.message}`);
  }
});

document.getElementById("sessionForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const fd = new FormData(e.target);
  const id = fd.get("account_id");
  const payload = {};
  for (const key of ["cookie", "token", "open_id"]) {
    const val = (fd.get(key) || "").trim();
    if (val) payload[key] = val;
  }
  try {
    await api(`/api/accounts/${id}/session`, { method: "POST", body: JSON.stringify(payload) });
    closeModal("sessionModal");
    await loadAccounts();
    showToast("凭证已更新并触发同步");
  } catch (err) {
    showToast(`更新失败：${err.message}`);
  }
});

document.getElementById("btnNotifyModal").addEventListener("click", async () => {
  try {
    const cfg = await api("/api/notifications");
    const form = document.getElementById("notifyForm");
    form.elements.enabled.checked = !!cfg.enabled;
    form.elements.notify_on_session_expired.checked = !!cfg.notify_on_session_expired;
    form.elements.notify_on_low_balance.checked = !!cfg.notify_on_low_balance;
    form.elements.notify_on_low_data.checked = !!cfg.notify_on_low_data;
    form.elements.cooldown_minutes.value = cfg.cooldown_minutes ?? 360;
    form.elements.bark_url.value = cfg.bark_url || "";
    form.elements.wecom_webhook.value = cfg.wecom_webhook || "";
    form.elements.dingtalk_webhook.value = cfg.dingtalk_webhook || "";
    form.elements.dingtalk_secret.value = cfg.dingtalk_secret || "";
    form.elements.telegram_bot_token.value = cfg.telegram_bot_token || "";
    form.elements.telegram_chat_id.value = cfg.telegram_chat_id || "";
    form.elements.generic_webhook_url.value = cfg.generic_webhook_url || "";
    openModal("notifyModal");
  } catch (err) {
    showToast(`读取推送设置失败：${err.message}`);
  }
});

function readNotifyForm() {
  const form = document.getElementById("notifyForm");
  return {
    enabled: form.elements.enabled.checked,
    notify_on_session_expired: form.elements.notify_on_session_expired.checked,
    notify_on_low_balance: form.elements.notify_on_low_balance.checked,
    notify_on_low_data: form.elements.notify_on_low_data.checked,
    cooldown_minutes: Number(form.elements.cooldown_minutes.value || 360),
    bark_url: form.elements.bark_url.value.trim(),
    wecom_webhook: form.elements.wecom_webhook.value.trim(),
    dingtalk_webhook: form.elements.dingtalk_webhook.value.trim(),
    dingtalk_secret: form.elements.dingtalk_secret.value.trim(),
    telegram_bot_token: form.elements.telegram_bot_token.value.trim(),
    telegram_chat_id: form.elements.telegram_chat_id.value.trim(),
    generic_webhook_url: form.elements.generic_webhook_url.value.trim(),
  };
}

document.getElementById("notifyForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  try {
    await api("/api/notifications", { method: "PUT", body: JSON.stringify(readNotifyForm()) });
    closeModal("notifyModal");
    showToast("推送设置已保存");
  } catch (err) {
    showToast(`保存失败：${err.message}`);
  }
});

document.getElementById("btnTestNotify").addEventListener("click", async () => {
  try {
    const res = await api("/api/notifications/test", { method: "POST", body: JSON.stringify(readNotifyForm()) });
    const entries = Object.entries(res.results || {});
    if (!entries.length) {
      showToast("请先填写至少一个推送通道");
      return;
    }
    showToast(entries.map(([k, v]) => `${k}: ${v}`).join(" | "));
  } catch (err) {
    showToast(`测试失败：${err.message}`);
  }
});

loadAccounts();
