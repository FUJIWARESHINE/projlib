/* 项目库统计程序 · 外壳 / 路由 / 通用工具 */
"use strict";

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

const state = {
  view: "dashboard",
  types: [],
  dash: null,
  me: null,                 // 当前登录用户
  browse: { ptype: "", search: "", page: 1, page_size: 50, data: null, loading: false,
            platform: "", status: "", order: "asc", sort: "code", group: "type" },
  import: { preview: null, path: "", busy: false },
  month: { mid: 0, detail: null, list: [] },
  notif: { items: [], unread: 0, popups: [], audits: [], canAudit: false,
           open: false, bannerOpen: false, timer: 0,
           scroll: null,      // 上次看到的滚动位置（{top, anchor, offset}），见 notifScroll 相关函数
           scrollLock: false, // 程序化恢复滚动时先锁一下，别把记住的位置覆盖成 0
           scrollT: 0 },
};

/* 项目类型：与后端 db.TYPES 一一对应（新增类型时两边同步加）。
   MONTH_TYPES 是「月末填报」的类型列顺序，短标签用在这里。 */
const TYPE_CLASS = { real: "t-real", urgent: "t-urgent", stock: "t-stock", repair: "t-repair",
                     consumer: "t-consumer" };
const TYPE_PILL = { real: "real", urgent: "urgent", stock: "stock", repair: "repair",
                    consumer: "consumer" };
const TYPE_LABEL = { real: "真实", urgent: "加急", stock: "库存", repair: "返修",
                     consumer: "C端" };
const MONTH_TYPES = [["real", "真实"], ["urgent", "加急"], ["stock", "库存"],
                     ["repair", "返修"], ["consumer", "C端"]];
const PLATFORM_LABEL = { cell: "细胞", mol: "分子", path: "病理", animal: "动物",
                          ops: "运营", design: "设计" };

/* ------------------------------------------------ 本地偏好（每台浏览器各自记住） */
function savePref(key, val) {
  try { localStorage.setItem("projlib." + key, String(val)); } catch (e) {}
}
function loadPref(key, def) {
  try {
    const v = localStorage.getItem("projlib." + key);
    return v === null ? def : v;
  } catch (e) { return def; }
}
// 项目库排序偏好：进页面时读取（sort = 排序依据，order = 方向，group = 是否按类型分组）
state.browse.order = loadPref("browse_order", "asc");
state.browse.sort = loadPref("browse_sort", "code");
state.browse.group = loadPref("browse_group", "type");

/* ------------------------------------------------ 主题（明亮 / 暗黑）
   默认明亮；用户手动切过就记在 localStorage["projlib.theme"]。
   首屏的主题由 index.html 里的小脚本提前写好 data-theme，避免闪白。 */
function currentTheme() {
  return document.documentElement.getAttribute("data-theme") === "dark" ? "dark" : "light";
}
function applyTheme(t) {
  const next = t === "dark" ? "dark" : "light";
  document.documentElement.setAttribute("data-theme", next);
  const btn = $("#themeBtn");
  if (btn) btn.setAttribute("title", next === "dark" ? "切换到明亮主题" : "切换到暗黑主题");
}
function toggleTheme() {
  const next = currentTheme() === "dark" ? "light" : "dark";
  savePref("theme", next);
  const reduced = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  // Chromium 支持 View Transitions：整页做一次淡入揭示，接近 iOS 换外观的手感
  if (typeof document.startViewTransition === "function" && !reduced) {
    document.startViewTransition(() => applyTheme(next));
  } else {
    applyTheme(next);
  }
}
function bindTheme() {
  applyTheme(currentTheme());
  const btn = $("#themeBtn");
  if (btn && !btn.dataset.themeBound) {
    btn.dataset.themeBound = "1";
    btn.addEventListener("click", toggleTheme);
  }
}

/* ------------------------------------------------ 脱敏展示 */
/* 界面上不直接暴露用户本机的源文件名，改为「主名…扩展名」的模糊形式。
   "A-加急-返修-库存 信息更新.xlsx" -> "A-加急-返修-库存 信息更新…xlsx"
   前缀取原文件名首段（空格/横线前），过长再截断到 6 字。 */
function maskFile(name) {
  if (!name) return "—";
  const base = String(name).split(/[\\/]/).pop() || String(name);
  const dot = base.lastIndexOf(".");
  const ext = dot > 0 ? base.slice(dot + 1) : "";
  let stem = dot > 0 ? base.slice(0, dot) : base;
  const head = (stem.split(/[\s\-_]+/)[0] || stem).slice(0, 6);
  const tail = ext ? "…" + ext : "…";
  return head + tail;
}

/* ------------------------------------------------ 权限 */
function isAdmin() { return !!state.me && state.me.role === "admin"; }

/* 账号人名口径（与后端 db.person_label 一致）：
   通知 / 审核记录里显示的是**姓名**；账号没单独填姓名时写成「账号 xxx」，
   不把登录名当人名显示。 */
function personLabel(u) {
  u = u || {};
  const name = String(u.display_name || "").trim();
  const uname = String(u.username || "").trim();
  if (name && name !== uname) return name;
  return uname ? `账号 ${uname}` : "审核员";
}
// 该账号是否「没单独填姓名」（空 / 与登录名相同，存储层会把姓名兜底成登录名）
function noNameOf(u) {
  u = u || {};
  const name = String(u.display_name || "").trim();
  const uname = String(u.username || "").trim();
  return !name || name === uname;
}
/* 当前账号的岗位列表。2026-12-10 起一个账号可以同时在多个平台下
   （后端 users.platform 存 "cell,mol"），老单值数据也吃得下。 */
function myPlatforms() {
  const me = state.me || {};
  if (Array.isArray(me.platforms)) return me.platforms;
  return String(me.platform || "").split(",").map((s) => s.trim()).filter(Boolean);
}
/* 兼容老代码：需要单个平台时取第一个 */
function myPlatform() { return myPlatforms()[0] || ""; }
function isReadonly() { return !isAdmin() && !!(state.me && state.me.readonly); }
/* 能否「新增项目」：管理员恒可；普通账户要看管理员有没有在用户管理里开权限。 */
function canAddProject() {
  return isAdmin() || !!(state.me && state.me.can_add_project);
}
function canEditPlatform(p) {
  if (isAdmin()) return true;
  if (isReadonly()) return false;
  return myPlatforms().includes(p);
}

/* ------------------------------------------------ HTTP */
async function api(path, { method = "GET", body = null } = {}) {
  const opt = { method, headers: {} };
  if (body !== null) {
    opt.headers["Content-Type"] = "application/json";
    opt.body = JSON.stringify(body);
  }
  const res = await fetch(path, opt);
  let data;
  try {
    data = await res.json();
  } catch (e) {
    throw new Error("服务器暂时无响应，请稍后重试");
  }
  if (res.status === 401) {
    location.href = "/login.html";
    throw new Error("登录已过期，请重新登录");
  }
  if (!data.ok) throw new Error(data.error || "操作失败");
  return data;
}


function esc(s) {
  return String(s == null ? "" : s)
    .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;").replace(/'/g, "&#39;");
}

function money(v) {
  const n = Number(v || 0);
  if (!n) return "—";
  return "¥" + n.toLocaleString("zh-CN", { minimumFractionDigits: 0, maximumFractionDigits: 2 });
}

