"use strict";
const $ = (s, r = document) => r.querySelector(s);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
let S = null; // последняя сводка /api/state
let tab = "overview";
let setupMode = false;

async function api(path, opts = {}) {
  const o = { headers: {}, ...opts };
  if (o.json !== undefined) { o.body = JSON.stringify(o.json); o.headers["Content-Type"] = "application/json"; delete o.json; }
  const r = await fetch(path, o);
  if (r.status === 401 && path !== "/api/login") { showAuth(); throw new Error("нужен вход"); }
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.detail || data.error || r.statusText);
  return data;
}
function toast(msg) { const t = $("#toast"); t.textContent = msg; t.classList.remove("hidden"); clearTimeout(t._h); t._h = setTimeout(() => t.classList.add("hidden"), 3500); }
async function act(fn, ok) { try { await fn(); if (ok) toast(ok); await refresh(); } catch (e) { toast("Ошибка: " + e.message); } }

const STATE = {
  draft: ["Пишется", ""], waiting: ["Ждёт рендера", "info"], rendering: ["Рендер", "info"], review: ["Ждёт проверки Claude", "warn"],
  assembling: ["Сборка", "info"], ready: ["Собрано", "info"], uploading: ["Загрузка", "info"], uploaded: ["Ждёт тебя", "good"],
  published: ["Опубликовано", "good"], rejected: ["Отклонено", ""], error: ["Ошибка", "bad"],
};
const SHOT = { pending: "ждёт", queued: "в очереди", rendering: "рендер", done: "готов", flagged: "флаги", accepted: "принят", failed: "ошибка" };
const pill = (st) => { const [t, c] = STATE[st] || [st, ""]; return `<span class="pill ${c}">${esc(t)}</span>`; };
const fmtDur = (s) => { s = Math.round(s || 0); const h = Math.floor(s / 3600), m = Math.round((s % 3600) / 60); return h ? `${h} ч ${m} мин` : `${m} мин`; };
const clock = (secFromNow) => new Date(Date.now() + secFromNow * 1000).toLocaleTimeString("ru-RU", { hour: "2-digit", minute: "2-digit" });

// ---------- вход ----------
async function showAuth() {
  const a = await fetch("/api/auth").then((r) => r.json());
  $("#main").classList.add("hidden"); $("#auth").classList.remove("hidden");
  setupMode = !a.has_password;
  $("#auth-pw2").classList.toggle("hidden", !setupMode);
  $("#auth-hint").textContent = setupMode ? "Первый запуск: придумай пароль (минимум 8 символов). Его можно задать только на самом ПК." : "";
  $("#auth-form button").textContent = setupMode ? "Задать пароль" : "Войти";
}
$("#auth-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const pw = $("#auth-pw").value;
  try {
    if (setupMode) {
      if (pw !== $("#auth-pw2").value) throw new Error("пароли не совпадают");
      await api("/api/setup", { method: "POST", json: { password: pw } });
    } else await api("/api/login", { method: "POST", json: { password: pw } });
    $("#auth-err").textContent = ""; $("#auth-pw").value = ""; $("#auth-pw2").value = "";
    start();
  } catch (err) { $("#auth-err").textContent = err.message; }
});

// ---------- вкладки ----------
document.querySelectorAll("#tabs button").forEach((b) => b.addEventListener("click", () => {
  tab = b.dataset.tab;
  document.querySelectorAll("#tabs button").forEach((x) => x.classList.toggle("active", x === b));
  document.querySelectorAll("main > section").forEach((s) => s.classList.toggle("hidden", s.id !== "tab-" + tab));
  render();
}));
$("#modal-close").onclick = () => $("#modal").classList.add("hidden");
$("#modal").onclick = (e) => { if (e.target.id === "modal") $("#modal").classList.add("hidden"); };

async function refresh() {
  try { S = await api("/api/state"); render(); } catch (e) { /* покажется экран входа */ }
}
function render() {
  if (!S) return;
  const nIdeas = S.ideas.proposed.length, nWait = S.episodes.filter((e) => e.state === "uploaded").length;
  $("#ideas-badge").textContent = nIdeas; $("#ideas-badge").classList.toggle("hidden", !nIdeas);
  $("#ep-badge").textContent = nWait; $("#ep-badge").classList.toggle("hidden", !nWait);
  ({ overview, ideas, episodes, stats, comfy, log, settings })[tab]();
}

