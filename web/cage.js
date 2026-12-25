/* =========================================================================
   项目库统计程序 · 动物笼位（2026-12-25 新增）
   -------------------------------------------------------------------------
   · 所有登录用户可见；只有管理员和「动物」岗位能编辑（后端 can_edit_cage）
   · 固定笼位：大鼠 5×5＝25 笼（左，R-01…R-25）
                小鼠 6 列×7 行＝42 笼（右，M-01…M-42）
     中间是 IVC 中央换气示意图（纯 SVG + CSS 动画，仅展示）
   · 每笼记录：品系/品类、只数、性别、模型名称、状态（在养/待取材/观察期/空笼）、
     入笼日期、造模日期、取材计划、饲养人、最近换笼、备注
   · 点笼位开详情；有权限的人可编辑信息 / 换笼登记 / 取材登记 / 清空
     所有写操作都走后端接口，前端按钮只是按 can_edit 显隐
   ========================================================================= */
"use strict";

const CG = {
  kinds: [],            // 后端返回的笼区规格 [{key,label,cols,rows,prefix}]
  cages: [],            // 全部笼位
  summary: null,
  canEdit: false,
  today: "",
  searchKw: "",
  loaded: false,
  tlLogs: [],           // 当前详情弹窗里「饲养与操作记录」的数据（供编辑/删除定位）
};

const CG_STATUS = {
  ok:    { label: "在养",   cls: "ok" },
  wait:  { label: "待取材", cls: "wait" },
  obs:   { label: "观察期", cls: "obs" },
  // ⚠️ 别用 "empty"：全局 .empty 是空状态块（padding:46px 20px），会套到圆点上撑成巨椭圆
  empty: { label: "空笼",   cls: "is-empty" },
};
const CG_SEX_OPTS = ["", "♂", "♀", "♂♀"];

/* ------------------------------------------------ 主视图 */
async function cageView(root) {
  CG.loaded = false;
  CG.searchKw = "";
  root.innerHTML = `
    <div class="cg-page">
      <div class="cg-bar card" id="cgBar"></div>
      <section class="card cg-room">
        <div class="cg-room-head">
          <div class="cg-room-title">
            <span class="cg-room-ic">
              <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M3 10.5L12 4l9 6.5"/><path d="M5 9.5V20h14V9.5"/><path d="M9 20v-5h6v5"/></svg>
            </span>
            <div>
              <h3>动物饲养间 · 屏障环境</h3>
              <p>大鼠笼区（左） · 小鼠笼区（右） · 中央 IVC 换气机组</p>
            </div>
          </div>
          <div class="cg-legend">
            <span class="cg-lg ok"><i></i>在养</span>
            <span class="cg-lg wait"><i></i>待取材</span>
            <span class="cg-lg obs"><i></i>观察期</span>
            <span class="cg-lg is-empty"><i></i>空笼</span>
          </div>
        </div>
        <div class="cg-room-grid" id="cgRoom">
          <div class="loading" style="grid-column:1/-1;margin:0 16px">加载中…</div>
        </div>
      </section>
    </div>`;
  const room = $("#cgRoom");
  if (room) {
    room.addEventListener("click", (e) => {
      const tile = e.target.closest(".cg-cage");
      if (tile) cgOpenDetail(Number(tile.dataset.id));
    });
  }
  await cgLoad();
}

VIEWS.cage = (root) => cageView(root);

/* ------------------------------------------------ 数据加载 */
async function cgLoad(notify = false) {
  const room = $("#cgRoom");
  if (!room) return;
  let d;
  try {
    d = (await api("/api/cages")).data;
  } catch (e) {
    room.innerHTML = `<div class="empty" style="grid-column:1/-1"><p>${esc(e.message)}</p></div>`;
    return;
  }
  CG.kinds = d.kinds || [];
  CG.cages = d.cages || [];
  CG.summary = d.summary || {};
  CG.canEdit = !!d.can_edit;
  CG.today = d.today || "";
  CG.loaded = true;
  cgRender();
  if (notify) toast("已刷新");
}

function cgKindMeta(kind) {
  return CG.kinds.find((k) => k.key === kind)
    || { key: kind, label: kind === "rat" ? "大鼠笼" : "小鼠笼", cols: kind === "rat" ? 5 : 6, rows: kind === "rat" ? 5 : 7 };
}

/* ------------------------------------------------ 鼠笼图标（纯 SVG） */
function cgLidAndTray(inner) {
  return `
    <ellipse class="cg-shadow" cx="60" cy="86" rx="46" ry="4"/>
    <g class="cg-lid">
      <path d="M12 34V22a6 6 0 0 1 6-6h84a6 6 0 0 1 6 6v12"/>
      <path d="M12 24h96"/>
      <path d="M22 16v18M32 16v18M42 16v18M52 16v18M62 16v18M72 16v18M82 16v18M92 16v18M102 16v18"/>
      <path d="M44 16c0-6 7-8.5 16-8.5s16 2.5 16 8.5"/>
    </g>
    <rect class="cg-tray" x="10" y="34" width="100" height="46" rx="9"/>
    <rect class="cg-shine" x="15" y="38" width="90" height="8" rx="4"/>
    <ellipse class="cg-bed" cx="38" cy="75" rx="24" ry="5"/>
    <ellipse class="cg-bed" cx="74" cy="75" rx="26" ry="5"/>
    <ellipse class="cg-bed" cx="56" cy="73.5" rx="14" ry="4"/>
    ${inner}`;
}

