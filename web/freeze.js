/* =========================================================================
   项目库统计程序 · 细胞冻存 / 抗体库
   -------------------------------------------------------------------------
   · 左侧「细胞冻存」「抗体库」对所有登录用户可见；
     **细胞冻存只有管理员和含「细胞」的账号能写**；
     **抗体库管理员 + 细胞 / 分子 / 病理 都能写**（2026-12-14 用户确定）。
   · 两个库共用同一套数据结构（后端 freeze_boxes.kind 区分）：
       细胞冻存 = 一格「有管 / 空闲」，动作 冻存 / 复苏
       抗体库   = 一格看**剩余体积**，动作 入库 / 取用（剩余 = Σ入库 − Σ取用）
     所以本文件只有一份实现，靠 FZ.kind / FZ.cfg 切换文案与格位渲染。
   · 一个盒子 = n_rows × n_cols 个格位（默认 9×9 ＝ 81 格），编号 1..N
   · 叠层卡片：顶部点一个盒子，它就抽到最上面完整展开，其余叠在下面只露标题条
   · 格位多选：在网格里**拖出一个矩形**框选，或 Ctrl/⌘ 点击逐个增减、
     Shift 点击从锚点矩形扩展；选完一次填信息，批量操作。
     **单击格子只是查看该格记录**，不会冒出批量操作条（2026-12-10 调整）
   · 搜索：按细胞名 / 抗体名列出**所有在库格位**（跨盒子），点结果直接跳到那一格
   · 存取记录可编辑 / 删除，后端每次都会按该格流水重算格位状态
     （抗体库按整格累计剩余体积，取到 0 自动回空闲）
   ========================================================================= */
"use strict";

const FZ = {
  kind: "cell",        // 当前视图：cell 细胞冻存 / ab 抗体库
  cfg: null,           // 文案与单位（FZ_UI 里取）
  meta: null,          // 后端 /api/freeze/boxes 返回的 meta（动作、来源等）
  boxes: [],
  summary: { boxes: 0, slots: 0, stored: 0, remain: 0 },
  actions: [],
  sources: [],        // 当前库的「来源」选项：细胞=人源…；抗体=宿主种属
  reactOpts: [],      // 抗体库：反应种属选项
  appOpts: [],        // 抗体库：应用选项（多选）
  active: 0,           // 当前展开（排在最上）的盒子 id
  sel: new Set(),      // 当前盒子被选中的格位号
  anchor: 0,           // Shift 扩展选择的锚点
  drag: null,          // 正在拖动框选：{start, moved, cols}
  searchKw: "",
  searchItems: [],
  searchBusy: false,
  searchSeq: 0,
  focusTimer: 0,       // 定位高亮的收尾定时器（连续点多次只留最后一个）
  dict: {},            // 字典：{简称小写 → 词条}，用于把简称映射成中文全称 / 来源
  dictList: [],        // 当前库的字典词条（有序）
  dictUsed: [],        // 当前库出现过的简称（含未登记的）
  dictSources: [],     // 字典里的来源选项（细胞=人源…；抗体=宿主种属）
};

/* 两类库的界面文案。后端 FREEZE_KINDS 里也有同一份（接口按 kind 返回），
   这里只放前端自己要用、且不需要等服务端就能画出来的那些。 */
const FZ_UI = {
  cell: {
    key: "cell",
    title: "细胞冻存",
    boxNoun: "冻存盒",
    itemNoun: "细胞",
    unit: "管",
    inLabel: "冻存",
    outLabel: "复苏",
    searchPh: "搜索细胞名",
    namePh: "如 HeLa / A549",
    passageLabel: "代次",
    passagePh: "如 P3",
    tankLabel: "液氮罐（可选）",
    tankPh: "例如 1 号罐",
    dictLabel: "细胞字典",
    dictFullLabel: "中文全称",
  },
  ab: {
    key: "ab",
    title: "抗体库",
    boxNoun: "抗体盒",
    itemNoun: "抗体",
    unit: "支",
    inLabel: "入库",
    outLabel: "取用",
    searchPh: "搜索抗体名",
    namePh: "如 Anti-GAPDH",
    passageLabel: "批号",
    passagePh: "如 GR3456789-1",
    tankLabel: "存放位置（可选）",
    tankPh: "例如 4℃ 冰箱 A 层",
    // 抗体库没有字典（一个抗体只占一格）
  },
};

// 历史流水里可能残留 take / discard（动作已停用），标签颜色保留，免得老记录没有样式
const FZ_TAG_CLASS = { freeze: "freeze", thaw: "thaw", take: "take", discard: "discard", in: "freeze", out: "thaw" };