/* 搜索框一键清空：有内容时显示 × 按钮，点击清空并派发 input 事件（让原有搜索逻辑刷新）；
   有内容时按 Esc 也直接清空（只在非空时拦截，空框的 Esc 仍按原逻辑走）。 */
function bindSearchClear(input, btn) {
  if (!input || !btn) return;
  const sync = () => { btn.hidden = !input.value; };
  const clear = (ev) => {
    if (!input.value) return;
    input.value = "";
    input.dispatchEvent(new Event("input", { bubbles: true }));
    if (ev) { ev.preventDefault(); ev.stopPropagation(); }
    sync();
    input.focus();
  };
  input.addEventListener("input", sync);
  input.addEventListener("keydown", (e) => { if (e.key === "Escape" && input.value) clear(e); });
  btn.addEventListener("mousedown", (e) => e.preventDefault());  // 点按钮时不让输入框失焦
  btn.addEventListener("click", (e) => { e.preventDefault(); clear(e); });
  sync();
}

/* ------------------------------------------------ 自定义下拉框（统一液态玻璃风格）
   原生 <select> 继续留在 DOM 里当「值与 change 事件来源」：外部 `$("#id").value`、
   改 `.value`、监听 change、改 innerHTML 选项全部照旧；外面套一层可见按钮，
   展开菜单挂在 body 上（position:fixed，避免被弹窗/表格裁切）。
   MutationObserver 自动接管页面里新出现/重绘出来的 select.select 与 select.st-inline。 */
let _cselOpen = null;
let _cselSeq = 0;

function _cselStateClasses() {
  return ["st-inline-empty", "st-inline-done", "st-inline-undone", "st-inline-none"];
}

function enhanceSelect(sel) {
  if (!sel || sel.dataset.cselReady === "1") return;
  sel.dataset.cselReady = "1";
  const inline = sel.classList.contains("st-inline");
  const wrap = document.createElement("div");
  wrap.className = "csel" + (inline ? " csel-inline" : "");
  const inlineW = sel.style.width;             // 工具栏的 width:150px 等挪到外层
  if (inlineW) { wrap.style.width = inlineW; sel.style.width = ""; }
  sel.parentNode.insertBefore(wrap, sel);
  wrap.appendChild(sel);
  sel.classList.add("csel-native");
  sel.tabIndex = -1;

  const btn = document.createElement("button");
  btn.type = "button";
  btn.className = "csel-btn";
  btn.setAttribute("aria-haspopup", "listbox");
  btn.setAttribute("aria-expanded", "false");
  btn.innerHTML = '<span class="csel-label"></span>'
    + '<svg class="csel-arrow" width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor"'
    + ' stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
    + '<path d="M6 9l6 6 6-6"/></svg>';
  const label = btn.querySelector(".csel-label");
  wrap.appendChild(btn);

  const sync = () => {
    const opt = sel.options[sel.selectedIndex];
    label.textContent = opt ? String(opt.textContent || "").trim() : "";
    btn.disabled = !!sel.disabled;
    const tip = sel.getAttribute("title") || "";
    if (tip) btn.title = tip; else btn.removeAttribute("title");
    if (inline) {
      _cselStateClasses().forEach((c) => wrap.classList.toggle(c, sel.classList.contains(c)));
    }
  };

  // 代码里直接 `sel.value = "x"` 时立刻同步按钮文字（不等 MutationObserver）
  try {
    const desc = Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, "value");
    Object.defineProperty(sel, "value", {
      configurable: true,
      enumerable: false,
      get() { return desc.get.call(this); },
      set(v) { desc.set.call(this, v); sync(); },
    });
  } catch (e) { /* 老内核不支持实例级覆盖时，仍有 MutationObserver 兜底 */ }

  // 选项 innerHTML 重写、appendChild 选项、disabled / 状态类变化都要同步
  const mo = new MutationObserver(() => {
    sync();
    if (_cselOpen && _cselOpen.sel === sel) rebuildCselMenu(_cselOpen);
  });
  mo.observe(sel, {
    childList: true, subtree: true, characterData: true,
    attributes: true, attributeFilter: ["disabled", "class", "title"],
  });

  btn.addEventListener("click", (e) => {
    e.preventDefault();
    if (btn.disabled) return;
    if (_cselOpen && _cselOpen.sel === sel) _cselClose(false);
    else _cselOpenFor(sel, btn, wrap);
  });
  btn.addEventListener("keydown", (e) => {
    if (btn.disabled) return;
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault();
      if (!_cselOpen || _cselOpen.sel !== sel) _cselOpenFor(sel, btn, wrap);
    }
  });
  sync();
}

function _cselOpenFor(sel, btn, wrap) {
  if (_cselOpen) _cselClose(false);
  if (btn.disabled) return;
  const menu = document.createElement("div");
  menu.className = "csel-menu";
  menu.id = "cselMenu" + (++_cselSeq);
  menu.setAttribute("role", "listbox");
  menu.tabIndex = -1;
  menu.hidden = true;
  document.body.appendChild(menu);
  const state = { sel, btn, wrap, menu, active: -1, items: [] };
  _cselOpen = state;
  btn.classList.add("open");
  btn.setAttribute("aria-expanded", "true");
  rebuildCselMenu(state);
  menu.hidden = false;
  positionCselMenu(state);
  const selIdx = state.items.findIndex((it) => it.selected);
  _cselSetActive(state, selIdx >= 0 ? selIdx : 0, true);
  if (document.activeElement !== menu) menu.focus({ preventScroll: true });
  document.addEventListener("pointerdown", _cselOutside, true);
  window.addEventListener("scroll", _cselReposition, true);
  window.addEventListener("resize", _cselReposition);
}

function rebuildCselMenu(state) {
  const { sel, menu } = state;
  menu.innerHTML = "";
  state.items = [];
  state.active = -1;
  const opts = Array.from(sel.options).filter((o) => !o.hidden && o.style.display !== "none");
  opts.forEach((opt, i) => {
    const it = document.createElement("button");
    it.type = "button";
    it.className = "csel-opt" + (opt.selected ? " on" : "");
    it.disabled = !!opt.disabled;
    it.setAttribute("role", "option");
    it.setAttribute("aria-selected", opt.selected ? "true" : "false");
    it.dataset.idx = String(i);
    it.innerHTML = `<span class="csel-opt-t">${esc(String(opt.textContent || "").trim())}</span>`
      + '<svg class="csel-check" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor"'
      + ' stroke-width="2.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
      + '<path d="M20 6L9 17l-5-5"/></svg>';
    it.addEventListener("pointermove", () => { if (!it.disabled) _cselSetActive(state, i, false); });
    it.addEventListener("click", (e) => { e.preventDefault(); _cselPick(state, opt); });
    menu.appendChild(it);
    state.items.push({ el: it, opt, selected: !!opt.selected });
  });
  menu.onkeydown = (e) => _cselKey(state, e);
  if (state.items.length) {
    const selIdx = state.items.findIndex((it) => it.selected);
    _cselSetActive(state, selIdx >= 0 ? selIdx : 0, true);
  }
}