/* 大鼠：全部用绝对坐标（不用 transform），避免 Chromium 嵌套变换重绘错位 */
function cgRatInner() {
  return `
    <path class="cg-tail" d="M36 60C22 61 16 68 23 75"/>
    <ellipse class="cg-body" cx="56" cy="58" rx="21" ry="10.5"/>
    <ellipse class="cg-body" cx="46" cy="66.6" rx="6" ry="3"/>
    <ellipse class="cg-body" cx="69" cy="67.2" rx="4.2" ry="2.6"/>
    <circle class="cg-body" cx="78" cy="54.5" r="8.6"/>
    <ellipse class="cg-body" cx="72" cy="45.6" rx="4.2" ry="4.8"/>
    <circle class="cg-eye" cx="83.2" cy="53.6" r="1.5"/>`;
}

/* 小鼠：一个剪影（坐标直接按比例展开到绝对坐标，不用 scale 变换） */
function cgMouseAt(x, y, s, op) {
  const nx = (v) => (x + v * s).toFixed(2);
  const ny = (v) => (y + v * s).toFixed(2);
  const rx = (v) => (v * s).toFixed(2);
  return `
    <g opacity="${op}">
      <path class="cg-tail" d="M${nx(-14)} ${ny(3)}C${nx(-24)} ${ny(5)} ${nx(-27)} ${ny(11)} ${nx(-20)} ${ny(14)}" style="stroke-width:${(2 * s).toFixed(2)}"/>
      <ellipse class="cg-body" cx="${nx(-2)}" cy="${ny(0)}" rx="${rx(12.6)}" ry="${rx(9)}"/>
      <ellipse class="cg-body" cx="${nx(-6)}" cy="${ny(7.8)}" rx="${rx(4)}" ry="${rx(2.2)}"/>
      <ellipse class="cg-body" cx="${nx(6.5)}" cy="${ny(8)}" rx="${rx(3.2)}" ry="${rx(1.9)}"/>
      <circle class="cg-body" cx="${nx(13)}" cy="${ny(-2)}" r="${rx(6.8)}"/>
      <circle class="cg-body" cx="${nx(10.5)}" cy="${ny(-9.4)}" r="${rx(4.5)}"/>
      <circle class="cg-body" cx="${nx(16.5)}" cy="${ny(-7.4)}" r="${rx(3.4)}"/>
      <circle class="cg-eye" cx="${nx(16.5)}" cy="${ny(-2.6)}" r="${rx(1.3)}"/>
    </g>`;
}

function cgMouseInner(count) {
  const n = Math.max(1, count);
  if (n === 1) return cgMouseAt(66, 62, 1, 1);
  if (n <= 3) return cgMouseAt(42, 62, .72, .72) + cgMouseAt(70, 63, 1, 1);
  if (n <= 5) return cgMouseAt(33, 59, .58, .58) + cgMouseAt(44, 63, .76, .8) + cgMouseAt(72, 63, 1, 1);
  return cgMouseAt(33, 59, .58, .58) + cgMouseAt(44, 63, .76, .8) + cgMouseAt(94, 59, .56, .62) + cgMouseAt(72, 63, 1, 1);
}

function cgCageSVG(kind, count, id, empty) {
  const inner = empty ? "" : (kind === "rat" ? (count > 0 ? cgRatInner() : "") : cgMouseInner(count));
  return `<svg class="cg-cage-svg" viewBox="0 0 120 90" aria-hidden="true">${cgLidAndTray(inner)}</svg>`;
}

/* ------------------------------------------------ 统计条 / 房间渲染 */
function cgStatChip(dot, label, value, unit, extra) {
  return `<span class="cg-stat"><i class="d ${dot}"></i>${label} <b>${value}</b> <i>${unit}${extra ? " · " + extra : ""}</i></span>`;
}

function cgRender() {
  const room = $("#cgRoom");
  const bar = $("#cgBar");
  if (!room || !bar) return;
  const s = CG.summary || {};
  const rat = s.rat || { used: 0, total: 0, animals: 0 };
  const mouse = s.mouse || { used: 0, total: 0, animals: 0 };
  const byKind = { rat: [], mouse: [] };
  CG.cages.forEach((c) => { (byKind[c.kind] || (byKind[c.kind] = [])).push(c); });

  bar.innerHTML = `
    <div class="cg-stats">
      ${cgStatChip("rat", "在养笼位", s.used || 0, `笼 / ${s.total || 0}`)}
      ${cgStatChip("mouse", "动物", s.animals || 0, "只", `大鼠 ${rat.animals || 0} · 小鼠 ${mouse.animals || 0}`)}
      ${cgStatChip("wait", "待取材", s.wait || 0, "笼")}
      ${cgStatChip("ok", "空笼", s.empty || 0, "笼")}
      ${cgStatChip("air", "换气", 60, "次/h", "运行中")}
    </div>
    <div class="cg-bar-right">
      ${CG.canEdit ? "" : `<span class="cg-ro" title="只有管理员和「动物」岗位可以编辑">只读</span>`}
      <div class="cg-search">
        <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><circle cx="11" cy="11" r="7"/><path d="M20 20l-3.6-3.6"/></svg>
        <input class="input" id="cgSearch" type="search" value="${esc(CG.searchKw)}"
          placeholder="搜笼号 / 品系 / 模型 / 饲养人" autocomplete="off">
      </div>
      <button class="btn btn-ghost btn-sm" id="cgReload" title="重新加载笼位数据">刷新</button>
    </div>`;

  const metaRat = cgKindMeta("rat");
  const metaMouse = cgKindMeta("mouse");
  room.innerHTML = cgSideHtml(metaRat, byKind.rat || []) + cgAirHtml() + cgSideHtml(metaMouse, byKind.mouse || []);

  const search = $("#cgSearch");
  if (search) {
    search.addEventListener("input", () => {
      CG.searchKw = search.value;
      cgApplySearch();
    });
  }
  const reload = $("#cgReload");
  if (reload) reload.addEventListener("click", () => cgLoad(true));
  cgApplySearch();
}