function fzToday() {
  const d = new Date();
  const p = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`;
}

/* 体积展示：95 / 12.5 / 100，不带多余的 0（与后端 _fmt_vol 同口径） */
function fzVol(v) {
  const n = Number(v || 0);
  return String(Number(n.toFixed(2)));
}

/* 写入的是不是体积型库（抗体库） */
function fzIsVol(kind) {
  return (kind || FZ.kind) === "ab";
}

/* ------------------------------------------------ 字典（简称 → 中文全称 + 来源）
   格位 / 流水里只存简称（BMSC / A549…），中文全称与来源统一由字典提供：
     · 展示时按简称（忽略大小写）查字典，改一处字典全库立即生效；
     · 登记新流水时输入简称，自动提示中文全称并把来源选好；
     · 后端在字典保存来源时，也会同步写回该简称在库里的全部流水。 */
function fzKey(s) {
  return String(s || "").trim().toLowerCase();
}
function fzDictFor(name) {
  const key = fzKey(name);
  return key ? (FZ.dict[key] || null) : null;
}
function fzDictFull(name) {
  const e = fzDictFor(name);
  return (e && e.full_name) || "";
}
function fzApplyDict(list) {
  FZ.dictList = list || [];
  FZ.dict = {};
  FZ.dictList.forEach((e) => {
    const k = fzKey(e.code);
    if (k) FZ.dict[k] = e;
  });
}

/* ------------------------------------------------ 多选下拉（应用）
   原生 <select multiple> 又丑又难用（Ctrl 才能多选），这里做成
   「按钮 + 勾选面板」：按钮显示已选项，点开逐项勾，值从勾选框读。 */
function fzMultiHtml(id, opts, selected, disabled) {
  const sel = new Set(selected || []);
  const dis = disabled ? " disabled" : "";
  const text = opts.filter((o) => sel.has(o.key)).map((o) => o.label).join("、");
  return `<div class="fz-ms" id="${esc(id)}">
    <button type="button" class="input fz-ms-btn" data-ms-btn${dis}
      aria-haspopup="true" aria-expanded="false">
      <span class="fz-ms-text${text ? "" : " is-empty"}">${esc(text || "（不选）")}</span>
      <svg class="fz-ms-car" width="14" height="14" viewBox="0 0 24 24" fill="none"
        stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
        <path d="M6 9l6 6 6-6"/></svg>
    </button>
    <div class="fz-ms-menu" hidden>
      ${opts.map((o) => `<label class="fz-ms-opt" data-k="${esc(o.key)}">
        <input type="checkbox" value="${esc(o.key)}"${sel.has(o.key) ? " checked" : ""}${dis}>
        <span>${esc(o.label)}</span></label>`).join("")}
    </div>
  </div>`;
}

function fzBindMulti(root) {
  const scope = root || document;
  scope.querySelectorAll(".fz-ms").forEach((box) => {
    if (box.dataset.bound) return;
    box.dataset.bound = "1";
    const btn = box.querySelector("[data-ms-btn]");
    const menu = box.querySelector(".fz-ms-menu");
    const sync = () => {
      const picked = [...box.querySelectorAll("input:checked")].map((i) => {
        const lab = box.querySelector(`label[data-k="${i.value}"]`);
        return lab ? lab.textContent.trim() : i.value;
      });
      const t = box.querySelector(".fz-ms-text");
      if (!t) return;
      t.textContent = picked.join("、") || "（不选）";
      t.classList.toggle("is-empty", !picked.length);
    };
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      const wasOpen = !menu.hidden;
      document.querySelectorAll(".fz-ms-menu").forEach((m) => { m.hidden = true; });
      menu.hidden = wasOpen;
      btn.setAttribute("aria-expanded", String(!wasOpen));
    });
    menu.addEventListener("click", (e) => e.stopPropagation());
    box.querySelectorAll("input[type=checkbox]").forEach((i) => i.addEventListener("change", sync));
    sync();
  });
}

function fzMultiValue(id) {
  const box = $("#" + id);
  if (!box) return [];
  return [...box.querySelectorAll("input:checked")].map((i) => i.value);
}

function fzCloseMulti() {
  document.querySelectorAll(".fz-ms-menu").forEach((m) => { m.hidden = true; });
}

/* 写权限：
     · 管理员恒可
     · 细胞冻存 = 岗位含「细胞」
     · 抗体库   = 岗位含 细胞 / 分子 / 病理 任一
   ⚠️ 与后端 auth.can_edit_freeze / can_edit_ab 必须一致，改一处记得改另一处。 */
function fzCanEdit(kind) {
  if (isAdmin()) return true;
  const k = kind || FZ.kind;
  const mine = myPlatforms();
  if (k === "ab") return mine.some((p) => p === "cell" || p === "mol" || p === "path");
  return mine.includes("cell");
}

/* ------------------------------------------------ 主视图 */
async function fzView(root, kind) {
  const cfg = FZ_UI[kind] || FZ_UI.cell;
  FZ.kind = cfg.key;
  FZ.cfg = cfg;
  FZ.meta = null;
  const canWrite = fzCanEdit(cfg.key);
  root.innerHTML = `
    <div class="fz-page">
      <div class="fz-bar">
        <div class="fz-bar-info" id="fzBarInfo">加载中…</div>
        <div class="fz-bar-acts">
          <div class="fz-search-wrap">
            <input class="input fz-search-input" id="fzSearch" autocomplete="off"
              placeholder="${esc(cfg.searchPh)}" aria-label="${esc(cfg.searchPh)}">
            <button class="fz-search-clear" id="fzSearchClear" hidden title="清空搜索">×</button>
            <div class="fz-search-res" id="fzSearchRes" hidden></div>
          </div>
          <button class="btn btn-ghost btn-sm" id="fzReload">刷新</button>
          ${FZ.kind === "cell" ? `
          <button class="btn btn-ghost btn-sm" id="fzDictBtn"
            title="细胞字典：维护简称对应的中文全称和来源">${esc(cfg.dictLabel)}</button>` : ""}
          <button class="btn btn-primary btn-sm" id="fzCreateBox"${canWrite ? "" : " disabled"}
            title="${canWrite ? "新建一个" + esc(cfg.boxNoun) : "当前账号没有" + esc(cfg.title) + "的写权限"}">新建盒子</button>
        </div>
      </div>
      <div id="fzBoxes"><div class="loading">加载中…</div></div>
    </div>`;

  FZ.active = 0;
  FZ.sel = new Set();
  FZ.searchKw = "";
  FZ.searchItems = [];

  $("#fzReload").addEventListener("click", () => fzLoad(true));
  $("#fzCreateBox").addEventListener("click", fzNewBoxDialog);
  const dictBtn = $("#fzDictBtn");
  if (dictBtn) dictBtn.addEventListener("click", fzDictDialog);
  fzBindSearch();
  fzBindGlobal();
  await fzLoad();
}

VIEWS.freeze = (root) => fzView(root, "cell");
VIEWS.ab = (root) => fzView(root, "ab");

/* document 级监听只绑一次（拖动结束 / Esc 退出多选 / 点空白关搜索面板） */
function fzBindGlobal() {
  if (fzBindGlobal.done) return;
  fzBindGlobal.done = true;
  document.addEventListener("mouseup", () => fzEndDrag());
  document.addEventListener("keydown", (e) => {
    if (e.key !== "Escape") return;
    // 弹窗打开时 Esc 归弹窗管（关闭弹窗），这里别抢
    if ($("#modalRoot") && $("#modalRoot").innerHTML.trim()) return;
    if (FZ.sel.size) {
      FZ.sel = new Set();
      fzPaintSel();
    }
  });
  document.addEventListener("mousedown", (e) => {
    const wrap = document.querySelector(".fz-search-wrap");
    if (wrap && !wrap.contains(e.target)) fzCloseSearch();
    // 点空白处收起「应用」多选面板（点面板内部不关，交给它自己处理）
    if (!e.target.closest || !e.target.closest(".fz-ms")) fzCloseMulti();
  });
  // 窗口缩放会改变格子宽度 → 名字要重新量一次（防抖，别每帧都量 81 个）
  let fitT = 0;
  window.addEventListener("resize", () => {
    clearTimeout(fitT);
    fitT = setTimeout(fzFitCellNames, 140);
  });
}

async function fzLoad(notify = false) {
  const wrap = $("#fzBoxes");
  if (!wrap) return;
  wrap.innerHTML = '<div class="loading">加载中…</div>';
  const kind = FZ.kind;
  let d;
  try {
    d = (await api(`/api/freeze/boxes?kind=${encodeURIComponent(kind)}`)).data;
  } catch (e) {
    wrap.innerHTML = `<div class="empty"><p>${esc(e.message)}</p></div>`;
    return;
  }
  // 切换视图／异步返回竞态：回来的不是当前库就丢掉（否则会把冻存数据画进抗体库）
  if (d.kind && d.kind !== FZ.kind) return;
  FZ.meta = d.meta || null;
  FZ.boxes = d.boxes || [];
  FZ.summary = d.summary || { boxes: 0, slots: 0, stored: 0, remain: 0 };
  FZ.actions = d.actions || [];
  FZ.sources = d.sources || [];
  FZ.reactOpts = d.react_species || [];
  FZ.appOpts = d.applications || [];
  fzApplyDict(d.dict || []);
  // 盒子被删 / 换了一批 → 选中集合作废，免得批量操作打到别的盒子
  if (!FZ.boxes.some((b) => b.id === FZ.active)) {
    FZ.active = 0;
    FZ.sel = new Set();
  }
  if (FZ.active && FZ.sel.size) {
    const box = FZ.boxes.find((b) => b.id === FZ.active);
    const total = box ? box.n_rows * box.n_cols : 0;
    [...FZ.sel].forEach((s) => { if (s > total) FZ.sel.delete(s); });
  }
  const info = $("#fzBarInfo");
  if (info) {
    const cfg = FZ.cfg || FZ_UI[FZ.kind];
    const ro = fzCanEdit() ? "" : ' · <span class="fz-ro">只读</span>';
    const vol = fzIsVol()
      ? ` · 剩余总量 <b>${fzVol(FZ.summary.remain)}</b> μl`
      : "";
    info.innerHTML = `共 <b>${FZ.summary.boxes}</b> 个盒子 · <b>${FZ.summary.slots}</b> 个格位 · 在库 <b>${FZ.summary.stored}</b> ${cfg.unit}${vol}${ro}`;
  }
  fzRender();
  if (notify) toast("已刷新");
}

function fzRender() {
  const wrap = $("#fzBoxes");
  if (!wrap) return;
  if (!FZ.boxes.length) {
    const cfg = FZ.cfg || FZ_UI.cell;
    wrap.innerHTML = `
      <div class="card"><div class="card-body">
        <div class="empty"><p>还没有${esc(cfg.boxNoun)}${fzCanEdit() ? "，点右上角「新建盒子」开始" : ""}</p></div>
      </div></div>`;
    return;
  }
  if (!FZ.boxes.some((b) => b.id === FZ.active)) FZ.active = FZ.boxes[0].id;
  const active = FZ.boxes.find((b) => b.id === FZ.active);
  const others = FZ.boxes.filter((b) => b.id !== active.id);

  const tabs = FZ.boxes.length > 1 ? `
    <div class="fz-tabs">
      <span class="fz-tabs-label">选中显示</span>
      ${FZ.boxes.map((b) => `
        <button class="fz-tab${b.id === active.id ? " active" : ""}" data-tab="${b.id}"
          data-fzc="${esc(b.color || "blue")}" title="${esc(b.name)}">
          <span class="fz-dot" aria-hidden="true"></span>
          <span class="fz-tab-name">${esc(b.name)}</span>
          <span class="fz-tab-n">${b.used}/${b.total}</span>
        </button>`).join("")}
    </div>` : "";

  wrap.innerHTML = tabs + `
    <div class="fz-acc">
      ${fzActiveCardHtml(active)}
      ${others.map(fzFoldHtml).join("")}
    </div>`;

  $$("[data-tab]", wrap).forEach((el) => el.addEventListener("click", () => {
    if (Number(el.dataset.tab) === FZ.active) return;
    fzSwitch(Number(el.dataset.tab), el);
  }));
  $$("[data-open]", wrap).forEach((el) => el.addEventListener("click", () => {
    fzSwitch(Number(el.dataset.open), el);
  }));
  $$("[data-rename]", wrap).forEach((el) => {
    const b = FZ.boxes.find((x) => x.id === Number(el.dataset.rename));
    if (b) el.addEventListener("click", () => fzRenameDialog(b));
  });
  $$("[data-delbox]", wrap).forEach((el) => {
    const b = FZ.boxes.find((x) => x.id === Number(el.dataset.delbox));
    if (b) el.addEventListener("click", () => fzDeleteBox(b));
  });

  fzBindGrid(active);
  fzPaintSel();
  fzFitCellNames();      // 名字长的格子缩小字号，保证一行放得下
  fzWatchGrid();         // 布局定稿后（以及之后每次尺寸变化）再量一遍
}

/* 切换盒子：被点的那一条「抽出来，放到最前面」。
   —— 只动这一张卡片，其余折叠条原地不动（2026-12-11 用户要求）。
   做法是 FLIP：先量下被点元素的矩形，重绘后把新卡用 transform 摆回那个位置、
   再用 clip-path 只露一条宽，然后整体归位 + 揭示到全宽。
   ⚠️ 点顶部 tab 也要走这条，否则「点上面的盒子名」还是只会闪一下（用户反馈）。 */
function fzSwitch(id, fromEl) {
  if (!id) return;
  const reduce = !!(window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches);
  const fromRect = (!reduce && fromEl) ? fromEl.getBoundingClientRect() : null;
  const isFold = !!(fromEl && fromEl.classList.contains("fz-fold"));

  FZ.active = id;
  FZ.sel = new Set();
  fzRender();

  const card = document.querySelector("#fzBoxes .fz-box");
  if (!card) return;

  if (!fromRect) {
    if (reduce) return;               // 关掉动效的账号：直接换，不做任何过渡
    card.classList.add("fz-card-rise");
    setTimeout(() => card.classList.remove("fz-card-rise"), 480);
    return;
  }

  const to = card.getBoundingClientRect();
  if (!to.width || !fromRect.width) return;
  // 让卡片的左边缘先和被点元素对齐，再「从右往左抽出来」：
  // 只翻译 + clip-path 揭示，不做 scaleX（缩放会把格子压成一堆竖条纹，很脏）。
  // 先露出来的是卡片的左边那一截（盒子标题），再一点点展开。
  const dx = Math.round(fromRect.left - to.left);
  const clip0 = Math.max(0, Math.round(to.width - Math.min(fromRect.width, to.width)));
  // 抬起幅度：折叠条从卡堆里抽，抬得明显些；顶部 tab 只是原地展开，抬一点点就够
  const lift = isFold ? 18 : 8;
  card.style.zIndex = "50";           // 抽出来的那张要压住整叠
  const anim = card.animate([
    { transform: `translate(${dx}px, ${isFold ? -2 : 0}px)`,
      clipPath: `inset(0 ${clip0}px 0 0)`, opacity: .35 },
    { transform: `translate(${dx}px, -${lift}px)`,
      clipPath: `inset(0 ${clip0}px 0 0)`, opacity: 1, offset: .26 },
    { transform: `translate(${Math.round(dx * .45)}px, -${Math.round(lift * .55)}px)`,
      clipPath: `inset(0 ${Math.round(clip0 * .45)}px 0 0)`, opacity: 1, offset: .68 },
    { transform: "translate(0px, 0px)", clipPath: "inset(0 0px 0 0)", opacity: 1 },
  ], { duration: 540, easing: "cubic-bezier(.33, 0, .25, 1)" });
  const endSwitch = () => { card.style.zIndex = ""; };
  anim.onfinish = endSwitch;
  anim.oncancel = endSwitch;
}

/* 展开的那张：完整网格 */
function fzActiveCardHtml(box) {
  const canWrite = fzCanEdit();
  const cfg = FZ.cfg || FZ_UI.cell;
  const volMeta = fzIsVol()
    ? ` · 剩余 <b>${fzVol(box.remain_total)}</b> μl`
    : "";
  return `
    <div class="card fz-box" data-fzc="${esc(box.color || "blue")}">
      <div class="card-head">
        <div class="fz-box-title">
          <h3><span class="fz-box-dot" aria-hidden="true"></span>${esc(box.name)}</h3>
          <span class="fz-box-meta">已占用 <b>${box.used}</b> · 空闲 <b>${box.free}</b>${volMeta}${
            box.tank ? ` · ${esc(box.tank)}` : ""}</span>
        </div>
        <div class="fz-box-acts">
          ${canWrite ? `<button class="btn btn-ghost btn-sm" data-rename="${box.id}"
            title="修改盒子名称">改名</button>` : ""}
          ${isAdmin() ? `<button class="btn btn-danger btn-sm" data-delbox="${box.id}"
            title="删除这个盒子和它的全部记录">删除</button>` : ""}
        </div>
      </div>

      <div class="card-body tight">
        <div class="fz-grid-wrap" style="--cols:${box.n_cols};--rows:${box.n_rows}">
          <div class="fz-axis-corner" aria-hidden="true"></div>
          <div class="fz-axis-row" aria-hidden="true">${fzAxisNumsHtml(box.n_cols)}</div>
          <div class="fz-axis-col" aria-hidden="true">${fzAxisNumsHtml(box.n_rows)}</div>
          <div class="fz-grid${fzIsVol() ? " fz-grid-vol" : ""}" style="--cols:${box.n_cols}">
            ${fzCellsHtml(box)}
          </div>
        </div>
      </div>

      ${canWrite ? `
      <div class="fz-selbar" id="fzSelBar" hidden>
        <span class="fz-selbar-n">已选 <b id="fzSelCount">0</b> 格</span>
        <span class="fz-selbar-hint">拖动框选，或 Ctrl / ⌘ 点击逐个增减（单击格子只是查看记录）</span>
        <div class="fz-selbar-acts">
          <button class="btn btn-green btn-sm" id="fzSelFreeze">批量${cfg.inLabel}</button>
          <button class="btn btn-primary btn-sm" id="fzSelThaw">批量${cfg.outLabel}</button>
          <button class="btn btn-ghost btn-sm" id="fzSelClear">取消选择</button>
        </div>
      </div>` : ""}
    </div>`;
}

/* 折叠着的盒子：竖着的一条，跟展开的卡片并排（横向手风琴）。
   点它 → 它横向展开成最前面那张大卡，原来那张缩成一条。
   （2026-12-11：原来是把其余盒子一条条横铺在卡片下面，盒子一多就全堆到页面底部；
     现在并排放在右边，整行铺满宽度。名字竖排，去掉「点开」两个字。） */
function fzFoldHtml(box, i) {
  const vol = fzIsVol() ? ` · ${fzVol(box.remain_total)}μl` : "";
  return `
    <button class="fz-fold" data-open="${box.id}" data-fzc="${esc(box.color || "blue")}"
      style="z-index:${20 - i}" title="展开 ${esc(box.name)}">
      <span class="fz-fold-dot" aria-hidden="true"></span>
      <span class="fz-fold-name">${esc(box.name)}</span>
      <span class="fz-fold-meta">${box.used}/${box.total}${vol}</span>
    </button>`;
}

/* 网格横纵坐标表头（列号 / 行号，1 起）：一列一个数字 */
function fzAxisNumsHtml(n) {
  const cnt = Math.max(1, Number(n) || 9);
  return Array.from({ length: cnt }, (_, i) => `<span class="fz-axis-num">${i + 1}</span>`).join("");
}

function fzCellsHtml(box) {
  const vol = fzIsVol();
  const cols = Math.max(1, Number(box.n_cols) || 9);
  return (box.slots || []).map((s) => {
    const on = s.status === "stored";
    const name = s.cell_name || "";
    const full = fzDictFull(name);
    const sel = FZ.sel.has(s.slot_no) ? " is-sel" : "";
    // 行列坐标（1 起）：鼠标悬停 / 格子详情标题都能直接看到是第几行第几列
    const row = Math.floor((s.slot_no - 1) / cols) + 1;
    const col = ((s.slot_no - 1) % cols) + 1;
    const pos = `第 ${row} 行第 ${col} 列`;
    if (vol) {
      // 抗体库：编号在左上，抗体名贴右上（长名省略），**剩余体积居中放大** —— 一格主要就看这个数
      const remain = on ? fzVol(s.remaining) : "";
      const low = on && Number(s.remaining) <= 10 ? " low" : "";
      const label = `第 ${s.slot_no} 格（${pos}） · ${on ? `剩余 ${remain} μl` : "空闲"}${name ? " · " + name : ""}${on && full ? "（" + full + "）" : ""}`;
      return `<button class="fz-cell fz-cell-vol${on ? " is-on" : ""}${low}${sel}" data-box="${box.id}"
        data-slot="${s.slot_no}" aria-label="${esc(label)}" title="${esc(label)}">
        <span class="fz-no">${s.slot_no}</span>
        ${on ? `<span class="fz-vol"><b>${esc(remain)}</b><i>μl</i></span>` : ""}
        ${on && name ? `<span class="fz-cell-name">${esc(name)}</span>` : ""}
      </button>`;
    }
    const label = `第 ${s.slot_no} 格（${pos}） · ${on ? "在库" : "空闲"}${name ? " · " + name : ""}${on && full ? "（" + full + "）" : ""}`;
    return `<button class="fz-cell${on ? " is-on" : ""}${sel}" data-box="${box.id}"
      data-slot="${s.slot_no}" aria-label="${esc(label)}" title="${esc(label)}">
      <span class="fz-no">${s.slot_no}</span>
      ${on && name ? `<span class="fz-cell-name">${esc(name)}</span>` : ""}
    </button>`;
  }).join("");
}

/* ------------------------------------------------ 多选（拖动 / Ctrl / Shift） */
function fzBindGrid(box) {
  const grid = document.querySelector("#fzBoxes .fz-grid");
  if (!grid) return;
  const selBar = $("#fzSelBar");
  if (selBar) {
    const bf = $("#fzSelFreeze");
    const bt = $("#fzSelThaw");
    const bc = $("#fzSelClear");
    // ⚠️ 动作 key 必须跟着库种类走：细胞是 freeze/thaw，抗体是 in/out。
    //    以前这里硬编码 freeze/thaw，抗体库点「批量取用」会被后端当成非法动作。
    const inAct = (FZ.actions[0] || {}).key || "freeze";
    const outAct = (FZ.actions[1] || {}).key || "thaw";
    if (bf) bf.addEventListener("click", () => fzBatchDialog(inAct));
    if (bt) bt.addEventListener("click", () => fzBatchDialog(outAct));
    if (bc) bc.addEventListener("click", () => {
      FZ.sel = new Set();
      fzPaintSel();
    });
  }
  if (!fzCanEdit()) {
    // 只读账号：不参与框选，点击仍是看记录
    grid.addEventListener("click", (e) => {
      const cell = e.target.closest(".fz-cell");
      if (cell) fzOpenSlot(box.id, Number(cell.dataset.slot));
    });
    return;
  }

  grid.addEventListener("mousedown", (e) => {
    const cell = e.target.closest(".fz-cell");
    if (!cell) return;
    const slot = Number(cell.dataset.slot);
    e.preventDefault();               // 别让浏览器把格子当文字选中
    if (e.ctrlKey || e.metaKey) {
      fzToggleSlot(slot);
      FZ.anchor = slot;
      return;
    }
    if (e.shiftKey && FZ.anchor) {
      FZ.sel = new Set(fzRectSlots(box.n_cols, FZ.anchor, slot));
      fzPaintSel();
      return;
    }
    FZ.anchor = slot;
    FZ.drag = { start: slot, moved: false, cols: box.n_cols };
    // ⚠️ 这里**不要**立刻把起点设成选中：否则单击一下就冒出批量操作条，
    //    等于「点一下看个记录」都要被批量菜单挡一道。
    //    选中只在「拖动离开起点」或「Ctrl / ⌘ 点击」时才出现。
  });

  grid.addEventListener("mouseover", (e) => {
    if (!FZ.drag) return;
    const cell = e.target.closest(".fz-cell");
    if (!cell) return;
    const slot = Number(cell.dataset.slot);
    if (slot !== FZ.drag.start) FZ.drag.moved = true;
    FZ.sel = new Set(fzRectSlots(FZ.drag.cols, FZ.drag.start, slot));
    fzPaintSel();
  });
}

function fzEndDrag() {
  const d = FZ.drag;
  if (!d) return;
  FZ.drag = null;
  if (d.moved) return;                  // 框选结束，保留选中
  // 没挪动 = 单击（且没按 Ctrl / Shift 修饰键）：
  //   单击的唯一语义就是「看这一格」——清掉之前的选择退出批量模式，打开存取记录。
  //   ⚠️ 别再把单击做成「切换选中」：那样想查看记录得先退出多选，很别扭。
  if (FZ.sel.size) {
    FZ.sel = new Set();
    fzPaintSel();
  }
  const box = FZ.boxes.find((b) => b.id === FZ.active);
  fzOpenSlot(box ? box.id : FZ.active, d.start);
}

/* 矩形范围：两格之间按行列围出的所有格位（同一行时就是首尾之间的一串） */
function fzRectSlots(cols, a, b) {
  const n = Math.max(1, Number(cols) || 9);
  const ra = Math.floor((a - 1) / n), ca = (a - 1) % n;
  const rb = Math.floor((b - 1) / n), cb = (b - 1) % n;
  const r1 = Math.min(ra, rb), r2 = Math.max(ra, rb);
  const c1 = Math.min(ca, cb), c2 = Math.max(ca, cb);
  const out = [];
  for (let r = r1; r <= r2; r++) {
    for (let c = c1; c <= c2; c++) out.push(r * n + c + 1);
  }
  return out;
}

function fzToggleSlot(slot) {
  if (FZ.sel.has(slot)) FZ.sel.delete(slot);
  else FZ.sel.add(slot);
  fzPaintSel();
}

function fzPaintSel() {
  $$("#fzBoxes .fz-cell").forEach((el) => {
    el.classList.toggle("is-sel", FZ.sel.has(Number(el.dataset.slot)));
  });
  const bar = $("#fzSelBar");
  if (!bar) return;
  bar.hidden = FZ.sel.size === 0;
  const num = $("#fzSelCount");
  if (num) num.textContent = String(FZ.sel.size);
}

/* 名字自适应宽度：名字长就把字号往下缩，保证**一行放得下**；
   放得下时保持默认字号不动。格子宽度会变（切盒子 / 拉窗口），所以要重算。
   抗体库的荧光标签给一个更高的下限（9.5px）：抗体名普遍比细胞名长，
   再往下缩就糊成一团了，宁可早点用省略号（完整名字在 title 里）。 */
function fzFitCellNames() {
  const grid = document.querySelector("#fzBoxes .fz-grid");
  if (!grid) return;
  const gw = grid.querySelectorAll(".fz-cell-name").length ? grid.clientWidth : 0;
  // 同一张网格、宽度没变就不再重复量（fzRender 后同步量一次，ResizeObserver 回调这次直接跳过）。
  // ⚠️ 必须按「网格宽度」做缓存：渲染换新网格节点后 dataset 是空的，自然会重新量。
  if (gw && grid.dataset.fitW === String(gw)) return;
  const names = $$("#fzBoxes .fz-cell-name");
  if (!names.length) { grid.dataset.fitW = String(gw); return; }
  // ★ 用 canvas.measureText 量文字宽度（2026-12-16 性能优化）：
  //   原来对 81 个格子逐个 Range.getBoundingClientRect / 读 clientWidth / 写 font-size，
  //   交替触发布局，单次 fzRender 光这一项就要 ~18ms，切换盒子就卡一下。
  //   现在字体样式整张网格读一次，文字宽度用 canvas 量（纯计算、不触发布局），
  //   所有 font-size 写完后只发生一次排版。
  for (const el of names) el.style.fontSize = "";      // 回默认字号（避免上次缩过的内联值干扰）
  const baseCs = getComputedStyle(names[0]);
  const baseFs = parseFloat(baseCs.fontSize) || 12;
  const cv = fzFitCellNames._cv || (fzFitCellNames._cv = document.createElement("canvas"));
  const ctx = cv.getContext("2d");
  ctx.font = `${baseCs.fontWeight || 500} ${baseFs}px ${baseCs.fontFamily || "sans-serif"}`;
  // 同一网格里每个格子的宽高一致，读一次即可（省掉 80 次布局读取）
  const cellW = (names[0].parentElement && names[0].parentElement.clientWidth) || 0;
  const plan = [];
  for (const el of names) {
    const cell = el.parentElement;
    if (!cell) continue;
    const isVol = cell.classList.contains("fz-cell-vol");
    const PAD = isVol ? 10 : 12;                       // 气泡左右内边距合计（抗体库 1px 5px，冻存 1px 6px）
    const MIN_FS = isVol ? 9.5 : 8;
    // 气泡的 max-width 就是 padding box 宽减 8（见 styles.css）；再留 4px 余量，
    // 否则文字宽度正好等于内容宽时，居中文本会因亚像素取整两头被裁掉（如 Tca-8113 少个 T）
    const avail = (cellW || cell.clientWidth) - 8 - PAD - 4;
    if (avail <= 6) continue;
    const text = el.textContent || "";
    if (!text) continue;
    const tw = ctx.measureText(text).width;
    if (tw <= avail) continue;                         // 放得下 → 维持默认字号（已复位）
    const fs = Math.max(MIN_FS, Math.min(baseFs, baseFs * avail / tw));
    plan.push({ el, fs });
  }
  for (const p of plan) p.el.style.fontSize = `${p.fs.toFixed(2)}px`;
  grid.dataset.fitW = String(gw);
}

/* 网格尺寸一变就重量名字（首次渲染时布局还没定，量早了会误缩字号）。
   ResizeObserver 在布局完成后回调，正好解决这个问题；窗口缩放也一并覆盖。 */
function fzWatchGrid() {
  const grid = document.querySelector("#fzBoxes .fz-grid");
  if (!grid) return;
  if (fzWatchGrid.grid === grid && fzWatchGrid.ro) return;
  if (fzWatchGrid.ro) fzWatchGrid.ro.disconnect();
  fzWatchGrid.grid = grid;
  fzWatchGrid.ro = new ResizeObserver(() => fzFitCellNames());
  fzWatchGrid.ro.observe(grid);
}

/* ------------------------------------------------ 批量操作（冻存/复苏 · 入库/取用） */
function fzBatchDialog(action) {
  const slots = [...FZ.sel].sort((a, b) => a - b);
  if (!slots.length) return;
  const box = FZ.boxes.find((b) => b.id === FZ.active);
  if (!box) return;
  const cfg = FZ.cfg || FZ_UI.cell;
  const vol = fzIsVol();
  const isIn = action === "freeze" || action === "in";     // 冻存 / 入库 = 往格子里放
  const actionLabel = isIn ? cfg.inLabel : cfg.outLabel;
  const preview = slots.length > 12
    ? slots.slice(0, 12).join("、") + ` … 共 ${slots.length} 格`
    : slots.join("、");
  const sourceOpts = ['<option value="">（不填）</option>'].concat(
    FZ.sources.map((s) => `<option value="${esc(s.key)}">${esc(s.label)}</option>`)
  ).join("");

  openModal({
    title: `批量${actionLabel} · ${slots.length} 格`,
    wide: true,
    body: `
      <div class="fz-batch-slots">格位：${esc(preview)}</div>
      <div class="fz-form">
        <div class="fz-row2">
          <div class="field"><label>日期</label>
            <input class="input" type="date" id="fzBDate" value="${fzToday()}"></div>
          <div class="field"><label>${esc(cfg.itemNoun)}名称${isIn || !vol ? "" : ' <span style="color:var(--text3);font-weight:400">（可不填）</span>'}</label>
            <div class="fz-ac">
              <input class="input" id="fzBCell" placeholder="${esc(cfg.namePh)}" maxlength="60" autocomplete="off">
              <div class="fz-ac-menu" id="fzBAcMenu" hidden></div>
            </div>
            <div class="fz-dict-hint" id="fzBDictHint" hidden></div></div>
        </div>
        <div class="fz-row2">
          <div class="field"><label>${esc(cfg.passageLabel)}</label>
            <input class="input" id="fzBPassage" placeholder="${esc(cfg.passagePh)}" maxlength="20"></div>
          <div class="field"><label>${vol ? "宿主种属" : "来源"}</label>
            <select class="select" id="fzBSource">${sourceOpts}</select></div>
        </div>
        ${vol ? `
        <div class="fz-row2">
          <div class="field"><label>反应种属（可多选）</label>
            ${fzMultiHtml("fzBReact", FZ.reactOpts, [])}</div>
          <div class="field"><label>应用（可多选）</label>
            ${fzMultiHtml("fzBApps", FZ.appOpts, [])}</div>
        </div>` : ""}
        <div class="fz-row2">
          ${vol ? `<div class="field"><label>${isIn ? "入库" : "取用"}体积（μl）</label>
            <input class="input" id="fzBVolume" type="number" min="0" step="0.1"
              placeholder="每格${isIn ? "入库" : "取用"}多少 μl" inputmode="decimal"></div>` : ""}
          ${!isIn && !vol ? `<div class="field"><label>活率</label>
            <input class="input" id="fzBViability" placeholder="如 92%" maxlength="20"></div>` : ""}
          <div class="field"><label>操作人</label>
            <input class="input" id="fzBPerson" value="${esc(personLabel(state.me))}" maxlength="40"></div>
        </div>
        <div class="field" style="margin-top:12px"><label>说明</label>
          <input class="input" id="fzBNote" placeholder="可不填" maxlength="120"></div>
      </div>
      <p class="fz-hint">${isIn
        ? `这些格子里已经有${esc(cfg.itemNoun)}的会自动跳过，不会覆盖原来的记录。`
        : vol
          ? "格子里剩余体积不够这次取用量的会自动跳过，不会记成负数。"
          : "本来就是空的格子会自动跳过，不会有副作用。"}</p>`,
    footer: `<button class="btn btn-ghost" data-close>取消</button>
             <button class="btn btn-primary" id="fzBSubmit">写入 ${slots.length} 格</button>`,
    onMount: () => {
      fzBindMulti($("#modalRoot"));
      fzBindDictAuto("#fzBCell", "#fzBDictHint", "#fzBSource", true);
      fzBindCellAutoComplete("#fzBCell", "#fzBAcMenu");
      const btn = $("#fzBSubmit");
      if (btn) btn.addEventListener("click", () => fzSubmitBatch(action, slots, box.id));
      const cell = $("#fzBCell");
      if (cell) cell.focus();
    },
  });
}

async function fzSubmitBatch(action, slots, boxId) {
  const cfg = FZ.cfg || FZ_UI.cell;
  const vol = fzIsVol();
  const payload = {
    box_id: boxId,
    slots,
    action,
    ev_date: $("#fzBDate").value,
    cell_name: $("#fzBCell").value.trim(),
    passage: $("#fzBPassage").value.trim(),
    source: $("#fzBSource").value,
    viability: $("#fzBViability") ? $("#fzBViability").value.trim() : "",
    person: $("#fzBPerson").value.trim(),
    note: $("#fzBNote").value.trim(),
  };
  if (vol) {
    payload.volume = $("#fzBVolume") ? $("#fzBVolume").value.trim() : "";
    payload.react_species = fzMultiValue("fzBReact");
    payload.applications = fzMultiValue("fzBApps");
  }
  if ((action === "freeze" || action === "in") && !payload.cell_name) {
    toast(`${cfg.inLabel}要填${cfg.itemNoun}名称`, "error");
    $("#fzBCell").focus();
    return;
  }
  if (vol && !(Number(payload.volume) > 0)) {
    toast("请填写体积（μl）", "error");
    $("#fzBVolume").focus();
    return;
  }
  const btn = $("#fzBSubmit");
  if (btn) btn.disabled = true;
  let d;
  try {
    d = (await api("/api/freeze/events/batch", { method: "POST", body: payload })).data;
  } catch (e) {
    toast(e.message, "error");
    if (btn) btn.disabled = false;
    return;
  }
  closeModal();
  FZ.sel = new Set();
  await fzLoad();
  const added = d.added || [], skipped = d.skipped || [], short = d.short || [];
  if (skipped.length || short.length) {
    const txt = (list) => list.length > 20
      ? list.slice(0, 20).join("、") + ` … 共 ${list.length} 格`
      : list.join("、");
    const parts = [`<p>已写入 <b>${added.length}</b> 格${
      skipped.length ? `，跳过 <b>${skipped.length}</b> 格` : ""}${
      short.length ? `，体积不足 <b>${short.length}</b> 格` : ""}。</p>`];
    if (skipped.length) {
      parts.push(`<p class="fz-hint">跳过的格位：${esc(txt(skipped))}</p>
       <p class="fz-hint">${(action === "freeze" || action === "in")
         ? `这些格子里原本就有${cfg.itemNoun}，为免覆盖已跳过；要改请点开那一格单独处理。`
         : `这些格子原本是空的，没有可${cfg.outLabel}的${cfg.itemNoun}。`}</p>`);
    }
    if (short.length) {
      parts.push(`<p class="fz-hint">体积不足：${esc(txt(short))}</p>
       <p class="fz-hint">这些格子的剩余体积不够本次取用量，已跳过；取用量可以按格单独改小。</p>`);
    }
    alertDialog("部分格位已跳过", parts.join(""));
  } else {
    toast(`已写入 ${added.length} 格`);
  }
}

/* ------------------------------------------------ 搜索细胞名 */
function fzBindSearch() {
  const input = $("#fzSearch");
  const clear = $("#fzSearchClear");
  if (!input) return;
  let timer = 0;
  input.addEventListener("input", () => {
    const kw = input.value.trim();
    FZ.searchKw = kw;
    if (clear) clear.hidden = !kw;      // 清空按钮跟手出现，不等防抖结束
    clearTimeout(timer);
    if (!kw) {
      FZ.searchItems = [];
      fzRenderSearch();
      return;
    }
    timer = setTimeout(() => fzDoSearch(kw), 280);
  });
  input.addEventListener("focus", () => { if (FZ.searchKw) fzRenderSearch(); });
  if (clear) clear.addEventListener("click", () => {
    clearTimeout(timer);                // 防抖中的搜索别再发出去
    FZ.searchSeq++;                     // 丢弃已发出但还没回来的结果
    FZ.searchBusy = false;
    input.value = "";
    FZ.searchKw = "";
    FZ.searchItems = [];
    fzRenderSearch();
    input.focus();
  });
  fzRenderSearch();
}

async function fzDoSearch(kw) {
  const seq = ++FZ.searchSeq;
  const kind = FZ.kind;
  FZ.searchBusy = true;
  fzRenderSearch();
  try {
    const d = (await api("/api/freeze/search?q=" + encodeURIComponent(kw)
      + "&kind=" + encodeURIComponent(kind))).data;
    if (seq !== FZ.searchSeq) return;     // 有更新的输入，丢弃这次结果
    FZ.searchItems = d.items || [];
  } catch (e) {
    if (seq !== FZ.searchSeq) return;
    FZ.searchItems = [];
    toast(e.message, "error");
  } finally {
    if (seq === FZ.searchSeq) {
      FZ.searchBusy = false;
      fzRenderSearch();
    }
  }
}

function fzRenderSearch() {
  const res = $("#fzSearchRes");
  const clear = $("#fzSearchClear");
  if (!res) return;
  if (clear) clear.hidden = !FZ.searchKw;
  if (!FZ.searchKw) {
    res.hidden = true;
    res.innerHTML = "";
    return;
  }
  res.hidden = false;
  if (FZ.searchBusy) {
    res.innerHTML = `<div class="fz-sr-empty">搜索中…</div>`;
    return;
  }
  const items = FZ.searchItems;
  if (!items.length) {
    res.innerHTML = `<div class="fz-sr-empty">没有找到在库的「${esc(FZ.searchKw)}」</div>`;
    return;
  }
  const vol = fzIsVol();
  res.innerHTML = `
    <div class="fz-sr-head">找到 <b>${items.length}</b> 个在库格位</div>
    <div class="fz-sr-list">
      ${items.map((it) => `
        <button class="fz-sr" data-gobox="${it.box_id}" data-goslot="${it.slot_no}">
          <span class="fz-sr-cell">${esc(it.cell_name)}${it.full_name ? `<span class="fz-sr-full">${esc(it.full_name)}</span>` : ""}</span>
          ${vol ? `<span class="fz-sr-vol">剩余 <b>${fzVol(it.remaining)}</b> μl</span>` : ""}
          <span class="fz-sr-meta">
            <b>${esc(it.box_name)}</b> · 第 ${it.slot_no} 格${
              it.passage ? " · " + esc(it.passage) : ""}${
              it.source_label ? " · " + esc(it.source_label) : ""}${
              it.date ? " · " + esc(it.date) : ""}
          </span>
        </button>`).join("")}
    </div>`;
  $$("[data-gobox]", res).forEach((el) => el.addEventListener("click", () => {
    const bid = Number(el.dataset.gobox);
    const slot = Number(el.dataset.goslot);
    FZ.active = bid;
    FZ.sel = new Set();
    FZ.searchKw = "";
    FZ.searchItems = [];
    const input = $("#fzSearch");
    if (input) input.value = "";
    fzRenderSearch();
    fzRender();
    // ★ 不直接弹窗：先让用户「看见」这一格在网格的哪个位置（2026-12-14 用户要求）。
    //   弹窗一盖就把网格挡住了，反而不知道在哪；点格子再打开详情。
    fzFocusCell(bid, slot);
  }));
}

/* 把某一格滚到视野中间并做一次「聚焦放大」，让人一眼知道它在哪个盒子第几位。 */
function fzFocusCell(bid, slot) {
  const el = $(`#fzBoxes .fz-cell[data-box="${Number(bid)}"][data-slot="${Number(slot)}"]`);
  if (!el) return false;
  el.scrollIntoView({ block: "center", inline: "center", behavior: "smooth" });
  clearTimeout(FZ.focusTimer);
  const box = FZ.boxes.find((b) => b.id === Number(bid));
  toast(`已定位：${box ? box.name : ""} · 第 ${slot} 格`);
  // 等滚动差不多到位再起动画，否则滚动途中就播完了，等于没看见。
  // 同一格连点两次也要重播：先摘类、强制重排、再挂上。
  setTimeout(() => {
    el.classList.remove("is-focus");
    void el.offsetWidth;
    el.classList.add("is-focus");
  }, 320);
  FZ.focusTimer = setTimeout(() => el.classList.remove("is-focus"), 320 + 2600);
  return true;
}

