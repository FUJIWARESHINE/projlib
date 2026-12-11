/* =========================================================================
   项目库统计程序 · 细胞冻存
   -------------------------------------------------------------------------
   · 左侧「细胞冻存」对所有登录用户可见；**只有管理员和含「细胞」岗位的账号能写**
   · 一个盒子 = n_rows × n_cols 个格位（默认 9×9 ＝ 81 格），编号 1..N
   · 叠层卡片：顶部点一个盒子，它就抽到最上面完整展开，其余叠在下面只露标题条
   · 格位多选：在网格里**拖出一个矩形**框选，或 Ctrl/⌘ 点击逐个增减、
     Shift 点击从锚点矩形扩展；选完一次填信息，批量冻存 / 批量复苏。
     **单击格子只是查看该格记录**，不会冒出批量操作条（2026-12-10 调整）
   · 搜索：按细胞名列出**所有在库格位**（跨盒子），点结果直接跳到那一格
   · 格位只有「有管在库」和「空闲」两态；复苏之后立刻回空闲。
     存取记录可编辑 / 删除，后端每次都会按该格最新一条重算格位状态
   ========================================================================= */
"use strict";

const FZ = {
  boxes: [],
  summary: { boxes: 0, slots: 0, stored: 0 },
  actions: [],
  sources: [],
  active: 0,           // 当前展开（排在最上）的盒子 id
  sel: new Set(),      // 当前盒子被选中的格位号
  anchor: 0,           // Shift 扩展选择的锚点
  drag: null,          // 正在拖动框选：{start, moved, cols}
  searchKw: "",
  searchItems: [],
  searchBusy: false,
  searchSeq: 0,
};

// 历史流水里可能残留 take / discard（动作已停用），标签颜色保留，免得老记录没有样式
const FZ_TAG_CLASS = { freeze: "freeze", thaw: "thaw", take: "take", discard: "discard" };

function fzToday() {
  const d = new Date();
  const p = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`;
}

/* 写权限：管理员，或岗位里含「细胞」。与后端 auth.can_edit_freeze 同口径。 */
function fzCanEdit() {
  if (isAdmin()) return true;
  return myPlatforms().includes("cell");
}

/* ------------------------------------------------ 主视图 */
VIEWS.freeze = async (root) => {
  const canWrite = fzCanEdit();
  root.innerHTML = `
    <div class="fz-page">
      <div class="fz-bar">
        <div class="fz-bar-info" id="fzBarInfo">加载中…</div>
        <div class="fz-bar-acts">
          <div class="fz-search-wrap">
            <input class="input fz-search-input" id="fzSearch" autocomplete="off"
              placeholder="搜索细胞名" aria-label="搜索在库细胞">
            <button class="fz-search-clear" id="fzSearchClear" hidden title="清空搜索">×</button>
            <div class="fz-search-res" id="fzSearchRes" hidden></div>
          </div>
          <button class="btn btn-ghost btn-sm" id="fzReload">刷新</button>
          <button class="btn btn-primary btn-sm" id="fzCreateBox"${canWrite ? "" : " disabled"}
            title="${canWrite ? "新建一个冻存盒" : "只有管理员和细胞岗位可以新建盒子"}">新建盒子</button>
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
  fzBindSearch();
  fzBindGlobal();
  await fzLoad();
};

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
  let d;
  try {
    d = (await api("/api/freeze/boxes")).data;
  } catch (e) {
    wrap.innerHTML = `<div class="empty"><p>${esc(e.message)}</p></div>`;
    return;
  }
  FZ.boxes = d.boxes || [];
  FZ.summary = d.summary || { boxes: 0, slots: 0, stored: 0 };
  FZ.actions = d.actions || [];
  FZ.sources = d.sources || [];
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
    const ro = fzCanEdit() ? "" : ' · <span class="fz-ro">只读</span>';
    info.innerHTML = `共 <b>${FZ.summary.boxes}</b> 个盒子 · <b>${FZ.summary.slots}</b> 个格位 · 在库 <b>${FZ.summary.stored}</b> 管${ro}`;
  }
  fzRender();
  if (notify) toast("已刷新");
}