function cgSideHtml(meta, list) {
  const used = list.filter((c) => c.status !== "empty");
  const animals = used.reduce((n, c) => n + (Number(c.count) || 0), 0);
  const strains = [];
  used.forEach((c) => {
    const s = (c.strain || "").split(/\s+/)[0];
    if (s && !strains.includes(s)) strains.push(s);
  });
  const title = meta.kind === "rat" || meta.key === "rat" ? "大鼠笼区" : "小鼠笼区";
  const en = meta.key === "rat" ? "Rat" : "Mouse";
  const chip = strains.length
    ? (strains.length > 3 ? strains.slice(0, 3).join(" · ") + " …" : strains.join(" · "))
    : (meta.key === "rat" ? "SD · Wistar" : "C57 · BALB/c · KM");
  const icon = `<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="9" width="18" height="11" rx="2.5"/><path d="M3 9V6a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2v3"/><path d="M8 9v11M12 9v11M16 9v11"/></svg>`;
  return `
    <div class="cg-side ${meta.key === "rat" ? "rat" : "mouse"}">
      <div class="cg-side-head">
        <div class="cg-side-title">
          <span class="cg-side-ic">${icon}</span>
          <div>
            <h4>${title}</h4>
            <p>${en} · <b>${used.length}</b> 笼在养 · <b>${animals}</b> 只</p>
          </div>
        </div>
        <span class="cg-side-chip" title="${meta.cols} 列 × ${meta.rows} 行">${meta.cols} × ${meta.rows} · ${meta.cols * meta.rows} 笼</span>
      </div>
      <div class="cg-grid cg-grid-${meta.key}" style="grid-template-columns:repeat(${meta.cols},minmax(0,1fr))">
        ${list.map((c) => cgTile(c)).join("")}
      </div>
    </div>`;
}

/* ------------------------------------------------ IVC 中央换气示意图 */
function cgAirHtml() {
  return `
    <div class="cg-air">
      <div class="cg-air-head">
        <span class="cg-air-dot"></span>
        <div><b>IVC中央换气</b><span>IVC 机组 · 运行中</span></div>
      </div>
      <div class="cg-air-svg">${cgAirSVG()}</div>
      <div class="cg-air-metrics">
        <div class="cg-metric"><span>换气次数</span><b>60 <i>次/h</i></b></div>
        <div class="cg-metric"><span>运行状态</span><b class="ok">运行中</b></div>
        <div class="cg-metric"><span>过滤</span><b>HEPA</b></div>
        <div class="cg-metric"><span>气流</span><b style="font-size:11px">独立送排风</b></div>
      </div>
      <div class="cg-air-foot">左侧大鼠笼 / 右侧小鼠笼</div>
    </div>`;
}

function cgAirSVG() {
  return `
  <svg viewBox="0 0 200 300" aria-hidden="true">
    <rect class="cg-box2" x="84" y="3" width="32" height="30" rx="7"/>
    <path class="cg-flow" d="M100 9V24"/>
    <path class="cg-arrow" d="M100 32l-5.5-8h11z"/>
    <text class="cg-t-sm" x="124" y="21">新风</text>

    <rect class="cg-box" x="50" y="40" width="100" height="38" rx="11"/>
    <g class="cg-pleat"><path d="M58 46l6 26M72 46l6 26M86 46l6 26M114 46l-6 26M128 46l-6 26M142 46l-6 26"/></g>
    <rect class="cg-box2" x="78" y="48" width="44" height="22" rx="6" style="fill:var(--panel-solid)"/>
    <text class="cg-t" x="100" y="63" text-anchor="middle">HEPA 滤网</text>
    <path class="cg-pipe-thin" d="M100 78V94"/>

    <circle class="cg-fan-ring" cx="100" cy="128" r="34"/>
    <g class="cg-fan-blades">
      <path d="M100 128C92 113 94 98 106 96C117 104 114 120 100 128Z"/>
      <path d="M100 128C92 113 94 98 106 96C117 104 114 120 100 128Z" transform="rotate(120 100 128)"/>
      <path d="M100 128C92 113 94 98 106 96C117 104 114 120 100 128Z" transform="rotate(240 100 128)"/>
    </g>
    <circle class="cg-hub" cx="100" cy="128" r="6"/>
    <path class="cg-pipe-thin" d="M100 162V176"/>

    <rect class="cg-box" x="48" y="176" width="104" height="46" rx="12"/>
    <text class="cg-t-pri" x="100" y="197" text-anchor="middle">换气主机</text>
    <text class="cg-t-sm" x="100" y="211" text-anchor="middle">60 次/h · 独立送排风</text>

    <path class="cg-pipe" d="M100 222V230M40 230H100M100 230H160"/>
    <path class="cg-flow" d="M100 222V226"/>
    <path class="cg-flow" d="M100 230H42"/>
    <path class="cg-flow" d="M100 230H158"/>
    <path class="cg-arrow" d="M28 230l12-6v12z"/>
    <path class="cg-arrow" d="M172 230l-12-6v12z"/>
    <path class="cg-pipe-thin" d="M100 230V264"/>
    <path class="cg-flow" d="M100 236V262"/>
    <path class="cg-arrow" d="M100 274l-6-11h12z"/>
    <text class="cg-t-sm" x="8" y="250">大鼠侧</text>
    <text class="cg-t-sm" x="192" y="250" text-anchor="end">小鼠侧</text>
    <text class="cg-t-sm" x="100" y="291" text-anchor="middle">排风</text>
  </svg>`;
}