function fzCloseSearch() {
  FZ.searchKw = "";
  FZ.searchItems = [];
  const input = $("#fzSearch");
  if (input) input.value = "";
  fzRenderSearch();
}

/* ------------------------------------------------ 单格：存取记录 */
async function fzFetchSlot(boxId, slotNo) {
  try {
    const [rd, re] = await Promise.all([
      api(`/api/freeze/boxes/${boxId}`),
      api(`/api/freeze/events?box=${boxId}&slot=${slotNo}`),
    ]);
    return { box: rd.data.box, events: re.data.events || [] };
  } catch (e) {
    toast(e.message, "error");
    return null;
  }
}

/* 纯渲染：算出弹窗的标题 / 主体 / 页脚。
   「打开弹窗」和「就地刷新」共用同一份模板，两处结构才不会走样。 */
function fzSlotHtml(box, slotNo, events, editEv) {
  const cur = (box.slots || []).find((s) => s.slot_no === slotNo) || { status: "", cell_name: "", remaining: 0 };
  const on = cur.status === "stored";
  const curDict = fzDictFor(cur.cell_name);
  const curFull = (curDict && curDict.full_name) || cur.full_name || "";
  const curSrcLabel = (curDict && curDict.source_label) || "";
  const canWrite = fzCanEdit();
  const cfg = FZ.cfg || FZ_UI.cell;
  const vol = fzIsVol();
  const editing = !!editEv;
  const ev = editEv || {};

  // 历史记录里可能还有已停用的「取用 / 废弃」（2026-12-10 晚删除这两个动作）。
  // 编辑这类老记录时下拉必须临时保留它并提示改选，否则选不出原值、保存也会被后端拒。
  const legacyAct = editing && !FZ.actions.some((a) => a.key === ev.action);
  const inKey = FZ.actions[0] ? FZ.actions[0].key : "freeze";
  const outKey = FZ.actions[1] ? FZ.actions[1].key : "thaw";
  const actionOpts = (legacyAct
    ? `<option value="${esc(ev.action)}" selected>${esc(ev.action_label || ev.action)}（请改选）</option>`
    : "") + FZ.actions.map((a) => {
    const dflt = editing
      ? (!legacyAct && a.key === ev.action)
      : (on ? a.key === outKey : a.key === inKey);
    return `<option value="${esc(a.key)}"${dflt ? " selected" : ""}>${esc(a.label)}</option>`;
  }).join("");

  // 抗体库：默认动作（新记录：在库→取用 / 空闲→入库；编辑：沿用原动作）
  const initAct = editing ? (legacyAct ? "" : ev.action) : (on ? outKey : inKey);
  // ★ 抗体库详情分两块（2026-12-16 用户要求）：
  //   · 第一部分「抗体固有属性」：名称 / 批号 / 宿主种属 / 反应种属 / 应用 / 说明，
  //     **只有入库时可填写**；取用时整块只读，显示该抗体最近一次入库的信息；
  //   · 第二部分「操作属性」：动作 / 日期 / 体积 / 操作人，一直可填写。
  const lockProps = vol && initAct !== inKey;
  const lastIn = vol ? (events.find((e) => e.action === "in") || {}) : {};
  const base = (vol && !editing) ? lastIn : {};
  const pCell = lockProps
    ? (lastIn.cell_name || (editing ? ev.cell_name : cur.cell_name) || "")
    : ((editing ? ev.cell_name : cur.cell_name) || "");
  const pPassage = lockProps
    ? (lastIn.passage || (editing ? ev.passage : "") || "")
    : ((ev.passage || base.passage || "") || "");
  const pSource = lockProps
    ? (lastIn.source || (editing ? ev.source : "") || "")
    : ((ev.source || base.source || "") || "");
  const reactSel = lockProps
    ? (lastIn.react_species || (editing ? ev.react_species : []) || [])
    : ((ev.react_species && ev.react_species.length) ? ev.react_species : (base.react_species || []));
  const appsSel = lockProps
    ? (lastIn.applications || (editing ? ev.applications : []) || [])
    : ((ev.applications && ev.applications.length) ? ev.applications : (base.applications || []));
  const pNote = lockProps
    ? (lastIn.note || (editing ? ev.note : "") || "")
    : ((editing ? ev.note : "") || "");
  // 取用时被锁定的固有属性快照：动作从入库切回取用时就靠它把整块内容还原
  if (vol) {
    FZ.abBase = {
      cell: lastIn.cell_name || (editing ? ev.cell_name : cur.cell_name) || "",
      passage: lastIn.passage || (editing ? ev.passage : "") || "",
      source: lastIn.source || (editing ? ev.source : "") || "",
      react: (lastIn.react_species || (editing ? ev.react_species : []) || []).slice(),
      apps: (lastIn.applications || (editing ? ev.applications : []) || []).slice(),
      note: lastIn.note || (editing ? ev.note : "") || "",
    };
  }
  const sourceOpts = ['<option value="">（不填）</option>'].concat(
    FZ.sources.map((s) => `<option value="${esc(s.key)}"${
      s.key === pSource ? " selected" : ""}>${esc(s.label)}</option>`)
  ).join("");
  const disAttr = lockProps ? " disabled" : "";

  const body = `
    <div class="fz-slot-head">
      <span class="fz-flag${on ? " on" : ""}">${on ? "在库" : "空闲"}</span>
      ${on && cur.cell_name ? `<span class="fz-slot-cell">${esc(cur.cell_name)}${curFull ? `<span class="fz-slot-full">${esc(curFull)}</span>` : ""}${curSrcLabel ? `<span class="fz-src">${esc(curSrcLabel)}</span>` : ""}</span>` : ""}
      ${vol ? `<span class="fz-slot-rem${on ? " on" : ""}">剩余 <b>${fzVol(cur.remaining)}</b> μl</span>` : ""}
      ${editing ? '<span class="fz-editing">正在修改一条记录</span>' : ""}
      <span class="fz-slot-tip">共 ${events.length} 条记录</span>
    </div>

    ${canWrite ? (vol ? `
    <div class="fz-form fz-form-ab">
      <div class="fz-form-sec${lockProps ? " is-locked" : ""}" id="fzEvPropsSec">
        <div class="fz-sec-head">
          <span class="fz-sec-title">抗体</span>
          <span class="fz-sec-acts" id="fzEvPropsActs">
            <button type="button" class="btn btn-ghost btn-sm" id="fzEvPropsEdit"${lockProps ? "" : " hidden"}>编辑</button>
            <button type="button" class="btn btn-primary btn-sm" id="fzEvPropsSave" hidden>保存</button>
            <button type="button" class="btn btn-ghost btn-sm" id="fzEvPropsCancel" hidden>取消</button>
          </span>
        </div>
        <div class="fz-row2">
          <div class="field"><label>抗体名称</label>
            <input class="input" id="fzEvCell" value="${esc(pCell)}"
              placeholder="${esc(cfg.namePh)}" maxlength="60"${disAttr}></div>
          <div class="field"><label>批号</label>
            <input class="input" id="fzEvPassage" value="${esc(pPassage)}"
              placeholder="${esc(cfg.passagePh)}" maxlength="20"${disAttr}></div>
        </div>
        <div class="fz-row2">
          <div class="field"><label>宿主种属</label>
            <select class="select" id="fzEvSource"${disAttr}>${sourceOpts}</select></div>
          <div class="field"><label>反应种属（可多选）</label>
            ${fzMultiHtml("fzEvReact", FZ.reactOpts, reactSel, lockProps)}</div>
        </div>
        <div class="fz-row2">
          <div class="field"><label>应用（可多选）</label>
            ${fzMultiHtml("fzEvApps", FZ.appOpts, appsSel, lockProps)}</div>
          <div class="field"><label>说明</label>
            <input class="input" id="fzEvNote" value="${esc(pNote)}"
              placeholder="可不填" maxlength="120"${disAttr}></div>
        </div>
      </div>
      <div class="fz-form-sec" id="fzEvOpSec">
        <div class="fz-sec-head">
          <span class="fz-sec-title">操作</span>
        </div>
        <div class="fz-row2">
          <div class="field"><label>动作</label>
            <select class="select" id="fzEvAction">${actionOpts}</select></div>
          <div class="field"><label>日期</label>
            <input class="input" type="date" id="fzEvDate" value="${esc(ev.date || fzToday())}"></div>
        </div>
        <div class="fz-row2">
          <div class="field"><label>体积（μl）</label>
            <input class="input" id="fzEvVolume" type="number" min="0" step="0.1" inputmode="decimal"
              value="${esc(editing ? fzVol(ev.volume) : "")}"
              placeholder="${on ? `剩余 ${fzVol(cur.remaining)} μl` : "如 100"}"></div>
          <div class="field"><label>操作人</label>
            <input class="input" id="fzEvPerson" value="${esc(editing ? ev.person : personLabel(state.me))}"
              maxlength="40"></div>
        </div>
      </div>
    </div>` : `
    <div class="fz-form">
      <div class="fz-row2">
        <div class="field"><label>动作</label>
          <select class="select" id="fzEvAction">${actionOpts}</select></div>
        <div class="field"><label>日期</label>
          <input class="input" type="date" id="fzEvDate" value="${esc(ev.date || fzToday())}"></div>
      </div>
      <div class="fz-row2">
        <div class="field"><label>${esc(cfg.itemNoun)}名称</label>
          <div class="fz-ac">
            <input class="input" id="fzEvCell" value="${esc(editing ? ev.cell_name : cur.cell_name)}"
              placeholder="${esc(cfg.namePh)}" maxlength="60" autocomplete="off">
            <div class="fz-ac-menu" id="fzEvAcMenu" hidden></div>
          </div>
          <div class="fz-dict-hint" id="fzEvDictHint" hidden></div></div>
        <div class="field"><label>来源</label>
          <select class="select" id="fzEvSource">${sourceOpts}</select></div>
      </div>
      <div class="fz-row2">
        <div class="field"><label>${esc(cfg.passageLabel)}</label>
          <input class="input" id="fzEvPassage" value="${esc(ev.passage || base.passage || "")}"
            placeholder="${esc(cfg.passagePh)}" maxlength="20"></div>
        <div class="field"><label>活率（复苏时填）</label>
          <input class="input" id="fzEvViability" value="${esc(ev.viability || "")}"
            placeholder="如 92%" maxlength="20"></div>
      </div>
      <div class="fz-row2">
        <div class="field"><label>操作人</label>
          <input class="input" id="fzEvPerson" value="${esc(editing ? ev.person : personLabel(state.me))}"
            maxlength="40"></div>
        <div class="field"><label>说明</label>
          <input class="input" id="fzEvNote" value="${esc(ev.note || "")}"
            placeholder="可不填" maxlength="120"></div>
      </div>
    </div>`) : `<div class="fz-hint">${esc(cfg.title)}：当前账号只能查看，不能记录${esc(cfg.inLabel)} / ${esc(cfg.outLabel)}。</div>`}

    <div class="fz-hist">
      <h4>${vol ? "入库 / 取用记录" : "存取记录"}</h4>
      ${fzEventsHtml(events, canWrite)}
    </div>`;

  const footer = canWrite
    ? (editing
      ? `<button class="btn btn-ghost" id="fzEvCancel">取消修改</button>
         <button class="btn btn-primary" id="fzEvSave">保存修改</button>`
      : `<button class="btn btn-ghost" data-close>关闭</button>
         <button class="btn btn-primary" id="fzEvSave">记一笔</button>`)
    : `<button class="btn btn-ghost" data-close>关闭</button>`;

  // 详情标题带行列坐标：直观知道这格在第几行第几列（1 起）
  const nCols = Math.max(1, Number(box.n_cols) || 9);
  const rNo = Math.floor((slotNo - 1) / nCols) + 1;
  const cNo = ((slotNo - 1) % nCols) + 1;
  return { title: `${box.name} · 第 ${slotNo} 格（第 ${rNo} 行第 ${cNo} 列）`, body, footer };
}