function _cselSetActive(state, idx, scroll) {
  const items = state.items;
  if (!items.length) return;
  const n = items.length;
  idx = ((idx % n) + n) % n;
  let guard = 0;
  while (items[idx].opt.disabled && guard < n) { idx = (idx + 1) % n; guard++; }
  if (items[idx].opt.disabled) return;
  items.forEach((it, i) => it.el.classList.toggle("active", i === idx));
  state.active = idx;
  if (scroll) {
    const el = items[idx].el, m = state.menu;
    const top = el.offsetTop, bottom = top + el.offsetHeight;
    if (top < m.scrollTop) m.scrollTop = top;
    else if (bottom > m.scrollTop + m.clientHeight) m.scrollTop = bottom - m.clientHeight;
  }
}

function _cselKey(state, e) {
  const k = e.key;
  if (k === "Escape" || k === "Tab") {
    e.preventDefault();
    e.stopPropagation();
    _cselClose(true);
    return;
  }
  if (!state.items.length) return;
  if (k === "ArrowDown") { e.preventDefault(); e.stopPropagation(); _cselSetActive(state, state.active + 1, true); }
  else if (k === "ArrowUp") { e.preventDefault(); e.stopPropagation(); _cselSetActive(state, state.active - 1, true); }
  else if (k === "Home") { e.preventDefault(); e.stopPropagation(); _cselSetActive(state, 0, true); }
  else if (k === "End") { e.preventDefault(); e.stopPropagation(); _cselSetActive(state, state.items.length - 1, true); }
  else if (k === "Enter" || k === " ") {
    e.preventDefault();
    e.stopPropagation();
    const it = state.items[state.active];
    if (it && !it.opt.disabled) _cselPick(state, it.opt);
  }
}

function _cselPick(state, opt) {
  const { sel, btn } = state;
  const changed = sel.value !== opt.value;
  _cselClose(false);
  if (changed) {
    sel.value = opt.value;                       // 实例 setter 会同步按钮文字
    sel.dispatchEvent(new Event("change", { bubbles: true }));
  }
  if (btn.isConnected) btn.focus({ preventScroll: true });
}

function _cselClose(restoreFocus) {
  const st = _cselOpen;
  if (!st) return;
  _cselOpen = null;
  st.menu.hidden = true;
  st.menu.remove();
  st.btn.classList.remove("open");
  st.btn.setAttribute("aria-expanded", "false");
  document.removeEventListener("pointerdown", _cselOutside, true);
  window.removeEventListener("scroll", _cselReposition, true);
  window.removeEventListener("resize", _cselReposition);
  if (restoreFocus && st.btn.isConnected) st.btn.focus({ preventScroll: true });
}

function _cselOutside(e) {
  const st = _cselOpen;
  if (!st) return;
  if (st.menu.contains(e.target) || st.btn.contains(e.target)) return;
  _cselClose(false);
}

function positionCselMenu(state) {
  const { btn, menu } = state;
  if (!btn.isConnected) { _cselClose(false); return; }
  const r = btn.getBoundingClientRect();
  menu.style.minWidth = Math.round(Math.max(120, r.width)) + "px";
  const mw = menu.offsetWidth, mh = menu.offsetHeight;
  let left = r.left;
  if (left + mw > window.innerWidth - 8) left = window.innerWidth - 8 - mw;
  if (left < 8) left = 8;
  const gap = 6;
  let top = r.bottom + gap;
  let up = false;
  if (top + mh > window.innerHeight - 8) {
    if (r.top - gap - mh >= 8) { top = r.top - gap - mh; up = true; }
    else top = Math.max(8, window.innerHeight - 8 - mh);
  }
  menu.classList.toggle("up", up);
  menu.style.left = Math.round(left) + "px";
  menu.style.top = Math.round(top) + "px";
}

function _cselReposition(e) {
  const st = _cselOpen;
  if (!st) return;
  if (e && e.type === "scroll" && st.menu.contains(e.target)) return;  // 菜单内部滚动不重定位
  if (!st.btn.isConnected) { _cselClose(false); return; }
  positionCselMenu(st);
}

const _CSEL_QUERY = "select.select, select.st-inline";
function enhanceSelectsIn(root) {
  if (!root || root.nodeType !== 1) return;
  if (root.matches && root.matches(_CSEL_QUERY)) enhanceSelect(root);
  if (root.querySelectorAll) root.querySelectorAll(_CSEL_QUERY).forEach(enhanceSelect);
}

function initSelectEnhancer() {
  if (initSelectEnhancer.done) return;
  initSelectEnhancer.done = true;
  enhanceSelectsIn(document.body);
  const obs = new MutationObserver((muts) => {
    for (const m of muts) {
      if (m.type === "childList") {
        m.addedNodes.forEach((n) => { if (n.nodeType === 1) enhanceSelectsIn(n); });
      }
    }
    if (_cselOpen && !_cselOpen.btn.isConnected) _cselClose(false);
  });
  obs.observe(document.body, { childList: true, subtree: true });
}

/* ------------------------------------------------ Toast */
/* 复制到剪贴板：优先用 Clipboard API，失败回退 execCommand（老内核 / 非安全上下文也能用） */
function copyText(text) {
  const s = String(text == null ? "" : text);
  if (!s) return Promise.reject(new Error("没有可复制的内容"));
  const fallback = () => new Promise((resolve, reject) => {
    const ta = document.createElement("textarea");
    ta.value = s;
    ta.setAttribute("readonly", "");
    ta.style.cssText = "position:fixed;top:-1000px;left:-1000px;opacity:0";
    document.body.appendChild(ta);
    ta.select();
    ta.setSelectionRange(0, s.length);
    let done = false;
    try { done = document.execCommand("copy"); } catch (e) { done = false; }
    ta.remove();
    done ? resolve(true) : reject(new Error("浏览器不允许复制，请手动选中复制"));
  });
  if (navigator.clipboard && window.isSecureContext) {
    return navigator.clipboard.writeText(s).catch(fallback);
  }
  return fallback();
}

function toast(msg, kind = "success", ms = 2600) {
  const wrap = $("#toastWrap");
  const el = document.createElement("div");
  el.className = "toast " + kind;
  const icon = kind === "error" ? "⚠️" : kind === "warn" ? "⚠️"
    : kind === "info" ? "📁" : "✅";
  el.innerHTML = `<span>${icon}</span><span style="word-break:break-all">${esc(msg)}</span>`;
  wrap.appendChild(el);
  setTimeout(() => {
    el.style.transition = "opacity .22s ease, transform .22s ease";
    el.style.opacity = "0";
    el.style.transform = "translateY(-10px)";
    setTimeout(() => el.remove(), 240);
  }, ms);
}

/* ------------------------------------------------ Modal */
let _modalCloseCb = null;
function openModal({ title, body, footer, wide = false, onMount, onClose }) {
  const root = $("#modalRoot");
  root.innerHTML = `
    <div class="mask">
      <div class="modal${wide ? " wide" : ""}">
        <div class="modal-head">
          <h3>${esc(title)}</h3>
          <button class="modal-close" data-close>
            <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M18 6L6 18M6 6l12 12"/></svg>
          </button>
        </div>
        <div class="modal-body">${body}</div>
        ${footer ? `<div class="modal-foot">${footer}</div>` : ""}
      </div>
    </div>`;
  const mask = $(".mask", root);
  mask.addEventListener("click", (e) => { if (e.target === mask) closeModal(); });
  $$("[data-close]", root).forEach((b) => b.addEventListener("click", closeModal));
  _modalCloseCb = typeof onClose === "function" ? onClose : null;
  if (onMount) onMount(root);
  document.addEventListener("keydown", escClose);
}
function escClose(e) { if (e.key === "Escape") closeModal(); }
function closeModal() {
  $("#modalRoot").innerHTML = "";
  document.removeEventListener("keydown", escClose);
  const cb = _modalCloseCb;      // 关闭钩子：用于「用户取消」时回调（如导出目标选择）
  _modalCloseCb = null;
  if (cb) cb();
}