/* ------------------------------------------------ 笼位磁贴 */
function cgTile(c) {
  const empty = c.status === "empty";
  const st = CG_STATUS[c.status] || CG_STATUS.empty;
  const statusText = c.status_label || st.label;
  const svg = cgCageSVG(c.kind, c.count, c.id, empty);
  const search = [c.code, c.strain, c.model, c.keeper, c.plan, c.note]
    .filter(Boolean).join(" ").toLowerCase();
  const title = empty
    ? `${c.code} · 空笼${c.note ? " · " + c.note : ""}`
    : `${c.code} · ${statusText} · ${c.strain} ×${c.count} 只${c.sex ? " " + c.sex : ""}`
      + `${c.model ? " · " + c.model : ""}${c.plan ? " · 取材计划 " + c.plan : ""}`
      + `${c.keeper ? " · 饲养 " + c.keeper : ""}${c.last_change ? " · 换笼 " + c.last_change : ""}`;

  if (c.kind === "mouse") {
    return `
      <button type="button" class="cg-cage${empty ? " is-empty" : " st-" + c.status}" data-kind="mouse"
        data-id="${c.id}" data-search="${esc(search)}" title="${esc(title)}">
        <span class="cg-top"><span class="cg-no">${esc(c.code)}</span><span class="cg-dot ${st.cls}"></span></span>
        <span class="cg-icon">${svg}</span>
        ${empty ? `<span class="cg-count">空笼</span>` : `
        <span class="cg-count">${c.count} 只</span>
        <span class="cg-mstrain">${esc(c.strain)}</span>`}
      </button>`;
  }

  if (empty) {
    return `
      <button type="button" class="cg-cage is-empty" data-kind="rat"
        data-id="${c.id}" data-search="${esc(search)}" title="${esc(title)}">
        <span class="cg-top"><span class="cg-no">${esc(c.code)}</span><span class="cg-badge is-empty">空笼</span></span>
        <span class="cg-icon">${svg}</span>
        <span class="cg-strain">空笼位</span>
        <span class="cg-model">暂未使用</span>
        <span class="cg-foot"><span>&nbsp;</span><span>&nbsp;</span></span>
      </button>`;
  }
  return `
    <button type="button" class="cg-cage st-${c.status}" data-kind="rat"
      data-id="${c.id}" data-search="${esc(search)}" title="${esc(title)}">
      <span class="cg-top"><span class="cg-no">${esc(c.code)}</span><span class="cg-badge ${st.cls}">${esc(statusText)}</span></span>
      <span class="cg-icon">${svg}</span>
      <span class="cg-strain">${esc(c.strain)}</span>
      <span class="cg-model">${esc(c.model || "—")}</span>
      <span class="cg-foot"><span class="cg-n">${c.count} 只</span><span>${esc(c.keeper || "—")}</span></span>
    </button>`;
}

function cgApplySearch() {
  const q = String(CG.searchKw || "").trim().toLowerCase();
  $$(".cg-cage").forEach((el) => {
    if (!q) { el.classList.remove("is-dim"); return; }
    el.classList.toggle("is-dim", !(el.dataset.search || "").includes(q));
  });
}

/* ------------------------------------------------ 详情弹窗 */
function cgFind(id) {
  return CG.cages.find((c) => Number(c.id) === Number(id)) || null;
}