// ---------- обзор ----------
function overview() {
  const a = S.app || {}, q = a.queue || { shots: 0, seconds: 0 }, cur = a.current;
  let curHtml = '<span class="muted">ничего не рендерится</span>';
  if (cur) {
    const el = (Date.now() / 1000 - cur.since), pct = Math.min(100, (el / cur.eta) * 100);
    curHtml = `<div>${esc(cur.episode)} / ${esc(cur.shot)} · ${cur.dur?.toFixed(1)} с видео</div>
      <div class="progress" style="margin-top:6px"><div style="width:${pct.toFixed(0)}%"></div></div>
      <div class="muted small">прошло ${fmtDur(el)} из ~${fmtDur(cur.eta)}</div>`;
  }
  const waiting = S.episodes.filter((e) => e.state === "uploaded");
  $("#tab-overview").innerHTML = `
    ${!S.template_ok ? '<div class="card"><b>Нет шаблона H3.</b> <span class="muted">Загрузи h3_fast_api.json в Настройках — без него рендер не начнётся.</span></div>' : ""}
    <div class="grid">
      <div class="card kpi"><div class="l">ComfyUI</div><div class="v">${a.comfy_alive ? '<span class="pill good">работает</span>' : '<span class="pill bad">не отвечает</span>'}</div>
        <div class="row" style="margin-top:8px">${a.comfy_alive ? '<button class="btn" data-comfy="restart">Перезапуск</button><button class="btn bad" data-comfy="stop">Стоп</button>' : '<button class="btn primary" data-comfy="start">Запустить</button>'}</div></div>
      <div class="card kpi"><div class="l">Окно рендера</div><div class="v">${a.in_window ? '<span class="pill good">открыто</span>' : '<span class="pill">закрыто</span>'} ${a.paused ? '<span class="pill warn">пауза</span>' : ""}</div></div>
      <div class="card kpi"><div class="l">Очередь</div><div class="v">${q.shots} шотов</div><div class="l">${q.seconds ? `~${fmtDur(q.seconds)}${a.in_window && !a.paused ? `, до ~${clock(q.seconds)}` : ""}` : ""}</div></div>
      <div class="card kpi"><div class="l">YouTube</div><div class="v">${a.youtube ? '<span class="pill good">подключён</span>' : '<span class="pill warn">не подключён</span>'}</div></div>
    </div>
    <div class="card"><div class="row space"><h3>Сейчас</h3>
      <button class="btn" id="pause-btn">${a.paused ? "Снять с паузы" : "Пауза очереди"}</button></div>${curHtml}</div>
    ${waiting.length ? `<div class="card"><h3>Ждут публикации: ${waiting.length}</h3>${waiting.map((e) => `<div>${esc(e.title)}</div>`).join("")}
      <button class="btn primary" style="margin-top:8px" onclick="document.querySelector('[data-tab=episodes]').click()">Открыть серии</button></div>` : ""}
    ${S.ideas.proposed.length ? `<div class="card"><h3>Новые идеи: ${S.ideas.proposed.length}</h3><button class="btn primary" onclick="document.querySelector('[data-tab=ideas]').click()">Выбрать</button></div>` : ""}
    <div class="muted small">Рабочая папка: ${esc(S.workspace)} · обновлено ${esc((a.updated || "").slice(11, 19))}</div>`;
  bindComfy();
  $("#pause-btn").onclick = () => act(() => api("/api/engine/pause", { method: "POST", json: { paused: !a.paused } }));
}