/* 绑定弹窗内的交互。打开与就地刷新都要绑一次 —— 刷新会换掉 body / footer 的节点。 */
function fzBindSlot(boxId, slotNo, events, editEv) {
  const root = $("#modalRoot");
  const modal = root.querySelector(".modal");
  if (modal) {
    modal.dataset.fzbox = String(boxId);
    modal.dataset.fzslot = String(slotNo);
  }
  fzBindMulti(root);       // 应用多选下拉（就地刷新后节点会换，得重新绑）
  fzBindDictAuto("#fzEvCell", "#fzEvDictHint", "#fzEvSource", !editEv);
  fzBindCellAutoComplete("#fzEvCell", "#fzEvAcMenu");
  if (fzIsVol()) {
    const actSel = root.querySelector("#fzEvAction");
    if (actSel) {
      actSel.addEventListener("change", () => fzSyncAbPropsLock(root));
      fzBindAbProps(root, boxId, slotNo);
      fzSyncAbPropsLock(root);     // 按动作同步「抗体」栏的只读 / 可编辑（幂等）
    }
  }
  const save = root.querySelector("#fzEvSave");
  if (save) save.addEventListener("click", () => fzSubmitEvent(boxId, slotNo, editEv));
  const cancel = root.querySelector("#fzEvCancel");
  if (cancel) cancel.addEventListener("click", () => fzRefreshSlot(boxId, slotNo));
  root.querySelectorAll("[data-editev]").forEach((el) => el.addEventListener("click", () => {
    const target = events.find((x) => x.id === Number(el.dataset.editev));
    if (target) fzRefreshSlot(boxId, slotNo, target);
  }));
  root.querySelectorAll("[data-delev]").forEach((el) => el.addEventListener("click", () => {
    fzDeleteEvent(Number(el.dataset.delev), boxId, slotNo);
  }));
  // 就地刷新会换掉页脚节点，openModal 当初给旧节点绑的「关闭」监听也跟着没了，这里补上。
  // 用 dataset 做幂等标记，免得首次打开时和 openModal 重复绑一次。
  root.querySelectorAll("[data-close]").forEach((el) => {
    if (el.dataset.fzBoundClose) return;
    el.dataset.fzBoundClose = "1";
    el.addEventListener("click", closeModal);
  });
}