/* 轻量提醒弹窗，**可以叠在已有弹窗之上**（openModal 会清空 #modalRoot，
   所以这里直接挂 body，并用 capture 阶段拦掉 Esc，免得连带把底下的弹窗关掉、
   把用户刚填的内容弄丢）。关闭后 resolve，方便调用方 await。 */
function alertDialog(title, bodyHtml, okText = "知道了") {
  return new Promise((resolve) => {
    const wrap = document.createElement("div");
    wrap.className = "mask mask-stack";
    wrap.innerHTML = `
      <div class="modal" style="width:460px">
        <div class="modal-head">
          <h3>${esc(title)}</h3>
          <button class="modal-close" data-ok>
            <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M18 6L6 18M6 6l12 12"/></svg>
          </button>
        </div>
        <div class="modal-body">${bodyHtml}</div>
        <div class="modal-foot"><button class="btn btn-primary" data-ok>${esc(okText)}</button></div>
      </div>`;
    document.body.appendChild(wrap);
    let closed = false;
    const done = () => {
      if (closed) return;
      closed = true;
      wrap.remove();
      document.removeEventListener("keydown", onKey, true);
      resolve();
    };
    const onKey = (e) => {
      if (e.key !== "Escape" && e.key !== "Enter") return;
      // 光标还在文本框里时，回车留给换行，不抢
      const tag = (document.activeElement || {}).tagName || "";
      if (e.key === "Enter" && (tag === "TEXTAREA" || tag === "INPUT")) return;
      e.preventDefault();
      e.stopPropagation();      // capture 阶段掐断，别让底层弹窗的 Esc 也跟着触发
      done();
    };
    wrap.addEventListener("click", (e) => {
      if (e.target === wrap || e.target.closest("[data-ok]")) done();
    });
    document.addEventListener("keydown", onKey, true);
    const okBtn = wrap.querySelector(".modal-foot [data-ok]");
    if (okBtn) okBtn.focus();
  });
}

/* ================================================ 消息中心（站内通知）
   数据来自 /api/notifications。通知按**角色**广播（普通账户一套 / 管理员一套），
   已读状态按**用户**存 —— 谁看过互不影响，看过之后就不再弹横幅。
     · 项目入库（普通账户收）：真实/加急/返修 → 登录弹「流光横幅」；库存只进消息中心。
     · 项目全部平台完成：**不再自动发任何通知**（2026-11-06 调整）——
       最后一个打勾的人在弹窗里点「提交审核通知」之后才继续下面的流程。
     · 已提交审核（提交时发）：审核员收「待审核」（弹横幅，未点「审核完成」前一直算未读）；
       管理员收一条「已提交审核」的纯告知，只进消息中心。
     · 审核完成（只发管理员）：审核员复核完才发，管理员点「复审通过」后才收掉。
     platform_done 仅用于展示历史数据。 */
const NOTIF_ICON = { project_in: "📦", platform_done: "✅", project_done: "🏁",
                     audit_request: "🔎", audit_done: "🛡️", broadcast: "📢" };
const NOTIF_TAG = { project_in: "项目入库", platform_done: "平台完成", project_done: "项目结项",
                    audit_request: "待审核", audit_done: "审核完成", broadcast: "全服通告" };

function notifTime(s) {
  const t = String(s || "");
  const m = t.match(/^\d{4}-(\d{2}-\d{2})[ T](\d{2}:\d{2})/);   // 2026-10-14 09:12:33
  return m ? `${m[1]} ${m[2]}` : (t || "");
}

/* 消息里的项目类型标签（真实 / 加急 / 库存 / 返修），横幅与消息中心都用它，
   让人一眼看出这条通知说的是哪一类项目。 */
function notifTypePill(ptype) {
  if (!ptype) return "";
  const label = TYPE_LABEL[ptype] || ptype;
  return `<span class="pill ${TYPE_PILL[ptype] || ""}">${esc(label)}</span>`;
}

async function loadNotifications({ popup = true, silent = true } = {}) {
  let r;
  try {
    r = await api("/api/notifications");
  } catch (e) {
    if (!silent) toast(e.message, "error");
    return;
  }
  const d = r.data || {};
  state.notif.items = d.items || [];
  state.notif.unread = d.unread || 0;
  state.notif.popups = d.popups || [];
  // 管理员的后端 can_audit 恒为 0（他不需要「审核员」身份），但复审是他的活：
  // 只要后端给了待办清单，或本身是管理员，这个工作台就要显示出来。
  state.notif.audits = d.audits || [];
  state.notif.canAudit = !!(d.can_audit || isAdmin() || state.notif.audits.length);
  renderNotifBadge();
  if (state.notif.open) renderNotifPanel();
  if (popup && state.notif.popups.length) showNotifBanner(state.notif.popups);
}

function renderNotifBadge() {
  const b = $("#notifBadge");
  const bell = $("#notifBell");
  if (!b) return;
  const n = state.notif.unread || 0;
  if (n > 0) { b.hidden = false; b.textContent = n > 99 ? "99+" : String(n); }
  else { b.hidden = true; b.textContent = "0"; }
  b.title = n > 0
    ? (state.notif.canAudit
        ? (isAdmin() ? `${n} 条未读（含待复审）` : `${n} 条未读（含待审核）`)
        : `${n} 条未读`)
    : "";
  if (bell) bell.classList.toggle("has-unread", n > 0);
}