// ---------- идеи ----------
function ideaCard(i, actions) {
  return `<div class="card"><h3>${esc(i.title)}</h3>
    ${i.logline ? `<div>${esc(i.logline)}</div>` : ""}${i.hook ? `<div class="muted small">Хук: ${esc(i.hook)}</div>` : ""}
    ${i.notes ? `<div class="muted small">${esc(i.notes)}</div>` : ""}${i.user_comment ? `<div class="small">Твой комментарий: ${esc(i.user_comment)}</div>` : ""}
    ${actions ? `<div class="row" style="margin-top:10px"><input placeholder="Комментарий (необязательно)" id="c-${esc(i.id)}" style="flex:1;min-width:200px">
      <button class="btn good" data-yes="${esc(i.id)}">Берём</button><button class="btn bad" data-no="${esc(i.id)}">Нет</button></div>` : ""}</div>`;
}
function ideas() {
  const I = S.ideas;
  $("#tab-ideas").innerHTML = `<h2>Предложены (${I.proposed.length})</h2>
    ${I.proposed.map((i) => ideaCard(i, true)).join("") || '<p class="muted">Новых идей нет — Claude предложит в понедельник.</p>'}
    <h2>Одобрены</h2>${I.approved.slice(-10).reverse().map((i) => ideaCard(i)).join("") || '<p class="muted">—</p>'}`;
  const decide = (id, approve) => act(() => api(`/api/ideas/${encodeURIComponent(id)}/decide`, { method: "POST", json: { approve, comment: $("#c-" + CSS.escape(id))?.value || "" } }), approve ? "Идея взята" : "Отклонено");
  document.querySelectorAll("[data-yes]").forEach((b) => (b.onclick = () => decide(b.dataset.yes, true)));
  document.querySelectorAll("[data-no]").forEach((b) => (b.onclick = () => decide(b.dataset.no, false)));
}

// ---------- серии ----------
function episodes() {
  const E = S.episodes;
  $("#tab-episodes").innerHTML = E.length ? E.map(epCard).join("") : '<p class="muted">Серий пока нет.</p>';
  document.querySelectorAll("[data-thumb]").forEach((img) => (img.onclick = () =>
    act(() => api(`/api/episodes/${img.dataset.ep}/thumbnail`, { method: "POST", json: { rel: img.dataset.thumb } }), "Обложка выбрана")));
  document.querySelectorAll("[data-publish]").forEach((b) => (b.onclick = () => {
    if (confirm("Опубликовать серию и её Shorts публично?")) act(() => api(`/api/episodes/${b.dataset.publish}/publish`, { method: "POST" }), "Опубликовано");
  }));
  document.querySelectorAll("[data-reject]").forEach((b) => (b.onclick = () => {
    const reason = prompt("Почему отклоняем? (Claude учтёт)"); if (reason !== null) act(() => api(`/api/episodes/${b.dataset.reject}/reject`, { method: "POST", json: { reason } }), "Отклонено");
  }));
  document.querySelectorAll("[data-retry]").forEach((b) => (b.onclick = () => act(() => api(`/api/episodes/${b.dataset.retry}/retry`, { method: "POST" }), "Повтор")));
  document.querySelectorAll("[data-detail]").forEach((b) => (b.onclick = () => detail(b.dataset.detail)));
}
function epCard(e) {
  const c = e.counts || {}, done = (c.done || 0) + (c.accepted || 0) + (c.flagged || 0);
  const f = (rel) => `/files/${encodeURIComponent(e.id)}/${rel.split("/").map(encodeURIComponent).join("/")}`;
  let body = "";
  if (["waiting", "rendering", "review"].includes(e.state))
    body = `<div class="progress"><div style="width:${e.shots ? (done / e.shots) * 100 : 0}%"></div></div><div class="muted small">${done} из ${e.shots} шотов${c.flagged ? `, с флагами: ${c.flagged}` : ""}${c.failed ? `, ошибок: ${c.failed}` : ""}</div>`;
  if (e.output && ["ready", "uploading", "uploaded", "published"].includes(e.state)) {
    body += `<video controls preload="metadata" src="${f(e.output)}"></video>`;
    if (e.thumbnails?.length) body += `<div class="muted small" style="margin:8px 0 4px">Обложка:</div><div class="thumbs">${e.thumbnails.map((t) =>
      `<img src="${f(t)}" data-ep="${esc(e.id)}" data-thumb="${esc(t)}" class="${t === e.chosen_thumbnail ? "on" : ""}">`).join("")}</div>`;
    const md = e.metadata || {};
    if (md.title) body += `<div style="margin-top:8px"><b>${esc(md.title)}</b><div class="muted small" style="white-space:pre-wrap">${esc((md.description || "").slice(0, 400))}</div></div>`;
    const sh = Object.keys(e.shorts || {});
    if (sh.length) body += `<div class="muted small" style="margin-top:6px">Shorts: ${sh.map(esc).join(", ")}</div>`;
  }
  if (e.upload?.url) body += `<div class="small" style="margin-top:6px"><a href="${esc(e.upload.url)}" target="_blank" rel="noopener">${esc(e.upload.url)}</a> · ${esc(e.upload.privacy)}${e.upload.error ? ` · <span class="flags">${esc(e.upload.error)}</span>` : ""}</div>`;
  if (e.error) body += `<div class="err small" style="white-space:pre-wrap">${esc(e.error.slice(-600))}</div>`;
  const btns = [`<button class="btn" data-detail="${esc(e.id)}">Подробно</button>`];
  if (e.state === "uploaded") btns.unshift(`<button class="btn good" data-publish="${esc(e.id)}">Опубликовать</button>`, `<button class="btn bad" data-reject="${esc(e.id)}">Отклонить</button>`);
  if (e.state === "ready" && !(S.app || {}).youtube) btns.unshift('<span class="muted small">YouTube не подключён — загрузка начнётся после подключения</span>');
  if (e.state === "error") btns.unshift(`<button class="btn" data-retry="${esc(e.id)}">Повторить</button>`);
  return `<div class="card"><div class="row space"><h3>${esc(e.title)} <span class="muted small">${esc(e.id)}</span></h3>${pill(e.state)}</div>${body}<div class="row" style="margin-top:10px">${btns.join("")}</div></div>`;
}
async function detail(id) {
  try {
    const d = await api(`/api/episodes/${encodeURIComponent(id)}`), ep = d.episode, st = d.status;
    const f = (rel) => `/files/${encodeURIComponent(id)}/${rel.split("/").map(encodeURIComponent).join("/")}`;
    $("#modal-content").innerHTML = `<h2>${esc(ep.title)}</h2>${pill(st.state)}
      ${ep.shots.map((s) => { const ss = st.shots[s.id] || {}; return `<div class="card" style="margin-top:10px"><div class="row space"><b>${esc(s.id)}</b><span class="pill ${ss.state === "flagged" ? "warn" : ss.state === "failed" ? "bad" : ""}">${esc(SHOT[ss.state || "pending"] || ss.state)}</span></div>
        <div class="muted small">${s.need} с · рефов: ${s.refs.length} · попыток: ${ss.attempts || 0}${ss.render_seconds ? ` · счёт ${Math.round(ss.render_seconds)} с` : ""}</div>
        ${ss.flags?.length ? `<div class="flags">${ss.flags.map(esc).join("; ")}</div>` : ""}${ss.error ? `<div class="err small">${esc(ss.error)}</div>` : ""}
        ${ss.sheet ? `<img class="sheet" src="${f(ss.sheet)}" loading="lazy">` : ""}</div>`; }).join("")}
      <h3 style="margin-top:12px">История</h3><div class="log">${(st.log || []).slice().reverse().map((l) => `<div>${esc(l)}</div>`).join("")}</div>`;
    $("#modal").classList.remove("hidden");
  } catch (e) { toast(e.message); }
}