/* 抗体库：动作切到「取用」时锁住第一部分「抗体」并还原为最近一次入库的信息；
   切回「入库」时解锁可编辑。另有「编辑」按钮 —— 就算取用时/首次入库写错了，
   也能点编辑改抗体信息（保存时走 PUT .../slots/<n>/props 写回该格全部流水）。 */
function fzSetMultiSelected(id, keys) {
  const box = document.getElementById(id);
  if (!box) return;
  const set = new Set(keys || []);
  box.querySelectorAll("input[type=checkbox]").forEach((i) => { i.checked = set.has(i.value); });
  const picked = [...box.querySelectorAll("input:checked")].map((i) => {
    const lab = box.querySelector(`label[data-k="${i.value}"]`);
    return lab ? lab.textContent.trim() : i.value;
  });
  const t = box.querySelector(".fz-ms-text");
  if (t) {
    t.textContent = picked.join("、") || "（不选）";
    t.classList.toggle("is-empty", !picked.length);
  }
}

/* 把「抗体」一栏恢复成最近一次入库的内容（取消编辑 / 切回取用时用）。 */
function fzRestoreAbBase(root) {
  if (!FZ.abBase) return;
  const setVal = (q, v) => { const el = root.querySelector(q); if (el) el.value = v || ""; };
  setVal("#fzEvCell", FZ.abBase.cell);
  setVal("#fzEvPassage", FZ.abBase.passage);
  setVal("#fzEvSource", FZ.abBase.source);
  setVal("#fzEvNote", FZ.abBase.note);
  fzSetMultiSelected("fzEvReact", FZ.abBase.react);
  fzSetMultiSelected("fzEvApps", FZ.abBase.apps);
}