async function cgOpenDetail(id) {
  const c = cgFind(id);
  if (!c) return;
  const empty = c.status === "empty";
  const st = CG_STATUS[c.status] || CG_STATUS.empty;
  const statusText = c.status_label || st.label;
  const kindText = cgKindMeta(c.kind).label || (c.kind === "rat" ? "大鼠笼" : "小鼠笼");
  const iconVars = empty ? "--cg:var(--text3);--cg-soft:var(--gray-bg)"
    : (c.kind === "mouse" ? "--cg:var(--mouse);--cg-soft:var(--mouse-bg)"
      : "--cg:var(--accent);--cg-soft:rgba(108,92,255,.10)");

  const kv = empty ? `
      <div class="cg-kv"><span>笼号</span><b>${esc(c.code)}</b></div>
      <div class="cg-kv"><span>笼型</span><b>${esc(kindText)}</b></div>
      <div class="cg-kv"><span>当前状态</span><b>空笼</b></div>
      <div class="cg-kv"><span>最近更新</span><b>${esc(c.updated_at || "—")}${c.updated_by ? " · " + esc(c.updated_by) : ""}</b></div>
      <div class="cg-kv full"><span>备注</span><b>${esc(c.note || "—")}</b></div>` : `
      <div class="cg-kv"><span>笼号</span><b>${esc(c.code)}</b></div>
      <div class="cg-kv"><span>笼型</span><b>${esc(kindText)}</b></div>
      <div class="cg-kv"><span>品系 / 品类</span><b>${esc(c.strain)}</b></div>
      <div class="cg-kv"><span>只数</span><b>${c.count} 只${c.sex ? "（" + esc(c.sex) + "）" : ""}</b></div>
      <div class="cg-kv full"><span>模型名称</span><b>${esc(c.model || "—")}</b></div>
      <div class="cg-kv"><span>入笼日期</span><b>${esc(c.in_date || "—")}</b></div>
      <div class="cg-kv"><span>饲养人</span><b>${esc(c.keeper || "—")}</b></div>
      <div class="cg-kv"><span>取材计划</span><b class="${c.status === "wait" ? "warn" : ""}">${esc(c.plan || "—")}</b></div>
      <div class="cg-kv"><span>饲养状态</span><b class="${c.status === "ok" ? "ok" : c.status === "wait" ? "warn" : ""}">${esc(statusText)}</b></div>
      <div class="cg-kv"><span>最近换笼</span><b>${esc(c.last_change || "—")}</b></div>
      <div class="cg-kv"><span>造模日期</span><b>${esc(c.model_date || "—")}</b></div>
      <div class="cg-kv full"><span>备注</span><b>${esc(c.note || "—")}</b></div>`;

  const footer = !CG.canEdit
    ? `<button class="btn btn-ghost" data-close>关闭</button>`
    : (empty
      ? `<button class="btn btn-ghost" data-close>关闭</button>
         <button class="btn btn-ghost" data-act="care">操作登记</button>
         <button class="btn btn-primary" data-act="edit">登记入笼</button>`
      : `<button class="btn btn-ghost" data-act="clear">清空</button>
         <button class="btn btn-ghost" data-act="take">取材登记</button>
         <button class="btn btn-ghost" data-act="care">操作登记</button>
         <button class="btn btn-ghost" data-act="edit">编辑信息</button>
         <button class="btn btn-primary" data-act="change">换笼登记</button>`);

  const body = `
    <div class="cg-md-top">
      <div class="cg-md-ic" style="${iconVars}">${cgCageSVG(c.kind, c.count, "md-" + c.id, empty)}</div>
      <div class="cg-md-title">
        <h4>${empty ? "空笼位" : esc(c.strain) || "未填写品系"} <span class="cg-badge ${st.cls}">${esc(statusText)}</span></h4>
        <p>${empty ? esc(c.note || "暂未使用") : `${esc(c.model || "未填写模型")} · ${c.count} 只${c.sex ? " " + esc(c.sex) : ""}`}</p>
        <div class="cg-md-tags">
          <span class="cg-tag pri">${esc(kindText)}</span>
          ${empty ? "" : `
          ${c.keeper ? `<span class="cg-tag">饲养人 ${esc(c.keeper)}</span>` : ""}
          ${c.last_change ? `<span class="cg-tag">最近换笼 ${esc(c.last_change)}</span>` : ""}
          ${c.plan ? `<span class="cg-tag">取材计划 ${esc(c.plan)}</span>` : ""}`}
        </div>
      </div>
    </div>
    <div class="cg-sec">笼位信息</div>
    <div class="cg-kv-grid">${kv}</div>
    <div class="cg-sec">饲养与操作记录</div>
    <div id="cgTimeline"><div class="cg-tl-empty">加载中…</div></div>`;

  openModal({
    title: `笼位详情 · ${c.code}`,
    body,
    footer,
    onMount: (root) => {
      $$("[data-act]", root).forEach((btn) => btn.addEventListener("click", () => {
        const act = btn.dataset.act;
        if (act === "edit") cgEditDialog(c);
        else if (act === "change") cgChangeDialog(c);
        else if (act === "take") cgTakeDialog(c);
        else if (act === "clear") cgClearDialog(c);
        else if (act === "care") cgCareDialog(c);
      }));
    },
  });

  try {
    const d = (await api(`/api/cages/${c.id}/logs`)).data;
    CG.tlLogs = d.logs || [];
    const box = $("#cgTimeline");
    if (box) {
      box.innerHTML = cgTimelineHtml(CG.tlLogs);
      box.onclick = (e) => {
        const ed = e.target.closest("[data-log-edit]");
        const dl = e.target.closest("[data-log-del]");
        const pick = (id) => (CG.tlLogs || []).find((x) => Number(x.id) === Number(id));
        if (ed) {
          const log = pick(ed.dataset.logEdit);
          if (log) cgEditLogDialog(c, log);
        } else if (dl) {
          const log = pick(dl.dataset.logDel);
          if (log) cgDeleteLogDialog(c, log);
        }
      };
    }
  } catch (e) {
    CG.tlLogs = [];
    const box = $("#cgTimeline");
    if (box) box.innerHTML = `<div class="cg-tl-empty">${esc(e.message)}</div>`;
  }
}