// ---------- статистика ----------
async function stats() {
  const el = $("#tab-stats");
  el.innerHTML = '<p class="muted">Загрузка…</p>';
  let d; try { d = await api("/api/stats"); } catch (e) { el.innerHTML = `<p class="err">${esc(e.message)}</p>`; return; }
  const rows = Object.entries(d.videos || {}).sort((a, b) => (b[1].views || 0) - (a[1].views || 0));
  el.innerHTML = `<div class="row space"><h2>Статистика</h2><button class="btn" id="st-refresh">Обновить</button></div>
    <p class="muted small">Обновлено: ${esc(d.updated || "никогда")}. Досмотр и подписки — за 28 дней (YouTube Analytics отстаёт на 1–2 дня). CTR обложек есть только в YouTube Studio.</p>
    ${rows.length ? `<div class="card" style="overflow:auto"><table><tr><th>Видео</th><th>Тип</th><th class="n">Просмотры</th><th class="n">Досмотр</th><th class="n">Ср. время</th><th class="n">Подписки</th><th class="n">Лайки</th></tr>
    ${rows.map(([id, v]) => { const a = v.analytics_28d || {}; return `<tr><td><a href="https://youtu.be/${esc(id)}" target="_blank" rel="noopener">${esc(v.title || id)}</a></td><td>${v.kind === "short" ? "Shorts" : "Серия"}</td>
      <td class="n">${v.views ?? "—"}</td><td class="n">${a.averageViewPercentage != null ? Math.round(a.averageViewPercentage) + "%" : "—"}</td>
      <td class="n">${a.averageViewDuration != null ? a.averageViewDuration + " с" : "—"}</td><td class="n">${a.subscribersGained ?? "—"}</td><td class="n">${v.likes ?? "—"}</td></tr>`; }).join("")}</table></div>` : '<p class="muted">Пока нет загруженных видео.</p>'}`;
  $("#st-refresh").onclick = () => act(() => api("/api/stats/refresh", { method: "POST" }), "Статистика обновлена").then(stats);
}