/* 收集「抗体」一栏当前填的值（保存抗体信息 / 提交表单共用）。 */
function fzAbPropsPayload(root) {
  return {
    cell_name: ((root.querySelector("#fzEvCell") || {}).value || "").trim(),
    passage: ((root.querySelector("#fzEvPassage") || {}).value || "").trim(),
    source: (root.querySelector("#fzEvSource") || {}).value || "",
    react_species: fzMultiValue("fzEvReact"),
    applications: fzMultiValue("fzEvApps"),
    note: ((root.querySelector("#fzEvNote") || {}).value || "").trim(),
  };
}

/* 切换「抗体」一栏的只读 / 可编辑（字段本身 + 多选按钮）。 */
function fzSetAbPropsEditable(root, editable) {
  const sec = root.querySelector("#fzEvPropsSec");
  if (!sec) return;
  sec.classList.toggle("is-locked", !editable);
  sec.querySelectorAll("input, select, textarea").forEach((el) => { el.disabled = !editable; });
  sec.querySelectorAll(".fz-ms").forEach((ms) => {
    const btn = ms.querySelector("[data-ms-btn]");
    const menu = ms.querySelector(".fz-ms-menu");
    if (btn) btn.disabled = !editable;
    if (menu && !editable) menu.hidden = true;
  });
}

/* 栏目右上角按钮：locked=显示「编辑」；manual=编辑中显示「保存 / 取消」；open=入库可写无按钮。 */
function fzSetAbPropsBtns(root, mode) {
  const edit = root.querySelector("#fzEvPropsEdit");
  const save = root.querySelector("#fzEvPropsSave");
  const cancel = root.querySelector("#fzEvPropsCancel");
  if (edit) edit.hidden = mode !== "locked";
  if (save) save.hidden = mode !== "manual";
  if (cancel) cancel.hidden = mode !== "manual";
}

function fzSyncAbPropsLock(root) {
  if (!fzIsVol()) return;
  const sel = root.querySelector("#fzEvAction");
  const sec = root.querySelector("#fzEvPropsSec");
  if (!sel || !sec) return;
  const inKey = FZ.actions[0] ? FZ.actions[0].key : "in";
  const locked = sel.value !== inKey;
  delete sec.dataset.manual;
  if (locked) fzRestoreAbBase(root);
  fzSetAbPropsEditable(root, !locked);
  fzSetAbPropsBtns(root, locked ? "locked" : "open");
}

/* 「抗体」栏点编辑 / 保存 / 取消 */
function fzBindAbProps(root, boxId, slotNo) {
  if (!fzIsVol()) return;
  const sec = root.querySelector("#fzEvPropsSec");
  const edit = root.querySelector("#fzEvPropsEdit");
  const save = root.querySelector("#fzEvPropsSave");
  const cancel = root.querySelector("#fzEvPropsCancel");
  if (!sec) return;
  if (edit) edit.addEventListener("click", () => {
    // 只有取用（锁定）时才会显示「编辑」
    if (sec.dataset.manual === "1") return;
    sec.dataset.manual = "1";
    fzSetAbPropsEditable(root, true);
    fzSetAbPropsBtns(root, "manual");
    const cell = root.querySelector("#fzEvCell");
    if (cell) cell.focus();
  });
  if (cancel) cancel.addEventListener("click", () => {
    delete sec.dataset.manual;
    fzRestoreAbBase(root);
    fzSetAbPropsEditable(root, false);
    fzSetAbPropsBtns(root, "locked");
  });
  if (save) save.addEventListener("click", async () => {
    const payload = fzAbPropsPayload(root);
    if (!payload.cell_name) {
      toast("抗体名称不能为空", "error");
      const cell = root.querySelector("#fzEvCell");
      if (cell) cell.focus();
      return;
    }
    save.disabled = true;
    try {
      await api(`/api/freeze/boxes/${boxId}/slots/${slotNo}/props`, { method: "PUT", body: payload });
    } catch (e) {
      toast(e.message, "error");
      save.disabled = false;
      return;
    }
    toast("已保存抗体信息");
    await fzRefreshSlot(boxId, slotNo);
    fzLoad();
  });
}

/* 把当前「抗体」栏填写的内容写回该格全部流水（提交表单时若处于手动编辑态，先落这一步）。 */
async function fzSaveAbPropsIfManual(root, boxId, slotNo) {
  const sec = root.querySelector("#fzEvPropsSec");
  if (!fzIsVol() || !sec || sec.dataset.manual !== "1") return true;
  const payload = fzAbPropsPayload(root);
  if (!payload.cell_name) {
    toast("抗体名称不能为空", "error");
    return false;
  }
  await api(`/api/freeze/boxes/${boxId}/slots/${slotNo}/props`, { method: "PUT", body: payload });
  delete sec.dataset.manual;
  return true;
}

async function fzOpenSlot(boxId, slotNo, editEv = null) {
  const data = await fzFetchSlot(boxId, slotNo);
  if (!data) return;
  const v = fzSlotHtml(data.box, slotNo, data.events, editEv);
  openModal({
    title: v.title,
    wide: true,
    body: v.body,
    footer: v.footer,
    onMount: () => fzBindSlot(boxId, slotNo, data.events, editEv),
  });
}

/* 保存 / 删除之后**就地**换掉弹窗内容。
   ★ 别再用 fzOpenSlot 重开一遍：openModal 是整块替换 #modalRoot，
     新建的 .modal 会重播一次 0.42s 入场动画，
     用户看到的就是「点完记一笔，弹窗又弹了一次」。 */
async function fzRefreshSlot(boxId, slotNo, editEv = null) {
  const data = await fzFetchSlot(boxId, slotNo);
  if (!data) return;
  const root = $("#modalRoot");
  const modal = root.querySelector(".modal");
  const same = modal
    && Number(modal.dataset.fzbox) === Number(boxId)
    && Number(modal.dataset.fzslot) === Number(slotNo);
  const v = fzSlotHtml(data.box, slotNo, data.events, editEv);
  if (!same) {
    // 弹窗已被关掉、或当前开的是别的格子 → 退回正常打开
    openModal({
      title: v.title,
      wide: true,
      body: v.body,
      footer: v.footer,
      onMount: () => fzBindSlot(boxId, slotNo, data.events, editEv),
    });
    return;
  }
  const h3 = modal.querySelector(".modal-head h3");
  if (h3) h3.textContent = v.title;
  const bodyEl = modal.querySelector(".modal-body");
  if (bodyEl) bodyEl.innerHTML = v.body;
  const footEl = modal.querySelector(".modal-foot");
  if (footEl) footEl.innerHTML = v.footer;
  fzBindSlot(boxId, slotNo, data.events, editEv);
}

function fzEventsHtml(events, canWrite) {
  if (!events.length) {
    return `<div class="fz-hist-empty">这一格还没有存取记录</div>`;
  }
  const vol = fzIsVol();
  // 抗体库：倒序列表里每条都标上「这一笔之后还剩多少」。
  // 先按时间正序累计，再把结果映射回原来的倒序展示，省得把整段逻辑写两遍。
  let running = null;
  if (vol) {
    running = new Map();
    let r = 0;
    [...events].reverse().forEach((e) => {
      const v = Number(e.volume || 0);
      if (e.action === "in") r += v;
      else if (e.action === "out") r -= v;
      running.set(e.id, Math.max(Number(r.toFixed(2)), 0));
    });
  }
  return `<div class="fz-hist-list">${events.map((e) => `
    <div class="fz-hist-item">
      <span class="fz-tag ${FZ_TAG_CLASS[e.action] || ""}">${esc(e.action_label)}</span>
      <div class="fz-hist-main">
        <div class="fz-hist-line">
          <b>${esc(e.date || (e.created_at || "").slice(0, 10))}</b>
          ${e.cell_name ? ` · ${esc(e.cell_name)}` : ""}
          ${e.passage ? ` · ${esc(e.passage)}` : ""}
          ${e.source_label ? `<span class="fz-src">${esc(e.source_label)}</span>` : ""}
          ${vol && e.react_labels && e.react_labels.length
            ? `<span class="fz-src">反应 ${esc(e.react_labels.join("、"))}</span>` : ""}
          ${vol && e.application_labels && e.application_labels.length
            ? `<span class="fz-src">${esc(e.application_labels.join(" / "))}</span>` : ""}
          ${vol && e.volume ? `<span class="fz-vol-delta ${e.action === "out" ? "out" : "in"}">${
            e.action === "out" ? "−" : "+"}${fzVol(e.volume)} μl</span>` : ""}
          ${vol && running ? `<span class="fz-hist-rem">余 ${fzVol(running.get(e.id))} μl</span>` : ""}
          ${e.viability ? `<span class="fz-hist-muted">· 活率 ${esc(e.viability)}</span>` : ""}
        </div>
        <div class="fz-hist-sub">${esc(e.person || "—")}${e.note ? ` · ${esc(e.note)}` : ""}</div>
      </div>
      ${canWrite ? `<div class="fz-hist-acts">
        <button class="fz-act" data-editev="${e.id}" title="修改这条记录">
          <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 20h9"/><path d="M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4z"/></svg>
        </button>
        <button class="fz-act fz-act-del" data-delev="${e.id}" title="删除这条记录">
          <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M3 6h18M8 6V4h8v2M6 6l1 14h10l1-14"/></svg>
        </button>
      </div>` : ""}
    </div>`).join("")}</div>`;
}