function notifItemHtml(n) {
  const tag = NOTIF_TAG[n.category] || "";
  const icon = NOTIF_ICON[n.category] || "🔔";
  const isAudit = n.category === "audit_request";   // 发给审核员：请审核
  const isReview = n.category === "audit_done";     // 发给管理员：请复审
  // sticky = 待审核项目的「请审核」提醒：点过、点过「全部已读」、清空过都不算数，
  //   这条永远按未读渲染（右侧红点不灭）、右上角角标也一直计数，
  //   只有点了「审核完成」才取消 —— 消息多的时候不至于漏掉待审核项目。
  const unread = !n.read || !!n.sticky;
  // 同一项目可能有多轮提醒：旧的那轮已被新一轮替代，别再给按钮
  let act = "";
  if (isAudit) {
    act = n.superseded
      ? `<div class="ni-act"><span class="ni-done">↩︎ 已被新一轮提醒替代</span></div>`
      : n.audit_pending
        ? `<div class="ni-act"><button class="btn btn-green btn-sm" data-audit="${n.audit_id}">审核完成</button>
             <span class="ni-hint">确认无误后点「审核完成」</span></div>`
        : n.audit_need_confirm
          ? `<div class="ni-act"><span class="ni-done">✅ 已复核${n.audit_auditor ? "（" + esc(n.audit_auditor) + "）" : ""}，等管理员复审</span></div>`
          : n.audit_status === "draft"
            ? `<div class="ni-act"><span class="ni-done">↩︎ 内容已变更，待重新提交审核</span></div>`
            : `<div class="ni-act"><span class="ni-done">✅ 已审核${n.audit_auditor ? "（" + esc(n.audit_auditor) + "）" : ""}</span></div>`;
  } else if (isReview) {
    // 「某某某已审核完成，请复审」：以前这句话没有任何落点，现在挂在审核单的
    // audited 状态上 —— 管理员在这儿就能点「复审通过」，单子才算走完。
    act = n.superseded
      ? `<div class="ni-act"><span class="ni-done">↩︎ 已被新一轮提醒替代</span></div>`
      : n.audit_need_confirm
        ? (isAdmin()
            ? `<div class="ni-act"><button class="btn btn-primary btn-sm" data-review="${n.audit_id}">复审通过</button>
                 <span class="ni-hint">确认无误后点「复审通过」</span></div>`
            : `<div class="ni-act"><span class="ni-done">⏳ 已复核，等管理员复审</span></div>`)
        : n.audit_pending
          ? `<div class="ni-act"><span class="ni-done">↩︎ 内容已变更，待重新审核</span></div>`
          : n.audit_status === "draft"
            ? `<div class="ni-act"><span class="ni-done">↩︎ 内容已变更，待重新提交审核</span></div>`
            : n.audit_status === "void"
              ? `<div class="ni-act"><span class="ni-done">↩︎ 项目已退回未完成，审核已取消</span></div>`
              : n.audit_status === "done"
                ? `<div class="ni-act"><span class="ni-done">✅ 已复审${n.audit_confirmer ? "（" + esc(n.audit_confirmer) + "）" : ""}</span></div>`
                : "";
  }
  // 全服通告：标出这条是发给哪些平台的（全体成员 / 细胞、分子）
  const aud = n.category === "broadcast"
    ? `<span class="ni-plat">接收：${esc(n.target_platform_label || "全体成员")}</span>` : "";
  return `<div class="notif-item${unread ? " unread" : ""}${n.sticky ? " sticky" : ""}" data-nid="${n.id}"
      ${n.code ? `data-code="${esc(n.code)}"` : ""}
      title="${n.code ? "点击到项目库查看该项目" : ""}">
    <span class="ni-icon">${icon}</span>
    <div class="ni-main">
      <div class="ni-title">${notifTypePill(n.ptype)}${esc(n.title)}</div>
      ${n.body ? `<div class="ni-body">${esc(n.body)}</div>` : ""}
      <div class="ni-meta">${tag ? `<span class="ni-tag">${esc(tag)}</span>` : ""}${n.sticky ? '<span class="ni-tag ni-lock">待办</span>' : ""}${aud}<span>${esc(notifTime(n.created_at))}</span></div>
      ${act}
    </div>
    ${unread ? '<span class="ni-dot"></span>' : ''}
  </div>`;
}

/* 「待我处理」区块：审核 / 复审的工作台。比通知更可靠 —— 只要审核单还没走完就在这儿。
   审核员看到的是待他复核（pending）；管理员**只看待复审**（audited）——
   结项那一刻他已经在消息里收到「XX项目已结项，请处理」，这里再列一遍就重复了。 */
function notifAuditHtml() {
  const list = state.notif.audits || [];
  if (!state.notif.canAudit || !list.length) return "";
  const shown = list.slice(0, 8);
  const admin = isAdmin();
  return `
    <div class="notif-audit">
      <div class="na-head">${admin ? "待我复审" : "待我审核"} <span class="np-pill">${list.length} 个</span></div>
      ${shown.map((a) => {
        const need = a.status === "audited";
        return `
        <div class="na-item">
          <div class="na-main">
            <div class="na-title">${notifTypePill(a.ptype)}${esc(a.code)} 项目${need ? "已复核，待复审" : "已结项，待审核"}</div>
            <div class="na-sub">${esc(a.name) || "—"}${need ? ` · 复核人 ${esc(a.auditor_name) || "—"}` : ""}</div>
          </div>
          ${need
            ? `<button class="btn btn-primary btn-sm" data-review="${a.id}">复审通过</button>`
            : `<button class="btn btn-green btn-sm" data-audit="${a.id}">审核完成</button>`}
        </div>`;
      }).join("")}
      ${list.length > shown.length ? `<div class="na-more">还有 ${list.length - shown.length} 个…</div>` : ""}
    </div>`;
}

/* -------------------------------- 消息中心的「看到哪儿了」
   面板每次刷新（45 秒轮询、切回窗口、标已读、审核完成…）都会重建 innerHTML，
   一重建 .notif-list 的滚动位置就归零 —— 表现为「滚下去看了几条，点一下别处再回来，
   又被刷回最上边」。这里把滚动位置记住：
     · 按账号存 localStorage（刷新页面、关掉再打开都回到上次的位置）；
     · 除了绝对偏移，还记「最上面那条消息的 id + 它离列表顶部多远」，
       这样轮询到新消息插到列表最上方时，仍然钉在原来那条，不会被顶下去。 */
function notifScrollKey() {
  const uid = (state.me && state.me.id != null) ? state.me.id : "anon";
  return "notif_scroll." + uid;
}
function readNotifScroll() {
  let v = {};
  try { v = JSON.parse(loadPref(notifScrollKey(), "{}")) || {}; } catch (e) { v = {}; }
  return {
    top: Math.max(0, Number(v.top) || 0),
    anchor: v.anchor == null ? null : String(v.anchor),
    offset: Number(v.offset) || 0,
  };
}
function writeNotifScroll(pos) {
  state.notif.scroll = pos;
  savePref(notifScrollKey(), JSON.stringify(pos));
}
/* 记下当前滚动位置：第一条（哪怕只露出一点）可见消息 + 它相对列表顶部的位置 */
function captureNotifScroll(list) {
  if (!list || !list.isConnected) return;
  const top = list.scrollTop;
  const lr = list.getBoundingClientRect();
  const first = $$(".notif-item", list).find((el) => el.getBoundingClientRect().bottom > lr.top + 1);
  writeNotifScroll(first
    ? { top, anchor: first.dataset.nid || null,
        offset: Math.round(first.getBoundingClientRect().top - lr.top) }
    : { top, anchor: null, offset: 0 });
}
/* 重建面板后把滚动位置还原回去（两次 rAF：等布局 / 字体度量稳定后再校一次） */
function restoreNotifScroll(list) {
  if (!list) return;
  // 列表被清空了就重置记忆，免得以后新消息进来还按老偏移定位
  if (!$$(".notif-item", list).length) {
    writeNotifScroll({ top: 0, anchor: null, offset: 0 });
    return;
  }
  const pos = state.notif.scroll || { top: 0, anchor: null, offset: 0 };
  const apply = () => {
    if (!list.isConnected) return;
    let want = pos.top;
    if (pos.anchor) {
      const el = list.querySelector(`.notif-item[data-nid="${pos.anchor}"]`);
      if (el) {
        const lr = list.getBoundingClientRect();
        want = el.getBoundingClientRect().top - lr.top + list.scrollTop - pos.offset;
      }
    }
    const max = Math.max(0, list.scrollHeight - list.clientHeight);
    list.scrollTop = Math.max(0, Math.min(Math.round(want), max));
  };
  state.notif.scrollLock = true;      // 还原过程中的 scroll 事件不算「用户滚动」
  apply();
  requestAnimationFrame(() => {
    apply();
    requestAnimationFrame(() => { state.notif.scrollLock = false; });
  });
}