// ---------- ComfyUI ----------
const COMFY_MSG = { start: "Запускаю ComfyUI…", stop: "ComfyUI остановлен", restart: "Перезапускаю ComfyUI…" };
function bindComfy() {
  document.querySelectorAll("[data-comfy]").forEach((b) => (b.onclick = () => {
    const a = b.dataset.comfy;
    if (a === "stop" && !confirm("Остановить ComfyUI? Текущий рендер прервётся.")) return;
    b.disabled = true;
    act(() => api(`/api/comfy/${a}`, { method: "POST" }), COMFY_MSG[a]).then(() => { if (tab === "comfy") comfy(); });
  }));
}
async function comfy() {
  const el = $("#tab-comfy");
  let d; try { d = await api("/api/comfy/log?lines=400"); } catch (e) { return; }
  const alive = (S.app || {}).comfy_alive;
  const keep = el.querySelector(".log-box"), atBottom = !keep || keep.scrollTop + keep.clientHeight >= keep.scrollHeight - 30;
  el.innerHTML = `<div class="row space"><h2>ComfyUI ${alive ? '<span class="pill good">работает</span>' : '<span class="pill bad">не отвечает</span>'}</h2>
    <div class="row">${alive ? '<button class="btn" data-comfy="restart">Перезапустить</button><button class="btn bad" data-comfy="stop">Остановить</button>' : '<button class="btn primary" data-comfy="start">Запустить</button>'}</div></div>
    <p class="muted small">${d.hidden ? "Запуск без окна: вывод консоли — здесь (state/comfyui.log, прошлый запуск — comfyui.prev.log)." : "Скрытый запуск выключен в настройках — вывод в окне консоли."}
    Если ComfyUI запущен вручную через .bat, его вывод здесь не виден.</p>
    <div class="card log log-box" style="max-height:65vh;overflow:auto">${esc(d.log) || '<span class="muted">журнал пуст</span>'}</div>`;
  const box = el.querySelector(".log-box"); if (atBottom) box.scrollTop = box.scrollHeight;
  bindComfy();
}

// ---------- журнал ----------
function log() {
  $("#tab-log").innerHTML = `<h2>Журнал</h2><div class="card log">${S.log.map((l) => `<div><span class="muted">${esc((l.t || "").replace("T", " ").slice(0, 19))}</span> ${esc(l.msg)}</div>`).join("") || "пусто"}</div>`;
}