async function fzSubmitEvent(boxId, slotNo, editEv = null) {
  const cfg = FZ.cfg || FZ_UI.cell;
  const vol = fzIsVol();
  const action = $("#fzEvAction").value;
  const payload = {
    action,
    ev_date: $("#fzEvDate").value,
    cell_name: $("#fzEvCell").value.trim(),
    passage: $("#fzEvPassage").value.trim(),
    source: $("#fzEvSource").value,
    viability: $("#fzEvViability") ? $("#fzEvViability").value.trim() : "",
    person: $("#fzEvPerson").value.trim(),
    note: $("#fzEvNote").value.trim(),
  };
  if (vol) {
    payload.volume = $("#fzEvVolume") ? $("#fzEvVolume").value.trim() : "";
    payload.react_species = fzMultiValue("fzEvReact");
    payload.applications = fzMultiValue("fzEvApps");
  }
  if (!FZ.actions.some((a) => a.key === action)) {
    toast(`这个动作已停用，请改选${cfg.inLabel}或${cfg.outLabel}`, "error");
    return;
  }
  const inKey = FZ.actions[0] ? FZ.actions[0].key : "";
  // 抗体库「取用」时固有属性（含说明）只读展示：新取用记录不把抗体说明写成操作说明；
  // 编辑老的取用记录也保持它原来的说明，不跟着字典/最新入库变动。
  if (vol && action !== inKey) payload.note = editEv ? (editEv.note || "") : "";
  if (action === inKey && !payload.cell_name) {
    toast(`${cfg.inLabel}要填${cfg.itemNoun}名称`, "error");
    $("#fzEvCell").focus();
    return;
  }
  if (vol && !(Number(payload.volume) > 0)) {
    toast("请填写体积（μl）", "error");
    if ($("#fzEvVolume")) $("#fzEvVolume").focus();
    return;
  }
  const btn = $("#fzEvSave");
  // 点了「抗体」栏的编辑并改了内容才需要先保存抗体信息（写回全格流水）；
  // 没点编辑（直接入库 / 直接取用）就照旧只提交本条操作记录。
  if (vol) {
    try {
      const okProps = await fzSaveAbPropsIfManual($("#modalRoot"), boxId, slotNo);
      if (!okProps) return;
      // 手动编辑态下 payload 里的抗体信息以当前表单为准（已经 PUT 过，这里保持一致）
      const p = fzAbPropsPayload($("#modalRoot"));
      payload.cell_name = p.cell_name;
      payload.passage = p.passage;
      payload.source = p.source;
      payload.react_species = p.react_species;
      payload.applications = p.applications;
    } catch (e) {
      toast(e.message, "error");
      return;
    }
  }
  if (btn) btn.disabled = true;
  try {
    if (editEv) {
      await api(`/api/freeze/events/${editEv.id}`, { method: "PUT", body: payload });
    } else {
      await api("/api/freeze/events", { method: "POST", body: { ...payload, box_id: boxId, slot_no: slotNo } });
    }
  } catch (e) {
    toast(e.message, "error");
    if (btn) btn.disabled = false;
    return;
  }
  // 记完这一笔就把弹窗收起来，直接回网格看整体（和批量操作保存后的行为一致）。
  // 想看这一格的记录，再点一下格子就行。
  closeModal();
  toast(editEv ? "已保存修改" : "已记录");
  await fzLoad();
}

function fzDeleteEvent(eid, boxId, slotNo) {
  if (!confirm("删除这条存取记录？\n\n删除后这一格的状态会按剩余记录重新计算。")) return;
  api(`/api/freeze/events/${eid}`, { method: "DELETE" })
    .then(async () => {
      toast("已删除");
      await fzLoad();
      fzRefreshSlot(boxId, slotNo);
    })
    .catch((e) => toast(e.message, "error"));
}

/* ------------------------------------------------ 盒子管理 */
function fzNewBoxDialog() {
  const cfg = FZ.cfg || FZ_UI.cell;
  openModal({
    title: `新建${cfg.boxNoun}`,
    body: `
      <div class="field"><label>盒子名称</label>
        <input class="input" id="fzBoxName" placeholder="留空自动命名（盒子 N）" maxlength="40"></div>
      <div class="fz-row2" style="margin-top:12px">
        <div class="field"><label>行数</label>
          <input class="input" id="fzBoxRows" type="number" min="1" max="30" value="9"></div>
        <div class="field"><label>列数</label>
          <input class="input" id="fzBoxCols" type="number" min="1" max="30" value="9"></div>
      </div>
      <div class="field" style="margin-top:12px"><label>${esc(cfg.tankLabel)}</label>
        <input class="input" id="fzBoxTank" placeholder="${esc(cfg.tankPh)}" maxlength="40"></div>
      <p class="fz-hint">默认 9×9 ＝ 81 格，格位编号从 1 开始，按行从左到右。${
        fzIsVol() ? "格子上直接显示每支抗体的剩余体积（μl）。" : ""}</p>`,
    footer: `<button class="btn btn-ghost" data-close>取消</button>
             <button class="btn btn-primary" id="fzBoxCreate">创建</button>`,
    onMount: () => {
      const b = $("#fzBoxCreate");
      if (b) b.addEventListener("click", fzDoCreateBox);
      const n = $("#fzBoxName");
      if (n) n.focus();
    },
  });
}

async function fzDoCreateBox() {
  const payload = {
    kind: FZ.kind,
    name: $("#fzBoxName").value.trim(),
    n_rows: Number($("#fzBoxRows").value || 9),
    n_cols: Number($("#fzBoxCols").value || 9),
    tank: $("#fzBoxTank").value.trim(),
  };
  const btn = $("#fzBoxCreate");
  if (btn) btn.disabled = true;
  try {
    const r = await api("/api/freeze/boxes", { method: "POST", body: payload });
    FZ.active = (r.data && r.data.box && r.data.box.id) || FZ.active;   // 新盒子直接展开
    FZ.sel = new Set();
  } catch (e) {
    toast(e.message, "error");
    if (btn) btn.disabled = false;
    return;
  }
  closeModal();
  toast("盒子已创建");
  await fzLoad();
}

function fzRenameDialog(box) {
  openModal({
    title: "重命名盒子",
    body: `<div class="field"><label>盒子名称</label>
        <input class="input" id="fzRenameInput" value="${esc(box.name)}" maxlength="40"></div>
      <p class="fz-hint">行列数（${box.n_rows} × ${box.n_cols}）建盒后不可修改。</p>`,
    footer: `<button class="btn btn-ghost" data-close>取消</button>
             <button class="btn btn-primary" id="fzRenameSave">保存</button>`,
    onMount: () => {
      const input = $("#fzRenameInput");
      if (input) { input.focus(); input.select(); }
      $("#fzRenameSave").addEventListener("click", async () => {
        const name = input.value.trim();
        if (!name) { toast("盒子名不能为空", "error"); return; }
        try {
          await api(`/api/freeze/boxes/${box.id}`, { method: "PUT", body: { name } });
        } catch (e) { toast(e.message, "error"); return; }
        closeModal();
        toast("已保存");
        await fzLoad();
      });
    },
  });
}

function fzDeleteBox(box) {
  const cfg = FZ.cfg || FZ_UI.cell;
  if (!confirm(`确定删除「${box.name}」？\n\n这个盒子里的 ${box.used} 条在库${cfg.itemNoun}记录和全部存取流水都会一起删掉，无法恢复。`)) return;
  api(`/api/freeze/boxes/${box.id}`, { method: "DELETE" })
    .then(async () => {
      if (FZ.active === box.id) { FZ.active = 0; FZ.sel = new Set(); }
      toast("已删除");
      await fzLoad();
    })
    .catch((e) => toast(e.message, "error"));
}

/* ------------------------------------------------ 表单里输入简称时的字典提示
   输入 / 改简称时实时查字典：在输入框下方显示中文全称 + 来源；
   autoSource=true 时（新建记录 / 批量填写）顺手把来源下拉选成字典里的值。 */
function fzBindDictAuto(inputSel, hintSel, sourceSel, autoSourceInit) {
  const input = $(inputSel);
  const hint = $(hintSel);
  const source = $(sourceSel);
  if (!input) return;
  if (FZ.kind !== "cell") {      // 抗体库没有字典
    if (hint) { hint.hidden = true; hint.textContent = ""; }
    return;
  }
  const sync = (auto) => {
    const e = fzDictFor(input.value);
    if (hint) {
      if (e && (e.full_name || e.source_label)) {
        hint.hidden = false;
        hint.innerHTML = `<b>${esc(e.full_name || "（未填中文全称）")}</b>${
          e.source_label ? ` · ${esc(e.source_label)}` : ""}`;
      } else {
        hint.hidden = true;
        hint.textContent = "";
      }
    }
    if (auto && e && e.source && source) source.value = e.source;
  };
  sync(!!autoSourceInit);
  input.addEventListener("input", () => sync(true));
}

/* ------------------------------------------------ 细胞名称联想（自动补全）
   在名称框输入简称前缀（如 he）→ 列出细胞字典里所有以它开头的简称（忽略大小写），
   显示 简称 + 中文全称 + 来源；点击 / 上下键选 + 回车 填入简称，
   再派发 input 事件让上面的 fzBindDictAuto 把中文全称提示和来源一起带出来。 */