function cgTimelineHtml(logs) {
  if (!logs.length) return `<div class="cg-tl-empty">暂无记录</div>`;
  return `<div class="cg-tl">${logs.map((l) => {
    const date = String(l.date || "").slice(5);
    const when = `${date}${l.time ? " " + l.time : ""}`.trim();
    const acts = CG.canEdit
      ? `<span class="cg-tl-acts">
          <button type="button" data-log-edit="${l.id}" title="编辑这条记录">编辑</button>
          <button type="button" class="del" data-log-del="${l.id}" title="删除这条记录">删除</button>
        </span>`
      : "";
    return `
      <div class="cg-tl-item">
        <div class="cg-tl-head"><b>${esc(l.action_label || l.action)}</b><i>${esc(when)}</i><em>${esc(l.user_name || "")}</em>${acts}</div>
        <div class="cg-tl-desc">${esc(l.note || "—")}</div>
      </div>`;
  }).join("")}</div>`;
}

/* ------------------------------------------------ 编辑 / 删除饲养与操作记录 */
const CG_LOG_ACTIONS = [
  ["in", "入笼"], ["edit", "编辑信息"], ["change", "换笼"],
  ["take", "取材"], ["empty", "清空笼位"], ["care", "操作登记"],
];

function cgEditLogDialog(c, log) {
  const cur = CG_LOG_ACTIONS.some(([k]) => k === log.action) ? log.action : "care";
  openModal({
    title: `编辑记录 · ${c.code}`,
    body: `
      <div class="field"><label>操作类型</label>
        <select class="select" id="cgLogAction">${CG_LOG_ACTIONS.map(([k, v]) =>
          `<option value="${k}"${k === cur ? " selected" : ""}>${v}</option>`).join("")}</select></div>
      <div class="field" style="margin-top:11px"><label>记录内容</label>
        <textarea class="textarea" id="cgLogNote" maxlength="300" rows="3">${esc(log.note || "")}</textarea></div>
      <p class="cg-hint">只修改这条历史记录，不改变笼位当前状态与只数。</p>`,
    footer: `<button class="btn btn-ghost" data-close>取消</button>
             <button class="btn btn-primary" id="cgLogEditSave">保存</button>`,
    onMount: () => {
      const btn = $("#cgLogEditSave");
      if (!btn) return;
      btn.addEventListener("click", async () => {
        btn.disabled = true;
        try {
          await api(`/api/cage-logs/${log.id}`, {
            method: "PUT",
            body: { action: $("#cgLogAction").value, note: $("#cgLogNote").value.trim() },
          });
        } catch (e) {
          toast(e.message, "error");
          btn.disabled = false;
          return;
        }
        closeModal();
        toast("记录已保存");
        await cgLoad();
        cgOpenDetail(c.id);
      });
    },
  });
}

function cgDeleteLogDialog(c, log) {
  openModal({
    title: `删除记录 · ${c.code}`,
    body: `
      <div class="cg-danger-box">
        <b>确定删除这条记录吗？</b>删除后不可恢复，笼位当前状态与只数不变。<br>
        当前记录：<b>${esc(log.action_label || log.action)}</b> · ${esc(log.note || "—")}
      </div>`,
    footer: `<button class="btn btn-ghost" data-close>取消</button>
             <button class="btn btn-danger-solid" id="cgLogDelSave">确认删除</button>`,
    onMount: () => {
      const btn = $("#cgLogDelSave");
      if (!btn) return;
      btn.addEventListener("click", async () => {
        btn.disabled = true;
        try {
          await api(`/api/cage-logs/${log.id}`, { method: "DELETE" });
        } catch (e) {
          toast(e.message, "error");
          btn.disabled = false;
          return;
        }
        closeModal();
        toast("记录已删除");
        await cgLoad();
        cgOpenDetail(c.id);
      });
    },
  });
}