function renderNotifPanel() {
  const root = $("#notifRoot");
  if (!root) return;
  if (!state.notif.scroll) state.notif.scroll = readNotifScroll();
  // 重建之前先把「看到哪儿了」存下来（关闭面板、轮询刷新都走这里）
  captureNotifScroll($(".notif-list", root));
  if (!state.notif.open) {
    // 只清面板，别把正在显示的横幅一起清掉
    const p = $("#notifPanel", root);
    if (p) p.remove();
    const m = $("[data-notif-mask]", root);
    if (m) m.remove();
    return;
  }
  const items = state.notif.items || [];
  root.innerHTML = `
    <div class="notif-mask" data-notif-mask></div>
    <div class="notif-panel" id="notifPanel">
      <div class="notif-head">
        <h4>消息中心${state.notif.unread ? ` <span class="np-pill">${state.notif.unread} 条未读</span>` : ""}</h4>
        <div class="np-acts">
          <button class="btn btn-ghost btn-sm" data-notif-allread${state.notif.unread ? "" : " disabled"}>全部已读</button>
          <button class="btn btn-ghost btn-sm" data-notif-clear${items.length ? "" : " disabled"}>清空</button>
          <button class="np-close" data-notif-close title="关闭">
            <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M18 6L6 18M6 6l12 12"/></svg>
          </button>
        </div>
      </div>
      <div class="notif-list">
        ${notifAuditHtml()}
        ${items.length ? items.map(notifItemHtml).join("")
          : '<div class="notif-empty">暂时没有消息</div>'}
      </div>
      <div class="notif-foot">${isAdmin()
        ? "待复审项目请点「复审通过」。发布全员提醒请用左侧「全服通告」。"
        : state.notif.canAudit
          ? "待审核项目请复核后点「审核完成」。"
          : "新增项目与全服通告会显示在这里。"}</div>
    </div>`;
  bindNotifPanel();
  // 重建完把滚动位置放回去，并持续记录用户滚动（节流写 localStorage）
  const list = $(".notif-list", root);
  restoreNotifScroll(list);
  if (list) {
    list.addEventListener("scroll", () => {
      if (state.notif.scrollLock) return;
      if (state.notif.scrollT) clearTimeout(state.notif.scrollT);
      state.notif.scrollT = setTimeout(() => {
        state.notif.scrollT = 0;
        captureNotifScroll(list);
      }, 150);
    }, { passive: true });
  }
}

/* 审核完成：复核无误 → 后端置 audited 并通知全体管理员「某某某已审核完成，请复审」。
   管理员自己点的话一步到位（后端 final=true），不用再自己复审一遍。 */
async function finishAudit(aid, btn) {
  if (!aid) return;
  const el = btn || null;
  if (el) el.disabled = true;
  let res;
  try {
    res = await api(`/api/audits/${aid}/done`, { method: "POST", body: {} });
  } catch (e) {
    if (el) el.disabled = false;
    return toast(e.message, "error");
  }
  toast((res.data && res.data.final)
    ? "已审核完成（管理员复审同步完成）"
    : "已审核完成，已通知管理员复审");
  await loadNotifications({ popup: false });
  if (state.notif.open) renderNotifPanel();
}

/* 复审通过（仅管理员）：audited → done，这才是「请复审」的落点。 */
async function confirmAudit(aid, btn) {
  if (!aid) return;
  const el = btn || null;
  if (el) el.disabled = true;
  try {
    await api(`/api/audits/${aid}/confirm`, { method: "POST", body: {} });
  } catch (e) {
    if (el) el.disabled = false;
    return toast(e.message, "error");
  }
  toast("已复审通过，该项目已完成审核");
  await loadNotifications({ popup: false });
  if (state.notif.open) renderNotifPanel();
}

function bindNotifPanel() {
  const root = $("#notifRoot");
  if (!root || !state.notif.open) return;
  const panel = $("#notifPanel", root);
  if (!panel) return;
  const close = () => { state.notif.open = false; renderNotifPanel(); };
  root.querySelectorAll("[data-notif-mask],[data-notif-close]").forEach((el) =>
    el.addEventListener("click", close));

  // 「审核完成」按钮：别让它冒泡触发外层的「点消息跳项目库」
  root.querySelectorAll("[data-audit]").forEach((el) => el.addEventListener("click", (ev) => {
    ev.stopPropagation();
    ev.preventDefault();
    finishAudit(Number(el.dataset.audit), el);
  }));
  // 「复审通过」（管理员）：同上，别冒泡
  root.querySelectorAll("[data-review]").forEach((el) => el.addEventListener("click", (ev) => {
    ev.stopPropagation();
    ev.preventDefault();
    confirmAudit(Number(el.dataset.review), el);
  }));

  const all = panel.querySelector("[data-notif-allread]");
  if (all) all.addEventListener("click", async () => {
    try { await api("/api/notifications/read", { method: "POST", body: { all: true } }); }
    catch (e) { return toast(e.message, "error"); }
    (state.notif.items || []).forEach((x) => { x.read = true; });
    const stickyLeft = (state.notif.items || []).filter((x) => x.sticky).length;
    state.notif.popups = [];
    await loadNotifications({ popup: false });   // 未读数以后端为准：待审核的仍算未读
    toast(stickyLeft
      ? `已全部标记为已读；还有 ${stickyLeft} 个待审核项目`
      : "已全部标记为已读");
  });

  // 清空：把「我」的消息列表整个清掉（按人隐藏，别人的消息中心不受影响）
  const clr = panel.querySelector("[data-notif-clear]");
  if (clr) clr.addEventListener("click", async () => {
    if (!(state.notif.items || []).length) return;
    if (!confirm("确定清空消息中心？\n\n只会清空你自己的消息，待审核项目仍会列出。")) return;
    clr.disabled = true;
    try {
      await api("/api/notifications/clear", { method: "POST", body: {} });
    } catch (e) {
      clr.disabled = false;
      return toast(e.message, "error");
    }
    state.notif.popups = [];
    await loadNotifications({ popup: false });
    const left = (state.notif.items || []).filter((x) => x.sticky).length;
    toast(left ? `消息已清空；${left} 个待审核项目仍会提醒`
               : "消息已清空");
  });

  panel.querySelectorAll(".notif-item").forEach((el) => el.addEventListener("click", async () => {
    const nid = Number(el.dataset.nid);
    const code = el.dataset.code || "";
    const item = (state.notif.items || []).find((x) => x.id === nid);
    if (item && !item.read) {
      try { await api("/api/notifications/read", { method: "POST", body: { ids: [nid] } }); }
      catch (e) { /* 标已读失败不影响跳转 */ }
      item.read = true;
      // 待审核的提醒是「粘住」的：标已读也照样算未读，别去减角标
      if (!item.sticky) {
        state.notif.unread = Math.max(0, (state.notif.unread || 0) - 1);
      }
      state.notif.popups = (state.notif.popups || []).filter((x) => x.id !== nid);
      renderNotifBadge();
    }
    if (code) {
      state.notif.open = false;
      renderNotifPanel();
      state.browse.search = code;
      state.browse.page = 1;
      go("browse");                     // 直接跳到项目库并按编号搜出来
    } else {
      renderNotifPanel();
    }
  }));
}