function fzBindCellAutoComplete(inputSel, menuSel) {
  const input = $(inputSel);
  const menu = $(menuSel);
  if (!input || !menu) return;
  if (FZ.kind !== "cell") { menu.hidden = true; return; }
  let items = [];
  let active = -1;
  let skipOpen = false;      // 点选/回车填入后不再因为这次 input 又弹出来

  const close = () => {
    items = [];
    active = -1;
    menu.hidden = true;
    menu.innerHTML = "";
  };

  const highlight = () => {
    [...menu.querySelectorAll(".fz-ac-item")].forEach((el, i) => {
      el.classList.toggle("is-active", i === active);
      if (i === active) el.scrollIntoView({ block: "nearest" });
    });
  };

  const pick = (code) => {
    input.value = code;
    skipOpen = true;
    close();
    input.dispatchEvent(new Event("input", { bubbles: true }));  // 带出中文全称提示 + 来源
    input.focus();
  };

  // 匹配规则：简称前缀（he…）排最前，其次是简称中间包含（81 → Tca-8113），
  // 最后是中文全称包含（输入「宫颈」也能找到 HeLa）；都不含才不出。
  const rank = (e, kw) => {
    const k = fzKey(e.code);
    if (k.startsWith(kw)) return 0;
    if (k.includes(kw)) return 1;
    return 2;
  };
  const open = () => {
    const kw = (input.value || "").trim().toLowerCase();
    if (!kw) { close(); return; }
    const seen = new Set();
    items = (FZ.dictList || []).filter((e) => {
      const k = fzKey(e.code);
      if (!k || k === kw || seen.has(k)) return false;
      const full = String(e.full_name || "").toLowerCase();
      if (!k.startsWith(kw) && !k.includes(kw) && !full.includes(kw)) return false;
      seen.add(k);
      return true;
    }).sort((a, b) => rank(a, kw) - rank(b, kw) || fzKey(a.code).localeCompare(fzKey(b.code)));
    if (!items.length) { close(); return; }
    active = Math.min(Math.max(active, 0), items.length - 1);
    menu.innerHTML = items.map((e, i) => `
      <button type="button" class="fz-ac-item${i === active ? " is-active" : ""}" data-ac="${esc(e.code)}">
        <span class="fz-ac-code">${esc(e.code)}</span>
        <span class="fz-ac-full">${esc(e.full_name || "（未填中文全称）")}</span>
        ${e.source_label ? `<span class="fz-ac-src">${esc(e.source_label)}</span>` : ""}
      </button>`).join("");
    menu.hidden = false;
  };

  input.setAttribute("autocomplete", "off");
  input.addEventListener("input", () => {
    if (skipOpen) { skipOpen = false; close(); return; }
    active = 0;
    open();
  });
  input.addEventListener("focus", () => {
    if (input.value.trim()) { active = 0; open(); }
  });
  input.addEventListener("blur", () => setTimeout(() => { if (document.activeElement !== input) close(); }, 120));
  input.addEventListener("keydown", (e) => {
    if (menu.hidden || !items.length) return;
    if (e.key === "ArrowDown") {
      e.preventDefault(); active = (active + 1) % items.length; highlight();
    } else if (e.key === "ArrowUp") {
      e.preventDefault(); active = (active - 1 + items.length) % items.length; highlight();
    } else if (e.key === "Enter") {
      if (active >= 0 && items[active]) { e.preventDefault(); pick(items[active].code); }
    } else if (e.key === "Escape") {
      e.preventDefault(); e.stopPropagation(); close();   // 只收联想，不关整个弹窗
    }
  });
  // mousedown 先阻止默认失焦 —— 不然 input 一 blur 菜单就收了，点击落不到选项上
  menu.addEventListener("mousedown", (e) => e.preventDefault());
  menu.addEventListener("click", (e) => {
    const btn = e.target.closest("[data-ac]");
    if (btn) pick(btn.dataset.ac);
  });
}

/* ------------------------------------------------ 字典弹窗（细胞字典 / 抗体字典）
   列出已登记词条（可改中文全称 / 来源，保存后全库生效）以及库内出现但尚未登记的简称
   （直接填全称 / 来源登记即可）；底部还能手动新增一个尚未用过的简称。 */
function fzDictDialog() {
  if (FZ.kind !== "cell") return;     // 只有细胞冻存有字典
  const cfg = FZ.cfg || FZ_UI.cell;
  openModal({
    title: cfg.dictLabel,
    wide: true,
    body: `<div id="fzDictBody"><div class="loading">加载中…</div></div>`,
    footer: `<button class="btn btn-ghost" data-close>关闭</button>`,
    onMount: () => { fzDictLoad(); },
  });
}

async function fzDictLoad() {
  const kind = FZ.kind;
  let d;
  try {
    d = (await api(`/api/freeze/dict?kind=${encodeURIComponent(kind)}`)).data;
  } catch (e) {
    const body = $("#fzDictBody");
    if (body) body.innerHTML = `<div class="empty"><p>${esc(e.message)}</p></div>`;
    return;
  }
  if (kind !== FZ.kind) return;
  fzApplyDict(d.items || []);
  FZ.dictUsed = d.used || [];
  FZ.dictSources = d.sources || [];
  const body = $("#fzDictBody");
  if (!body) return;
  body.innerHTML = fzDictHtml(d);
  fzDictBind(body);
}

function fzDictSourceOptions(selected) {
  return '<option value="">（不同步来源）</option>' + (FZ.dictSources || []).map((s) =>
    `<option value="${esc(s.key)}"${s.key === (selected || "") ? " selected" : ""}>${esc(s.label)}</option>`
  ).join("");
}

function fzDictHtml(d) {
  const cfg = FZ.cfg || FZ_UI.cell;
  const canWrite = fzCanEdit();
  const kind = FZ.kind;
  const items = d.items || [];
  const used = d.used || [];
  const reg = {};
  items.forEach((e) => { reg[fzKey(e.code)] = true; });
  const usedByKey = {};
  used.forEach((u) => { usedByKey[fzKey(u.code)] = u; });
  const pending = used.filter((u) => !reg[fzKey(u.code)]);
  const srcLabel = kind === "ab" ? "宿主种属" : "来源";

  const regRows = items.map((e) => {
    const u = usedByKey[fzKey(e.code)];
    return `
      <div class="fz-dict-row" data-dict-row="${e.id}">
        <span class="fz-dict-code">${esc(e.code)}${u && u.stored ? `<span class="fz-dict-n">${u.stored} 格在库</span>` : ""}</span>
        <input class="input fz-dict-full" data-field="full_name" value="${esc(e.full_name)}"
          placeholder="如 骨髓间充质干细胞" maxlength="120"${canWrite ? "" : " disabled"}>
        <select class="select fz-dict-src" data-field="source"${canWrite ? "" : " disabled"}>
          ${fzDictSourceOptions(e.source)}</select>
        <span class="fz-dict-acts">${canWrite ? `
          <button class="btn btn-primary btn-sm" data-dict-save="${e.id}" title="保存后立即应用到所有格位与历史流水">保存</button>
          <button class="btn btn-ghost btn-sm" data-dict-del="${e.id}" title="只从字典移除，格位里的简称不受影响">移除</button>`
          : `<span class="fz-dict-ro">已登记</span>`}</span>
      </div>`;
  }).join("");

  const pendingRows = pending.map((u) => `
      <div class="fz-dict-row fz-dict-pending" data-dict-new="${esc(u.code)}">
        <span class="fz-dict-code">${esc(u.code)}<span class="fz-dict-badge">未登记</span>${
          u.stored ? `<span class="fz-dict-n">${u.stored} 格在库</span>` : ""}</span>
        <input class="input fz-dict-full" data-field="full_name" value=""
          placeholder="填写${esc(cfg.dictFullLabel)}" maxlength="120"${canWrite ? "" : " disabled"}>
        <select class="select fz-dict-src" data-field="source"${canWrite ? "" : " disabled"}>
          ${fzDictSourceOptions("")}</select>
        <span class="fz-dict-acts">${canWrite ? `<button class="btn btn-primary btn-sm" data-dict-add="${esc(u.code)}">登记</button>`
          : `<span class="fz-dict-ro">未登记</span>`}</span>
      </div>`).join("");

  const emptyTip = !items.length && !used.length
    ? `<div class="fz-hist-empty">库里还没有${esc(cfg.itemNoun)}记录，也没有字典词条${
        canWrite ? "，可以在上面手动新增" : ""}。</div>`
    : "";

  return `
    ${canWrite ? `
    <div class="fz-dict-addwrap">
      <div class="fz-dict-addtitle">新增词条</div>
      <div class="fz-dict-row fz-dict-manual">
        <input class="input fz-dict-code-input" id="fzDictNewCode"
          placeholder="简称，如 HeLa" maxlength="60">
        <input class="input fz-dict-full" id="fzDictNewFull"
          placeholder="${esc(cfg.dictFullLabel)}" maxlength="120">
        <select class="select fz-dict-src" id="fzDictNewSrc">${fzDictSourceOptions("")}</select>
        <span class="fz-dict-acts"><button class="btn btn-primary btn-sm" id="fzDictNewAdd">添加</button></span>
      </div>
    </div>` : ""}
    <p class="fz-hint">字典把「英文简称」和「${esc(cfg.dictFullLabel)} / ${srcLabel}」对应起来（忽略大小写）。
      修改后，所有在库格位、格子详情和搜索都会立即显示新的${esc(cfg.dictFullLabel)}；${srcLabel}有值时还会同步写回该简称的全部存取流水，
      留空则不改动流水里已有的${srcLabel}。</p>
    <div class="fz-dict-head">
      <span>简称</span><span>${esc(cfg.dictFullLabel)}</span><span>${srcLabel}</span><span>操作</span>
    </div>
    <div class="fz-dict-list">
      ${emptyTip}
      ${regRows}
      ${pendingRows}
    </div>
    <p class="fz-hint">共登记 <b>${items.length}</b> 条${
      pending.length ? `，库内还有 <b>${pending.length}</b> 个简称未登记` : ""}。</p>`;
}

function fzDictBind(root) {
  const refresh = async () => {
    await fzDictLoad();     // 重新拉字典并刷新弹窗内容
    fzLoad();               // 背后的网格同步换新（格位 tooltip 里的中文全称）
  };
  $$("[data-dict-save]", root).forEach((btn) => btn.addEventListener("click", async () => {
    const id = Number(btn.dataset.dictSave);
    const row = btn.closest(".fz-dict-row");
    if (!row) return;
    const full_name = row.querySelector('[data-field="full_name"]').value.trim();
    const source = row.querySelector('[data-field="source"]').value;
    btn.disabled = true;
    try {
      await api(`/api/freeze/dict/${id}`, { method: "PUT", body: { full_name, source } });
    } catch (e) {
      toast(e.message, "error");
      btn.disabled = false;
      return;
    }
    toast("已保存，所有在库格位与流水已同步");
    await refresh();
  }));

  $$("[data-dict-del]", root).forEach((btn) => btn.addEventListener("click", async () => {
    const id = Number(btn.dataset.dictDel);
    const row = btn.closest(".fz-dict-row");
    const code = row ? (row.querySelector(".fz-dict-code") || {}).firstChild : "";
    const name = code && code.nodeType === 3 ? code.textContent.trim() : "";
    if (!confirm(`从字典移除「${name || "这个简称"}」？\n\n格位里的简称和流水不受影响，只是不再显示中文全称。`)) return;
    try {
      await api(`/api/freeze/dict/${id}`, { method: "DELETE" });
    } catch (e) {
      toast(e.message, "error");
      return;
    }
    toast("已从字典移除");
    await refresh();
  }));

  $$("[data-dict-add]", root).forEach((btn) => btn.addEventListener("click", async () => {
    const row = btn.closest(".fz-dict-row");
    if (!row) return;
    const code = btn.dataset.dictAdd;
    const full_name = row.querySelector('[data-field="full_name"]').value.trim();
    const source = row.querySelector('[data-field="source"]').value;
    btn.disabled = true;
    try {
      await api("/api/freeze/dict", { method: "POST", body: { kind: FZ.kind, code, full_name, source } });
    } catch (e) {
      toast(e.message, "error");
      btn.disabled = false;
      return;
    }
    toast(`已登记「${code}」`);
    await refresh();
  }));

  const addBtn = $("#fzDictNewAdd");
  if (addBtn) addBtn.addEventListener("click", async () => {
    const codeEl = $("#fzDictNewCode");
    const code = codeEl ? codeEl.value.trim() : "";
    if (!code) {
      toast("请先填写简称", "error");
      if (codeEl) codeEl.focus();
      return;
    }
    const body = {
      kind: FZ.kind,
      code,
      full_name: ($("#fzDictNewFull") || {}).value ? $("#fzDictNewFull").value.trim() : "",
      source: ($("#fzDictNewSrc") || {}).value || "",
    };
    addBtn.disabled = true;
    try {
      await api("/api/freeze/dict", { method: "POST", body });
    } catch (e) {
      toast(e.message, "error");
      addBtn.disabled = false;
      return;
    }
    toast(`已添加「${code}」`);
    await refresh();
  });
  const newCode = $("#fzDictNewCode");
  if (newCode) newCode.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && addBtn) { e.preventDefault(); addBtn.click(); }
  });
}