/* ------------------------------------------------ 编辑 / 入笼 */
function cgEditDialog(c) {
  const empty = c.status === "empty";
  const curStatus = empty ? "ok" : (CG_STATUS[c.status] ? c.status : "ok");
  const defIn = c.in_date || (empty ? (CG.today || "") : "");
  const defKeeper = c.keeper || (state.me ? personLabel(state.me) : "");
  openModal({
    title: `${empty ? "登记入笼" : "编辑笼位"} · ${c.code}`,
    body: `
      <div class="cg-form-grid">
        <div class="field"><label>品系 / 品类<span class="cg-req">*</span></label>
          <input class="input" id="cgFStrain" maxlength="40" value="${esc(c.strain)}"
            placeholder="${c.kind === "rat" ? "如 SD 大鼠 / Wistar 大鼠" : "如 C57BL/6J / BALB/c 裸鼠"}"></div>
        <div class="field"><label>只数<span class="cg-req">*</span></label>
          <input class="input" id="cgFCount" type="number" min="1" max="999" value="${c.count ? c.count : ""}" placeholder="如 5"></div>
        <div class="field"><label>性别</label>
          <select class="select" id="cgFSex">${CG_SEX_OPTS.map((v) => `<option value="${v}"${c.sex === v ? " selected" : ""}>${v || "未填写"}</option>`).join("")}</select></div>
        <div class="field"><label>饲养状态</label>
          <select class="select" id="cgFStatus">${["ok", "wait", "obs"].map((k) => `<option value="${k}"${curStatus === k ? " selected" : ""}>${CG_STATUS[k].label}</option>`).join("")}</select></div>
        <div class="field full"><label>模型名称</label>
          <input class="input" id="cgFModel" maxlength="120" value="${esc(c.model)}"
            placeholder="如 MCAO 脑缺血模型 / A549 皮下移植瘤 / 适应饲养"></div>
        <div class="field"><label>入笼日期</label>
          <input class="input" id="cgFIn" maxlength="40" value="${esc(defIn)}" placeholder="YYYY-MM-DD"></div>
        <div class="field"><label>造模日期</label>
          <input class="input" id="cgFModelDate" maxlength="40" value="${esc(c.model_date)}" placeholder="YYYY-MM-DD"></div>
        <div class="field"><label>取材计划</label>
          <input class="input" id="cgFPlan" maxlength="60" value="${esc(c.plan)}" placeholder="如 2026-12-26 取材"></div>
        <div class="field"><label>饲养人</label>
          <input class="input" id="cgFKeeper" maxlength="40" value="${esc(defKeeper)}" placeholder="姓名"></div>
        <div class="field full"><label>备注</label>
          <textarea class="textarea" id="cgFNote" maxlength="300" placeholder="观察要点 / 术后情况等">${esc(empty ? "" : c.note)}</textarea></div>
      </div>
      <p class="cg-hint">${empty
        ? "保存后状态变为所选状态，最近换笼日期自动记为今天；回到空笼请用详情页的「清空」。"
        : "品系与只数为必填；需要清空笼位请用「清空」或「取材登记」。"}</p>`,
    footer: `<button class="btn btn-ghost" data-close>取消</button>
             <button class="btn btn-primary" id="cgFSave">保存</button>`,
    onMount: () => {
      const btn = $("#cgFSave");
      if (!btn) return;
      btn.addEventListener("click", async () => {
        const payload = {
          strain: $("#cgFStrain").value.trim(),
          count: Number($("#cgFCount").value || 0),
          sex: $("#cgFSex").value,
          status: $("#cgFStatus").value,
          model: $("#cgFModel").value.trim(),
          in_date: $("#cgFIn").value.trim(),
          model_date: $("#cgFModelDate").value.trim(),
          plan: $("#cgFPlan").value.trim(),
          keeper: $("#cgFKeeper").value.trim(),
          note: $("#cgFNote").value.trim(),
        };
        if (!payload.strain) { toast("请填写品系 / 品类", "error"); $("#cgFStrain").focus(); return; }
        if (!payload.count || payload.count < 1) { toast("只数需大于 0", "error"); $("#cgFCount").focus(); return; }
        btn.disabled = true;
        try {
          await api(`/api/cages/${c.id}`, { method: "PUT", body: payload });
        } catch (e) {
          toast(e.message, "error");
          btn.disabled = false;
          return;
        }
        closeModal();
        toast(empty ? "已登记入笼" : "已保存");
        await cgLoad();
      });
      const first = $("#cgFStrain");
      if (first) first.focus();
    },
  });
}

/* ------------------------------------------------ 操作登记（洗笼 / 消毒 / 换垫料 / 换水 / 换笼 + 自定义操作） */
function cgCareDialog(c) {
  const empty = c.status === "empty";
  // 空笼只给洗笼/消毒两个预设；在养笼位可选全部（勾选换笼会同时更新最近换笼）；两种都可自定义其他操作
  const opts = empty
    ? [["wash", "洗笼"], ["disinfect", "消毒"]]
    : [["bedding", "换垫料"], ["water", "换水"], ["wash", "洗笼"], ["disinfect", "消毒"], ["change", "换笼"]];
  openModal({
    title: `操作登记 · ${c.code}`,
    body: `
      <div class="cg-danger-box" style="background:var(--blue-bg);border-color:rgba(10,124,255,.22)">
        ${empty
          ? "登记后笼位仍为空笼，操作记录会追加到下方「饲养与操作记录」中。"
          : `<b>${esc(c.strain)} ×${c.count} 只${c.model ? " · " + esc(c.model) : ""}</b><br>
             可多选或自行填写操作，合并记为一条操作记录；勾选「换笼」会同时把最近换笼更新为 ${esc(CG.today || "今天")}。`}
      </div>
      <div class="field"><label>预设操作</label>
        <div class="cg-care-opts" id="cgCareOpts">
          ${opts.map(([k, label]) => `
          <label class="cg-care-opt">
            <input type="checkbox" name="cgCare" value="${k}">
            <span>${label}</span>
          </label>`).join("")}
        </div>
      </div>
      <div class="field" style="margin-top:11px"><label>其他操作（人员自行填写）</label>
        <input class="input" id="cgCareCustom" maxlength="60" placeholder="如：称重、给药、观察记录、笼具维修…"></div>
      <div class="field" style="margin-top:11px"><label>备注（可选）</label>
        <input class="input" id="cgCareNote" maxlength="120" placeholder="如：垫料批次 / 消毒液浓度 / 换水量"></div>`,
    footer: `<button class="btn btn-ghost" data-close>取消</button>
             <button class="btn btn-primary" id="cgCareSave">保存</button>`,
    onMount: () => {
      const btn = $("#cgCareSave");
      if (!btn) return;
      btn.addEventListener("click", async () => {
        const items = $$("#cgCareOpts input:checked").map((el) => el.value);
        const custom = $("#cgCareCustom").value.trim();
        if (!items.length && !custom) { toast("请选择或填写至少一个操作", "error"); return; }
        btn.disabled = true;
        try {
          await api(`/api/cages/${c.id}/care`, {
            method: "POST",
            body: { items, custom, note: $("#cgCareNote").value.trim() },
          });
        } catch (e) {
          toast(e.message, "error");
          btn.disabled = false;
          return;
        }
        closeModal();
        toast("已登记操作");
        await cgLoad();
      });
    },
  });
}