function toggleNotifPanel() {
  state.notif.open = !state.notif.open;
  renderNotifPanel();
  if (state.notif.open) loadNotifications({ popup: false });
}

/* 登录后的「闪烁流光横幅」：一条或多条入库通知合并成一个横幅，
   点「立即查看」跳到消息中心，「知道了」直接关掉 —— 两种操作都标记已读，
   标记过之后同一账户再登录就不会再弹（已读按用户存）。 */
function showNotifBanner(popups) {
  if (state.notif.bannerOpen) return;              // 一次只弹一个，别叠罗汉
  const list = (popups || []).filter((x) => x && x.id);
  if (!list.length) return;
  const root = $("#notifRoot");
  if (!root) return;
  state.notif.bannerOpen = true;
  const n = list.length;
  const first = list[0];
  const more = list.slice(1, 4)
    .map((x) => `<li>${notifTypePill(x.ptype)}${esc(x.title)}</li>`).join("");
  const extra = n > 1
    ? `<div class="nb-more">另有 ${n - 1} 条：<ul>${more}${n > 4 ? "<li>…</li>" : ""}</ul></div>`
    : "";
  const wrap = document.createElement("div");
  wrap.className = "notif-banner-wrap";
  wrap.innerHTML = `
    <div class="notif-banner">
      <span class="nb-ring"></span>
      <div class="nb-icon">🔔</div>
      <div class="nb-text">
        <div class="nb-kicker">新消息提醒</div>
        <div class="nb-title">${notifTypePill(first.ptype)}${esc(first.title)}</div>
        ${first.body ? `<div class="nb-sub">${esc(first.body)}</div>` : ""}
        ${extra}
      </div>
      <div class="nb-acts">
        <button class="btn btn-primary btn-sm" data-nb-view>立即查看</button>
        <button class="btn btn-ghost btn-sm" data-nb-ok>知道了</button>
      </div>
    </div>`;
  root.appendChild(wrap);
  const ids = list.map((x) => x.id);
  let closed = false;
  const done = async (view) => {
    if (closed) return;
    closed = true;
    wrap.remove();
    state.notif.bannerOpen = false;
    try { await api("/api/notifications/read", { method: "POST", body: { ids } }); }
    catch (e) { /* 失败也照常关闭，下次登录还会再提醒 */ }
    state.notif.popups = [];
    await loadNotifications({ popup: false });
    if (view) { state.notif.open = true; renderNotifPanel(); }
  };
  wrap.querySelector("[data-nb-view]").addEventListener("click", () => done(true));
  wrap.querySelector("[data-nb-ok]").addEventListener("click", () => done(false));
}

/* 轮询：管理员新加项目时，已经开着的普通账户也能收到横幅（不必等重新登录）。
   重新获得焦点时也拉一次，够轻量。 */
function startNotifPolling(ms = 45000) {
  if (state.notif.timer) clearInterval(state.notif.timer);
  state.notif.timer = setInterval(() => loadNotifications({ popup: true }), ms);
}
window.addEventListener("focus", () => {
  if (state.me) loadNotifications({ popup: true });
});

/* ------------------------------------------------ 导航 */
const ICONS = {
  dashboard: '<path d="M3 13h8V3H3zM13 21h8V11h-8zM3 21h8v-6H3zM13 9h8V3h-8z"/>',
  month: '<rect x="3" y="4" width="18" height="17" rx="2"/><path d="M8 2v4M16 2v4M3 10h18"/><path d="M9 15l2 2 4-4"/>',
  worklog: '<path d="M5 3h11l3 3v15a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1z"/><path d="M15 3v4h4"/><path d="M8 12h8M8 16h6M8 8h3"/>',
  browse: '<path d="M4 4a2 2 0 0 1 2-2h6l2 3h4a2 2 0 0 1 2 2v11a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2z"/>',
  import: '<path d="M12 3v12"/><path d="M7 10l5 5 5-5"/><path d="M5 21h14"/>',
  users: '<circle cx="9" cy="8" r="3.2"/><path d="M3 20a6 6 0 0 1 12 0"/><path d="M16 11a3 3 0 1 0 0-6"/><path d="M18 20a6 6 0 0 0-3-5.2"/>',
  notice: '<path d="M3 11v2a1 1 0 0 0 1 1h2l4 4V6L6 10H4a1 1 0 0 0-1 1z"/><path d="M14 7.5a5 5 0 0 1 0 9"/><path d="M17.5 5a9 9 0 0 1 0 14"/>',
  settings: '<circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.7 1.7 0 0 0 .3 1.9l.1.1a2 2 0 1 1-2.8 2.8l-.1-.1a1.7 1.7 0 0 0-2.9 1.2V21a2 2 0 1 1-4 0v-.1A1.7 1.7 0 0 0 7 19.4l-.1.1a2 2 0 1 1-2.8-2.8l.1-.1A1.7 1.7 0 0 0 3 13.7H3a2 2 0 1 1 0-4h.1A1.7 1.7 0 0 0 4.6 7l-.1-.1a2 2 0 1 1 2.8-2.8l.1.1A1.7 1.7 0 0 0 10.3 3V3a2 2 0 1 1 4 0v.1a1.7 1.7 0 0 0 2.9 1.2l.1-.1a2 2 0 1 1 2.8 2.8l-.1.1a1.7 1.7 0 0 0-.3 1.9"/>',
  // 雪花：细胞冻存（六向枝干，别和其它图标混淆）
  freeze: '<path d="M12 2.5v19"/><path d="M3.7 7.2l16.6 9.6"/><path d="M20.3 7.2L3.7 16.8"/><path d="M12 7.6L9.6 5.2M12 7.6l2.4-2.4M12 16.4l-2.4 2.4M12 16.4l2.4 2.4"/>',
  // 抗体「Y」形 + 一滴液体：抗体库（看剩余体积，别和雪花混）
  ab: '<path d="M12 21v-6.2"/><path d="M12 14.8L6.2 5.4"/><path d="M12 14.8l5.8-9.4"/><path d="M3.9 4.6h4.6M15.5 4.6h4.6"/><circle cx="12" cy="19.6" r="1.4"/>',
  // 笼子：动物笼位（2026-12-25 新增，紧跟抗体库下方）
  cage: '<rect x="3.5" y="9" width="17" height="11.5" rx="2.5"/><path d="M3.5 9V6.5A2.5 2.5 0 0 1 6 4h12a2.5 2.5 0 0 1 2.5 2.5V9"/><path d="M8.5 9v11.5M12 9v11.5M15.5 9v11.5"/><path d="M8.5 17h7"/>',
};