// ---------- настройки ----------
async function settings() {
  const el = $("#tab-settings");
  let d; try { d = await api("/api/settings"); } catch (e) { return; }
  const s = d.settings, y = d.youtube;
  el.innerHTML = `
  <div class="card"><h3>YouTube</h3>
    <p>${y.connected ? '<span class="pill good">подключён</span>' : '<span class="pill warn">не подключён</span>'}</p>
    <label>1. client_secret.json (OAuth-клиент «Desktop app» из Google Cloud) ${y.client_secret ? "— загружен ✓" : ""}</label>
    <input type="file" id="cs-file" accept=".json">
    <div class="row" style="margin-top:10px"><button class="btn primary" id="yt-auth" ${y.client_secret ? "" : "disabled"}>2. Войти в Google</button>
    ${y.connected ? '<button class="btn bad" id="yt-off">Отключить</button>' : ""}</div>
    <p class="muted small">Вход открывает окно Google на домашнем ПК — делается один раз, сидя за ним.</p>
    <label>ID плейлиста для серий (необязательно)</label><input id="s-playlist" value="${esc(s.youtube_playlist_id)}"></div>
  <div class="card"><h3>Рендер</h3>
    <label>Шаблон H3 (h3_fast_api.json — «h3 fast» в API-формате) ${S.template_ok ? "— загружен ✓" : ""}</label><input type="file" id="tpl-file" accept=".json">
    <label>Когда рендерить</label><select id="s-mode"><option value="window">Только в окне</option><option value="always">Всегда</option></select>
    <div class="row"><div style="flex:1"><label>С</label><input id="s-start" value="${esc(s.render_window.start)}"></div><div style="flex:1"><label>До</label><input id="s-end" value="${esc(s.render_window.end)}"></div></div>
    <label>Адрес ComfyUI</label><input id="s-url" value="${esc(s.comfy_url)}">
    <label>Папка ComfyUI (где input/ и output/)</label><input id="s-root" value="${esc(s.comfy_root)}">
    <label>Файл запуска ComfyUI (.bat), пусто — не запускать самой</label><input id="s-bat" value="${esc(s.comfy_start_bat)}">
    <label><input type="checkbox" id="s-hidden" style="width:auto" ${s.comfy_hidden ? "checked" : ""}> Запускать ComfyUI без окна консоли (вывод — во вкладке ComfyUI)</label>
    <label>Скорость H3, секунд счёта на 1 с видео (уточняется сама)</label><input id="s-speed" type="number" step="0.1" value="${s.sec_per_video_sec}"></div>
  <div class="card"><h3>Приложение</h3>
    <label>Рабочая папка (общая с Claude)</label><input id="s-ws" value="${esc(s.workspace)}">
    <label>Порт</label><input id="s-port" type="number" value="${s.port}">
    <label><input type="checkbox" id="s-remote" style="width:auto" ${s.remote_access ? "checked" : ""}> Доступ из сети (для Tailscale) — после смены перезапусти приложение</label>
    <label><input type="checkbox" id="s-auto" style="width:auto" ${s.autostart ? "checked" : ""}> Запускать вместе с Windows</label>
    <div class="row" style="margin-top:12px"><button class="btn primary" id="s-save">Сохранить</button></div></div>
  <div class="card"><h3>Пароль</h3><input type="password" id="pw-old" placeholder="Текущий"><input type="password" id="pw-new" placeholder="Новый" style="margin-top:8px">
    <div class="row" style="margin-top:10px"><button class="btn" id="pw-save">Сменить</button><button class="btn" id="logout">Выйти</button></div></div>`;
  $("#s-mode").value = s.render_window.mode;
  const upload = async (url, file) => { const fd = new FormData(); fd.append("file", file); const r = await fetch(url, { method: "POST", body: fd }); const j = await r.json(); if (!r.ok) throw new Error(j.detail || "ошибка"); };
  $("#cs-file").onchange = (e) => act(() => upload("/api/youtube/client_secret", e.target.files[0]), "client_secret загружен").then(settings);
  $("#tpl-file").onchange = (e) => act(() => upload("/api/template", e.target.files[0]), "Шаблон загружен").then(settings);
  $("#yt-auth").onclick = () => act(() => api("/api/youtube/authorize", { method: "POST" }), "Заверши вход в окне Google на ПК");
  if ($("#yt-off")) $("#yt-off").onclick = () => act(() => api("/api/youtube/disconnect", { method: "POST" }), "Отключено").then(settings);
  $("#s-save").onclick = () => act(async () => {
    const r = await api("/api/settings", { method: "POST", json: {
      youtube_playlist_id: $("#s-playlist").value.trim(), comfy_url: $("#s-url").value.trim(), comfy_root: $("#s-root").value.trim(),
      comfy_start_bat: $("#s-bat").value.trim(), comfy_hidden: $("#s-hidden").checked, sec_per_video_sec: parseFloat($("#s-speed").value) || 27, workspace: $("#s-ws").value.trim(),
      port: parseInt($("#s-port").value) || 8765, remote_access: $("#s-remote").checked, autostart: $("#s-auto").checked,
      render_window: { mode: $("#s-mode").value, start: $("#s-start").value.trim(), end: $("#s-end").value.trim() } } });
    if (r.restart_needed) toast("Сохранено. Перезапусти приложение (трей → Выход, потом снова запусти)");
  }, "Сохранено");
  $("#pw-save").onclick = () => act(() => api("/api/password", { method: "POST", json: { old: $("#pw-old").value, new: $("#pw-new").value } }), "Пароль сменён");
  $("#logout").onclick = () => act(() => api("/api/logout", { method: "POST" })).then(showAuth);
}

// ---------- старт ----------
let timer = null;
async function start() {
  const a = await fetch("/api/auth").then((r) => r.json());
  $("#ver").textContent = "v" + a.version;
  if (!a.ok) return showAuth();
  $("#auth").classList.add("hidden"); $("#main").classList.remove("hidden");
  await refresh();
  clearInterval(timer);
  timer = setInterval(() => { if (!document.hidden && !["settings", "stats"].includes(tab)) refresh(); }, 5000);
}
start();