/* ------------------------------------------------ 换笼登记 */
function cgChangeDialog(c) {
  openModal({
    title: `换笼登记 · ${c.code}`,
    body: `
      <div class="cg-danger-box" style="background:var(--blue-bg);border-color:rgba(10,124,255,.22)">
        <b>${esc(c.strain)} ×${c.count} 只</b> · 最近换笼 ${esc(c.last_change || "未记录")}<br>
        确认后把「最近换笼」更新为 <b>${esc(CG.today || "今天")}</b>，并追加一条换笼记录。
      </div>
      <div class="field"><label>备注（可选）</label>
        <input class="input" id="cgChangeNote" maxlength="120" placeholder="默认：更换垫料与饮水，笼具消毒"></div>`,
    footer: `<button class="btn btn-ghost" data-close>取消</button>
             <button class="btn btn-primary" id="cgChangeSave">确认换笼</button>`,
    onMount: () => {
      const btn = $("#cgChangeSave");
      if (!btn) return;
      btn.addEventListener("click", async () => {
        btn.disabled = true;
        try {
          await api(`/api/cages/${c.id}/change`, { method: "POST", body: { note: $("#cgChangeNote").value.trim() } });
        } catch (e) {
          toast(e.message, "error");
          btn.disabled = false;
          return;
        }
        closeModal();
        toast("已登记换笼");
        await cgLoad();
      });
      const el = $("#cgChangeNote");
      if (el) el.focus();
    },
  });
}

/* ------------------------------------------------ 取材登记 */
function cgTakeDialog(c) {
  const total = Number(c.count) || 0;
  openModal({
    title: `取材登记 · ${c.code}`,
    body: `
      <div class="cg-danger-box">
        <b>${esc(c.strain)} ×${total} 只${c.model ? " · " + esc(c.model) : ""}</b><br>
        可选择本次取材数量：未取完的动物留在笼内，笼位只数自动更新为剩余只数；
        本次全部取完才清空笼位（备注记为「已取材，待消杀」）。
      </div>
      <div class="field"><label>本次取材数量（本笼共 ${total} 只）</label>
        <input class="input" id="cgTakeCount" type="number" min="1" max="${total}" step="1" value="1"></div>
      <div class="cg-take-hint" id="cgTakeHint"></div>
      <div class="field" style="margin-top:11px"><label>备注（可选）</label>
        <input class="input" id="cgTakeNote" maxlength="120" placeholder="取材部位 / 数量 / 交接人等"></div>`,
    footer: `<button class="btn btn-ghost" data-close>取消</button>
             <button class="btn btn-primary" id="cgTakeSave">确认取材</button>`,
    onMount: () => {
      const btn = $("#cgTakeSave");
      const cnt = $("#cgTakeCount");
      const hint = $("#cgTakeHint");
      if (!btn || !cnt || !hint) return;
      const refreshHint = () => {
        const n = Number(cnt.value);
        if (!Number.isInteger(n) || n < 1 || n > total) {
          hint.textContent = `请输入 1 ~ ${total} 的整数`;
          hint.classList.add("bad");
          return;
        }
        hint.classList.remove("bad");
        hint.textContent = n >= total
          ? `本次将取完 ${total} 只，笼位清空回到空笼。`
          : `取材后笼位剩余 ${total - n} 只，状态与信息保留。`;
      };
      cnt.addEventListener("input", refreshHint);
      refreshHint();
      btn.addEventListener("click", async () => {
        const n = Number(cnt.value);
        if (!Number.isInteger(n) || n < 1 || n > total) {
          toast(`取材数量需为 1~${total} 的整数`, "error");
          cnt.focus();
          return;
        }
        btn.disabled = true;
        try {
          await api(`/api/cages/${c.id}/take`, {
            method: "POST",
            body: { count: n, note: $("#cgTakeNote").value.trim() },
          });
        } catch (e) {
          toast(e.message, "error");
          btn.disabled = false;
          return;
        }
        closeModal();
        toast(n >= total ? "已登记取材，笼位已清空" : `已登记取材，剩余 ${total - n} 只`);
        await cgLoad();
      });
      cnt.focus();
      cnt.select();
    },
  });
}

/* ------------------------------------------------ 清空笼位 */
function cgClearDialog(c) {
  openModal({
    title: `清空笼位 · ${c.code}`,
    body: `
      <div class="cg-danger-box">
        <b>确定清空这个笼位吗？</b>品系、只数、模型、日期、取材计划、饲养人与备注都会清掉，
        <b>「饲养与操作记录」也会一并清空且不可恢复</b>，笼位回到「空笼」。
        <br>当前：<b>${esc(c.strain)} ×${c.count} 只${c.model ? " · " + esc(c.model) : ""}</b>
      </div>`,
    footer: `<button class="btn btn-ghost" data-close>取消</button>
             <button class="btn btn-danger-solid" id="cgClearSave">确认清空</button>`,
    onMount: () => {
      const btn = $("#cgClearSave");
      if (!btn) return;
      btn.addEventListener("click", async () => {
        btn.disabled = true;
        try {
          await api(`/api/cages/${c.id}`, { method: "PUT", body: { status: "empty" } });
        } catch (e) {
          toast(e.message, "error");
          btn.disabled = false;
          return;
        }
        closeModal();
        toast("已清空笼位");
        await cgLoad();
      });
    },
  });
}