function navItems() {
  // 所有登录用户：仪表盘 / 月末项目统计 / 项目库 / 工作日志
  const items = [
    { key: "dashboard", label: "仪表盘" },
    { key: "month", label: "月末项目统计" },
    { key: "browse", label: "项目库" },
    { key: "worklog", label: "工作日志" },
    { key: "freeze", label: "细胞冻存" },
    { key: "ab", label: "抗体库" },
    { key: "cage", label: "动物笼位" },
  ];
  // 仅管理员：导入项目库 / 全服通告 / 用户管理 / 设置
  if (isAdmin()) {
    items.push({ key: "import", label: "导入项目库" });
    items.push({ key: "notice", label: "全服通告" });
    items.push({ key: "users", label: "用户管理" });
    items.push({ key: "settings", label: "设置" });
  }
  return items;
}

function renderNav() {
  $("#nav").innerHTML = navItems().map((n) => `
    <div class="nav-item${state.view === n.key ? " active" : ""}" data-nav="${n.key}">
      <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">${ICONS[n.key] || ""}</svg>
      <span>${esc(n.label)}</span>
    </div>`).join("");
  $$("[data-nav]").forEach((el) => el.addEventListener("click", () => go(el.dataset.nav)));
}

function renderUserBox() {
  const u = state.me;
  if (!u) return;
  const plats = myPlatforms();
  const platText = plats.map((k) => PLATFORM_LABEL[k] || k).join(" · ");
  const badge = u.role === "admin"
    ? '<span class="ub-badge admin">管理</span>'
    : `<span class="ub-badge user">${esc(platText || "用户")}</span>`;
  const sub = u.role === "admin" ? "全部权限"
    : (u.readonly ? "只读岗位" : `${platText || ""} · 可填报`);
  $("#userBox").innerHTML = `
    <div class="ub-info">
      <div class="ub-name">${esc(u.display_name)}${badge}</div>
      <div class="ub-sub">${esc(sub)}</div>
    </div>
    <button class="ub-out" id="btnLogout" title="切换账号 / 退出登录">
      <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4"/><path d="M16 17l5-5-5-5"/><path d="M21 12H9"/></svg>
    </button>
    <div class="ub-menu" id="ubMenu" hidden>
      <button type="button" data-ub="switch">
        <span class="ubm-t">切换账号</span>
        <span class="ubm-s">用另一个账号登录</span>
      </button>
      <button type="button" data-ub="logout">
        <span class="ubm-t">退出登录</span>
        <span class="ubm-s">退出当前账号</span>
      </button>
    </div>`;
  bindUserMenu();
}

/* 侧栏底部账号菜单：点右侧按钮弹出「切换账号 / 退出登录」。
   两者都清掉服务端会话后回登录页（登录页直接用新账号覆盖即可）。 */
let _ubDocBound = false;
function bindUserMenu() {
  const menu = $("#ubMenu");
  const btn = $("#btnLogout");
  if (!menu || !btn) return;
  const close = () => { menu.hidden = true; };
  btn.addEventListener("click", (ev) => {
    ev.stopPropagation();
    menu.hidden = !menu.hidden;
  });
  $$("[data-ub]", menu).forEach((el) => el.addEventListener("click", async (ev) => {
    ev.stopPropagation();
    close();
    try { await api("/api/auth/logout", { method: "POST", body: {} }); } catch (e) { /* 忽略 */ }
    savePref(VIEW_PREF_KEY, "");
    location.href = "/login.html";
  }));
  if (!_ubDocBound) {
    _ubDocBound = true;
    document.addEventListener("click", () => {
      const m = $("#ubMenu");
      if (m && !m.hidden) m.hidden = true;
    });
    document.addEventListener("keydown", (ev) => {
      if (ev.key !== "Escape") return;
      const m = $("#ubMenu");
      if (m && !m.hidden) m.hidden = true;
    });
  }
}

const TITLES = {
  dashboard: ["仪表盘", "项目库整体概览"],
  month: ["月末项目统计", "各平台月度填报与导出"],
  browse: ["项目库", "浏览与维护全部项目"],
  worklog: ["工作日志", "记录每日工作 · 仅自己可见"],
  freeze: ["细胞冻存", "盒位网格 · 冻存与复苏记录"],
  ab: ["抗体库", "盒位网格 · 入库与取用 · 剩余体积"],
  cage: ["动物笼位", "大鼠 / 小鼠笼位 · 饲养、换笼与取材记录"],
  import: ["导入项目库", "从 Excel 导入 / 更新"],
  notice: ["全服通告", "按平台发布通知"],
  users: ["用户管理", "账号与平台岗位"],
  settings: ["设置", "导出目录与数据维护"],
};

/* 刷新页面后回到上次查看的页面：记 localStorage["projlib.view"]；
   退出 / 切换账号时清空，避免下个账号沿用上一个账号的页面。 */
const VIEW_PREF_KEY = "view";
function savedView() {
  const v = loadPref(VIEW_PREF_KEY, "");
  const allowed = navItems().map((n) => n.key);
  return allowed.includes(v) ? v : "dashboard";
}
function setViewHeader(view) {
  const [t, sub] = TITLES[view] || ["", ""];
  const title = $("#pageTitle");
  const subEl = $("#pageSub");
  if (title) title.textContent = t;
  if (subEl) subEl.textContent = sub;
}

async function go(view) {
  state.view = view;
  const allowed = navItems().map((n) => n.key);
  if (!allowed.includes(view)) view = "dashboard", state.view = view;
  savePref(VIEW_PREF_KEY, state.view);
  renderNav();
  setViewHeader(view);
  $("#topActions").innerHTML = "";
  const view$ = $("#view");
  view$.innerHTML = '<div class="loading">加载中…</div>';
  try {
    await VIEWS[view](view$);
    // 视图落位动画：换页时重新触发一次（重新加类名才会重放）
    view$.classList.remove("view-in");
    void view$.offsetWidth;
    view$.classList.add("view-in");
  } catch (e) {
    view$.innerHTML = `<div class="empty"><p>加载失败：${esc(e.message)}</p></div>`;
  }
}

async function loadTypes() {
  const r = await api("/api/types");
  state.types = r.data;
  const counts = {};
  if (state.dash) state.dash.by_type.forEach((t) => { counts[t.key] = t.count; });
  return state.types.map((t) => ({ ...t, count: counts[t.key] }));
}

async function boot() {
  bindTheme();
  // 首帧同步显示上次所在页面的标题，避免等接口时先闪一下「仪表盘」；
  // auth/me 回来后再按当前账号权限校正（无权限会落回仪表盘）。
  const preView = loadPref(VIEW_PREF_KEY, "dashboard");
  setViewHeader(TITLES[preView] ? preView : "dashboard");
  try {
    const me = await api("/api/auth/me");
    state.me = me.data.user;
  } catch (e) {
    location.href = "/login.html";
    return;
  }
  const startView = savedView();
  state.view = startView;
  setViewHeader(startView);
  renderNav();
  renderUserBox();
  const bell = $("#notifBell");
  if (bell) bell.addEventListener("click", toggleNotifPanel);
  try {
    const r = await api("/api/dashboard");
    state.dash = r.data;
    await loadTypes();
  } catch (e) {
    toast(e.message, "error");
  }
  go(startView);
  // 消息中心：登录后拉一次（有未读的入库通知就弹流光横幅），之后定时轮询
  await loadNotifications({ popup: true });
  startNotifPolling();
}

/* 自定义下拉：脚本在 body 末尾加载，直接初始化；DOM 还没完就走 DOMContentLoaded */
if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", initSelectEnhancer);
else initSelectEnhancer();