function fzRender() {
  const wrap = $("#fzBoxes");
  if (!wrap) return;
  if (!FZ.boxes.length) {
    wrap.innerHTML = `
      <div class="card"><div class="card-body">
        <div class="empty"><p>还没有冻存盒${fzCanEdit() ? "，点右上角「新建盒子」开始" : ""}</p></div>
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
  anim.onfinish = () => {
    card.style.zIndex = "";
  };
}

/* 展开的那张：完整网格 */
function fzActiveCardHtml(box) {
  const canWrite = fzCanEdit();
  return `
    <div class="card fz-box" data-fzc="${esc(box.color || "blue")}">
      <div class="card-head">
        <div class="fz-box-title">
          <h3><span class="fz-box-dot" aria-hidden="true"></span>${esc(box.name)}</h3>
          <span class="fz-box-meta">已占用 <b>${box.used}</b> · 空闲 <b>${box.free}</b>${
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
        <div class="fz-grid" style="--cols:${box.n_cols}">
          ${fzCellsHtml(box)}
        </div>
      </div>

      ${canWrite ? `
      <div class="fz-selbar" id="fzSelBar" hidden>
        <span class="fz-selbar-n">已选 <b id="fzSelCount">0</b> 格</span>
        <span class="fz-selbar-hint">拖动框选，或 Ctrl / ⌘ 点击逐个增减（单击格子只是查看记录）</span>
        <div class="fz-selbar-acts">
          <button class="btn btn-green btn-sm" id="fzSelFreeze">批量冻存</button>
          <button class="btn btn-primary btn-sm" id="fzSelThaw">批量复苏</button>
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
  return `
    <button class="fz-fold" data-open="${box.id}" data-fzc="${esc(box.color || "blue")}"
      style="z-index:${20 - i}" title="展开 ${esc(box.name)}">
      <span class="fz-fold-dot" aria-hidden="true"></span>
      <span class="fz-fold-name">${esc(box.name)}</span>
      <span class="fz-fold-meta">${box.used}/${box.total}</span>
    </button>`;
}

function fzCellsHtml(box) {
  return (box.slots || []).map((s) => {
    const on = s.status === "stored";
    const name = s.cell_name || "";
    const sel = FZ.sel.has(s.slot_no) ? " is-sel" : "";
    const label = `第 ${s.slot_no} 格 · ${on ? "在库" : "空闲"}${name ? " · " + name : ""}`;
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
    if (bf) bf.addEventListener("click", () => fzBatchDialog("freeze"));
    if (bt) bt.addEventListener("click", () => fzBatchDialog("thaw"));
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

/* 细胞名字自适应宽度：名字长就把字号往下缩，保证**一行放得下**；
   放得下时保持默认字号不动。格子宽度会变（切盒子 / 拉窗口），所以要重算。 */
function fzFitCellNames() {
  const names = $$("#fzBoxes .fz-cell-name");
  if (!names.length) return;
  const PAD = 12;                       // 气泡左右内边距合计，不随字号变
  const range = document.createRange();
  names.forEach((el) => {
    el.style.fontSize = "";             // 先回默认，再按需缩
    const cell = el.parentElement;
    if (!cell) return;
    // 气泡的 max-width 就是 padding box 宽减 8（见 styles.css）
    const room = cell.clientWidth - 8;  // 气泡可用总宽
    const avail = room - PAD - 2;       // 文字可用宽（留 2px 余量，卡太紧会被省略号吃掉）
    if (avail <= 6) return;
    // ⚠️ 别用 el.scrollWidth 量文字：气泡上还挂着一个扫光伪元素（::after 会跑到 112%），
    //    它会把 scrollWidth 撑大，量出来的宽度跟着动画相位跳，字号就被乱缩。
    //    Range 量的是文字本身，不受伪元素影响。
    range.selectNodeContents(el);
    let tw = range.getBoundingClientRect().width;
    if (tw <= avail) return;            // 放得下 → 维持原字号
    const base = parseFloat(getComputedStyle(el).fontSize) || 12;
    let fs = Math.max(8, Math.min(base, base * avail / tw));
    el.style.fontSize = `${fs.toFixed(2)}px`;
    // 字宽不是严格线性的，量一次补正，避免还差几像素
    range.selectNodeContents(el);
    tw = range.getBoundingClientRect().width;
    if (tw > avail) {
      el.style.fontSize = `${Math.max(8, fs * avail / tw).toFixed(2)}px`;
    }
  });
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

/* ------------------------------------------------ 批量冻存 / 复苏 */
function fzBatchDialog(action) {
  const slots = [...FZ.sel].sort((a, b) => a - b);
  if (!slots.length) return;
  const box = FZ.boxes.find((b) => b.id === FZ.active);
  if (!box) return;
  const isFreeze = action === "freeze";
  const preview = slots.length > 12
    ? slots.slice(0, 12).join("、") + ` … 共 ${slots.length} 格`
    : slots.join("、");
  const sourceOpts = ['<option value="">（不填）</option>'].concat(
    FZ.sources.map((s) => `<option value="${esc(s.key)}">${esc(s.label)}</option>`)
  ).join("");

  openModal({
    title: `${isFreeze ? "批量冻存" : "批量复苏"} · ${slots.length} 格`,
    wide: true,
    body: `
      <div class="fz-batch-slots">格位：${esc(preview)}</div>
      <div class="fz-form">
        <div class="fz-row2">
          <div class="field"><label>日期</label>
            <input class="input" type="date" id="fzBDate" value="${fzToday()}"></div>
          <div class="field"><label>细胞名称${isFreeze ? "" : ' <span style="color:var(--text3);font-weight:400">（可不填）</span>'}</label>
            <input class="input" id="fzBCell" placeholder="如 A549" maxlength="60"></div>
        </div>
        <div class="fz-row2">
          <div class="field"><label>代次</label>
            <input class="input" id="fzBPassage" placeholder="如 P3" maxlength="20"></div>
          <div class="field"><label>来源</label>
            <select class="select" id="fzBSource">${sourceOpts}</select></div>
        </div>
        <div class="fz-row2">
          ${isFreeze ? "" : `<div class="field"><label>活率</label>
            <input class="input" id="fzBViability" placeholder="如 92%" maxlength="20"></div>`}
          <div class="field"><label>操作人</label>
            <input class="input" id="fzBPerson" value="${esc(personLabel(state.me))}" maxlength="40"></div>
        </div>
        <div class="field" style="margin-top:12px"><label>说明</label>
          <input class="input" id="fzBNote" placeholder="可不填" maxlength="120"></div>
      </div>
      <p class="fz-hint">${isFreeze
        ? "这些格子里已经有管的会自动跳过，不会覆盖原来的记录。"
        : "本来就是空的格子会自动跳过，不会有副作用。"}</p>`,
    footer: `<button class="btn btn-ghost" data-close>取消</button>
             <button class="btn btn-primary" id="fzBSubmit">写入 ${slots.length} 格</button>`,
    onMount: () => {
      const btn = $("#fzBSubmit");
      if (btn) btn.addEventListener("click", () => fzSubmitBatch(action, slots, box.id));
      const cell = $("#fzBCell");
      if (cell) cell.focus();
    },
  });
}

async function fzSubmitBatch(action, slots, boxId) {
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
  if (action === "freeze" && !payload.cell_name) {
    toast("冻存要填细胞名称", "error");
    $("#fzBCell").focus();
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
  const added = d.added || [], skipped = d.skipped || [];
  if (skipped.length) {
    const txt = skipped.length > 20
      ? skipped.slice(0, 20).join("、") + ` … 共 ${skipped.length} 格`
      : skipped.join("、");
    alertDialog("部分格位已跳过",
      `<p>已写入 <b>${added.length}</b> 格，跳过 <b>${skipped.length}</b> 格。</p>
       <p class="fz-hint">跳过的格位：${esc(txt)}</p>
       <p class="fz-hint">${action === "freeze"
         ? "这些格子里原本就有管，为免覆盖已跳过；要改请点开那一格单独处理。"
         : "这些格子原本是空的，没有可复苏的管。"}</p>`);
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
  FZ.searchBusy = true;
  fzRenderSearch();
  try {
    const d = (await api("/api/freeze/search?q=" + encodeURIComponent(kw))).data;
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
  res.innerHTML = `
    <div class="fz-sr-head">找到 <b>${items.length}</b> 个在库格位</div>
    <div class="fz-sr-list">
      ${items.map((it) => `
        <button class="fz-sr" data-gobox="${it.box_id}" data-goslot="${it.slot_no}">
          <span class="fz-sr-cell">${esc(it.cell_name)}</span>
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
    fzOpenSlot(bid, slot);
  }));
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
  const cur = (box.slots || []).find((s) => s.slot_no === slotNo) || { status: "", cell_name: "" };
  const on = cur.status === "stored";
  const canWrite = fzCanEdit();
  const editing = !!editEv;
  const ev = editEv || {};

  // 历史记录里可能还有已停用的「取用 / 废弃」（2026-12-10 晚删除这两个动作）。
  // 编辑这类老记录时下拉必须临时保留它并提示改选，否则选不出原值、保存也会被后端拒。
  const legacyAct = editing && !FZ.actions.some((a) => a.key === ev.action);
  const actionOpts = (legacyAct
    ? `<option value="${esc(ev.action)}" selected>${esc(ev.action_label || ev.action)}（请改选）</option>`
    : "") + FZ.actions.map((a) => {
    const dflt = editing
      ? (!legacyAct && a.key === ev.action)
      : (on ? a.key === "thaw" : a.key === "freeze");
    return `<option value="${esc(a.key)}"${dflt ? " selected" : ""}>${esc(a.label)}</option>`;
  }).join("");
  const sourceOpts = ['<option value="">（不填）</option>'].concat(
    FZ.sources.map((s) => `<option value="${esc(s.key)}"${s.key === (ev.source || "") ? " selected" : ""}>${esc(s.label)}</option>`)
  ).join("");

  const body = `
    <div class="fz-slot-head">
      <span class="fz-flag${on ? " on" : ""}">${on ? "在库" : "空闲"}</span>
      ${on && cur.cell_name ? `<span class="fz-slot-cell">${esc(cur.cell_name)}</span>` : ""}
      ${editing ? '<span class="fz-editing">正在修改一条记录</span>' : ""}
      <span class="fz-slot-tip">共 ${events.length} 条记录</span>
    </div>

    ${canWrite ? `
    <div class="fz-form">
      <div class="fz-row2">
        <div class="field"><label>动作</label>
          <select class="select" id="fzEvAction">${actionOpts}</select></div>
        <div class="field"><label>日期</label>
          <input class="input" type="date" id="fzEvDate" value="${esc(ev.date || fzToday())}"></div>
      </div>
      <div class="fz-row2">
        <div class="field"><label>细胞名称</label>
          <input class="input" id="fzEvCell" value="${esc(editing ? ev.cell_name : cur.cell_name)}"
            placeholder="如 HeLa" maxlength="60"></div>
        <div class="field"><label>代次</label>
          <input class="input" id="fzEvPassage" value="${esc(ev.passage || "")}"
            placeholder="如 P3" maxlength="20"></div>
      </div>
      <div class="fz-row2">
        <div class="field"><label>来源</label>
          <select class="select" id="fzEvSource">${sourceOpts}</select></div>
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
    </div>` : `<div class="fz-hint">只有管理员和「细胞」岗位可以记录存取，当前账号只能查看。</div>`}

    <div class="fz-hist">
      <h4>存取记录</h4>
      ${fzEventsHtml(events, canWrite)}
    </div>`;

  const footer = canWrite
    ? (editing
      ? `<button class="btn btn-ghost" id="fzEvCancel">取消修改</button>
         <button class="btn btn-primary" id="fzEvSave">保存修改</button>`
      : `<button class="btn btn-ghost" data-close>关闭</button>
         <button class="btn btn-primary" id="fzEvSave">记一笔</button>`)
    : `<button class="btn btn-ghost" data-close>关闭</button>`;

  return { title: `${box.name} · 第 ${slotNo} 格`, body, footer };
}

/* 绑定弹窗内的交互。打开与就地刷新都要绑一次 —— 刷新会换掉 body / footer 的节点。 */
function fzBindSlot(boxId, slotNo, events, editEv) {
  const root = $("#modalRoot");
  const modal = root.querySelector(".modal");
  if (modal) {
    modal.dataset.fzbox = String(boxId);
    modal.dataset.fzslot = String(slotNo);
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
  return `<div class="fz-hist-list">${events.map((e) => `
    <div class="fz-hist-item">
      <span class="fz-tag ${FZ_TAG_CLASS[e.action] || ""}">${esc(e.action_label)}</span>
      <div class="fz-hist-main">
        <div class="fz-hist-line">
          <b>${esc(e.date || (e.created_at || "").slice(0, 10))}</b>
          ${e.cell_name ? ` · ${esc(e.cell_name)}` : ""}
          ${e.passage ? ` · ${esc(e.passage)}` : ""}
          ${e.source_label ? `<span class="fz-src">${esc(e.source_label)}</span>` : ""}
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
  const action = $("#fzEvAction").value;
  const payload = {
    action,
    ev_date: $("#fzEvDate").value,
    cell_name: $("#fzEvCell").value.trim(),
    passage: $("#fzEvPassage").value.trim(),
    source: $("#fzEvSource").value,
    viability: $("#fzEvViability").value.trim(),
    person: $("#fzEvPerson").value.trim(),
    note: $("#fzEvNote").value.trim(),
  };
  if (!FZ.actions.some((a) => a.key === action)) {
    toast("「取用 / 废弃」已停用，请改选冻存或复苏", "error");
    return;
  }
  if (action === "freeze" && !payload.cell_name) {
    toast("冻存要填细胞名称", "error");
    $("#fzEvCell").focus();
    return;
  }
  const btn = $("#fzEvSave");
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
  openModal({
    title: "新建冻存盒子",
    body: `
      <div class="field"><label>盒子名称</label>
        <input class="input" id="fzBoxName" placeholder="留空自动命名（盒子 N）" maxlength="40"></div>
      <div class="fz-row2" style="margin-top:12px">
        <div class="field"><label>行数</label>
          <input class="input" id="fzBoxRows" type="number" min="1" max="30" value="9"></div>
        <div class="field"><label>列数</label>
          <input class="input" id="fzBoxCols" type="number" min="1" max="30" value="9"></div>
      </div>
      <div class="field" style="margin-top:12px"><label>液氮罐（可选）</label>
        <input class="input" id="fzBoxTank" placeholder="例如 1 号罐" maxlength="40"></div>
      <p class="fz-hint">默认 9×9 ＝ 81 格，格位编号从 1 开始，按行从左到右。</p>`,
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
  if (!confirm(`确定删除「${box.name}」？\n\n这个盒子里的 ${box.used} 条在库记录和全部存取流水都会一起删掉，无法恢复。`)) return;
  api(`/api/freeze/boxes/${box.id}`, { method: "DELETE" })
    .then(async () => {
      if (FZ.active === box.id) { FZ.active = 0; FZ.sel = new Set(); }
      toast("已删除");
      await fzLoad();
    })
    .catch((e) => toast(e.message, "error"));
}
