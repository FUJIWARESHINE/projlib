# -*- coding: utf-8 -*-
"""数据层：SQLite 连接、建表、项目库 CRUD、统计。"""
from __future__ import annotations

import os
import random
import re
import shutil
import sqlite3
import sys
from contextlib import contextmanager
from datetime import datetime

APP_NAME = "ProjectLibrary"

# 项目类型（与源 xlsx 的 sheet 一一对应；real 为「真实项目」，导出的第一栏）
# ★ 2026-11-23：新增 consumer「C端项目」，排在最后（各处的类型顺序都以本表为准）
TYPES = [
    ("real", "真实项目"),
    ("urgent", "加急项目"),
    ("stock", "库存项目"),
    ("repair", "返修项目"),
    ("consumer", "C端项目"),
]
TYPE_NAME = dict(TYPES)
TYPE_ORDER = {k: i for i, (k, _) in enumerate(TYPES)}

# 导出时的大栏（A 列）分组：加急 + 库存 合并为「压缩包」
EXPORT_GROUPS = [
    ("real", "真实", ["real"]),
    ("pack", "压缩包", ["urgent", "stock"]),
    ("repair", "返修", ["repair"]),
    ("consumer", "C端", ["consumer"]),
]
# 类型 -> 所属大栏
GROUP_OF_TYPE = {t: g for g, _label, members in EXPORT_GROUPS for t in members}

# 平台列（C-F），G 列在加急/库存里是「报价」，在返修里是「返修要求」
PLATFORMS = [
    ("cell", "细胞"),
    ("mol", "分子"),
    ("path", "病理"),
    ("animal", "动物"),
]
PLATFORM_KEYS = [k for k, _ in PLATFORMS]
PLATFORM_LABEL = dict(PLATFORMS)

# 项目编号前缀（二十八期）：项目库里的编号一律是「字母前缀 + 数字」，如 A539 / A1000。
# 实验员填报时若只写了数字（539）就会被拦下来，提醒补全前缀。
# 规则只要求**以字母开头**（A、B、C… 都行，不写死某个字母），
# 因为后续可能新增 B/C 系列编号，写死 A 反而会误伤。
CODE_PREFIX_RE = re.compile(r"^[A-Za-z]")


def has_code_prefix(code) -> bool:
    """编号是否带字母前缀（A539 → True，539 → False，空 → False）。"""
    return bool(CODE_PREFIX_RE.match(str(code or "").strip()))


def codes_without_prefix(codes) -> list:
    """挑出没有字母前缀的编号（去重、转大写、保持原顺序），供前后端提示用。"""
    seen, out = set(), []
    for c in codes or []:
        s = str(c or "").strip()
        if not s or has_code_prefix(s):
            continue
        key = s.upper()
        if key in seen:
            continue
        seen.add(key)
        out.append(key)
    return out

# 注册时可选的岗位：前四个是实验平台（可填自己板块），
# 运营 / 设计 为只读岗位（全程只能查看，不能填任何板块）。
SIGNUP_OPTIONS = [
    ("cell", "细胞", False),
    ("mol", "分子", False),
    ("path", "病理", False),
    ("animal", "动物", False),
    ("ops", "运营", True),
    ("design", "设计", True),
]
SIGNUP_LABEL = {k: v for k, v, _ in SIGNUP_OPTIONS}
READONLY_PLATFORMS = {k for k, _v, ro in SIGNUP_OPTIONS if ro}
# 管理员岗位显示名
ADMIN_POST_NAME = "管理"

# 平台状态取值
# 语义约定（2026-10-10 与用户确认）：
#   "" (空白)  = 该项目**设计了**该平台的实验，但**尚未完成**
#   "/"        = 该项目**没有设计**该平台实验（不参与完成判定）
#   "✅"       = 该平台实验已完成
#   "❌"       = 该平台实验明确标记未完成
ST_NONE = "/"        # 未设计（不参与完成判定）
ST_EMPTY = ""        # 已设计、未完成（参与判定，计入未完成）
ST_DONE = "✅"       # 已完成
ST_UNDONE = "❌"     # 未完成

AUDITORS = [("audit_sun", "孙"), ("audit_xu", "徐")]

SCHEMA = """
CREATE TABLE IF NOT EXISTS projects(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ptype TEXT NOT NULL,                 -- real / urgent / stock / repair / consumer
  code TEXT NOT NULL,                  -- 项目编号（A 列）
  name TEXT,                           -- 项目名（B 列）
  src_row INTEGER DEFAULT 0,           -- 源 xlsx 行号（保序）
  cell TEXT DEFAULT '',                -- 细胞
  mol TEXT DEFAULT '',                 -- 分子
  path TEXT DEFAULT '',                -- 病理
  animal TEXT DEFAULT '',              -- 动物
  extra TEXT DEFAULT '',               -- G 列：加急/库存=报价；返修=返修要求
  price REAL DEFAULT 0,                -- 报价数值（从 extra 解析，返修恒为 0）
  audit_sun TEXT DEFAULT '',           -- 孙审核
  audit_xu TEXT DEFAULT '',            -- 徐审核
  send_date TEXT DEFAULT '',           -- 发送日期
  sales TEXT DEFAULT '',               -- 销售（2026-11-23 新增，排在备注前一项）
  note TEXT DEFAULT '',                -- 程序内备注
  disc TEXT DEFAULT '',                -- 分组标识（同类型+编号下，用该列内容区分多行）
  seq INTEGER NOT NULL DEFAULT 0,      -- 同一 (类型,编号,disc) 组内的第几次出现（0 起）
  created_at TEXT,
  updated_at TEXT
);
-- 唯一键含 seq：允许「同类型 + 同编号 + 同内容」的多行并存
-- （例如同一项目先后返修多次、返修要求文字完全相同，两行都要留）
CREATE UNIQUE INDEX IF NOT EXISTS uq_projects ON projects(ptype, code, disc, seq);

CREATE TABLE IF NOT EXISTS meta(
  key TEXT PRIMARY KEY,
  value TEXT
);

CREATE TABLE IF NOT EXISTS settings(
  key TEXT PRIMARY KEY,
  value TEXT
);

-- 用户（首个注册的账号为管理员，之后一律普通用户）
CREATE TABLE IF NOT EXISTS users(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  username TEXT NOT NULL UNIQUE,
  display_name TEXT DEFAULT '',
  password_hash TEXT NOT NULL,
  salt TEXT NOT NULL,
  role TEXT NOT NULL DEFAULT 'user',       -- admin / user
  platform TEXT DEFAULT '',                -- 普通用户所属平台 cell/mol/path/animal
  active INTEGER DEFAULT 1,
  created_at TEXT,
  last_login TEXT
);

CREATE TABLE IF NOT EXISTS sessions(
  token TEXT PRIMARY KEY,
  user_id INTEGER NOT NULL,
  created_at TEXT,
  expires_at TEXT
);

-- 月末项目统计：一个月份 = 一份统计
CREATE TABLE IF NOT EXISTS months(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL,                      -- 如「2026年9月」
  year INTEGER,
  month INTEGER,
  status TEXT DEFAULT 'open',              -- open 填报中 / locked 已锁定
  created_by INTEGER,
  created_at TEXT,
  exported_at TEXT,
  UNIQUE(name)
);

-- 月末填报明细：某月份下、某平台、某编号、某类型
CREATE TABLE IF NOT EXISTS month_entries(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  month_id INTEGER NOT NULL,
  platform TEXT NOT NULL,                  -- cell/mol/path/animal
  ptype TEXT NOT NULL,                     -- real/urgent/stock/repair
  code TEXT NOT NULL,
  user_id INTEGER,
  updated_at TEXT,
  UNIQUE(month_id, platform, ptype, code)
);

-- 导出记录
CREATE TABLE IF NOT EXISTS exports(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  month_id INTEGER,
  user_id INTEGER,
  filename TEXT,
  path TEXT,
  created_at TEXT
);

-- 工作日志（**个人私有**：任何查询都必须带 user_id 过滤，杜绝越权读他人日志）
CREATE TABLE IF NOT EXISTS worklogs(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id INTEGER NOT NULL,               -- 归属人（隔离依据）
  log_date TEXT NOT NULL,                 -- 日志所属日期 YYYY-MM-DD（默认当天）
  title TEXT DEFAULT '',                  -- 标题 / 摘要
  content TEXT DEFAULT '',                -- 正文
  created_at TEXT,
  updated_at TEXT
);
CREATE INDEX IF NOT EXISTS ix_worklogs_user_date ON worklogs(user_id, log_date);

-- 站内通知（消息中心）：按「角色」广播，已读状态按用户存。
--   target_role='user'   → 发给所有普通账户（管理员新增项目入库时，真实/加急/返修/C端都会弹横幅，库存只留未读）
--   target_role='admin'  → 发给所有管理员（项目结项 / 审核完成时）
--   target_platform      → 按平台再收窄一层受众（**仅全服通告用**，见下）
--   popup=1 → 目标用户登录后弹「闪烁流光横幅」；popup=0 → 只在消息中心显示未读。
-- 受众 = target_role 命中的角色 **且** 平台命中 target_platform：
--   ''            → 不限制平台（对所有普通账户可见，历史通知都是这个值）
--   'cell,mol'    → 只有 cell / mol 平台的用户可见（逗号分隔，多选）
--   ⚠️ 管理员 platform 为空，所以按平台定向的通告管理员自己看不到 —— 这是刻意的：
--      通告是发给实验员干活的，管理员通过「全服通告」页面查看已发记录即可。
CREATE TABLE IF NOT EXISTS notifications(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  category TEXT NOT NULL,                 -- project_in 项目入库 / platform_done 平台完成（历史） / project_done 项目结项
  target_role TEXT NOT NULL DEFAULT 'user',
  target_platform TEXT DEFAULT '',        -- 受众平台（逗号分隔，'' = 不限平台）；全服通告用
  title TEXT NOT NULL DEFAULT '',         -- 主文案（消息中心与横幅都用它）
  body TEXT DEFAULT '',                   -- 详情（编号清单等）
  ptype TEXT DEFAULT '',                  -- 关联项目类型
  code TEXT DEFAULT '',                   -- 关联项目编号
  platform TEXT DEFAULT '',               -- 关联平台（平台完成用）
  project_id INTEGER DEFAULT 0,           -- 关联项目 id
  popup INTEGER NOT NULL DEFAULT 0,       -- 1 = 登录后弹横幅
  created_by INTEGER DEFAULT 0,           -- 触发人（管理员/实验员 id）
  created_at TEXT
);
CREATE INDEX IF NOT EXISTS ix_notif_role ON notifications(target_role, id);

CREATE TABLE IF NOT EXISTS notification_reads(
  notification_id INTEGER NOT NULL,
  user_id INTEGER NOT NULL,
  read_at TEXT,
  hidden INTEGER NOT NULL DEFAULT 0,      -- 1 = 该用户已把这条从自己的消息中心清掉
  PRIMARY KEY(notification_id, user_id)
);

-- 结项审核：项目所有被设计平台都完成后生成一条，走**三段式**：
--   draft    → 项目刚完成，**还没人提交审核**（不打任何人的待办、不发通知）
--              由最后一个打勾的人在弹窗里点「提交审核通知」→ pending
--   pending  → 审核员复核（点「审核完成」）→ audited（已复核，等管理员复审）
--   audited  → 管理员复审（点「复审通过」）→ done
--   撤回（项目退出已完成 / 复核不通过退回返工）→ void
--   ★ 2026-10-28：新增 audited。此前审核完直接 done，管理员那条「请复审」提醒
--     没有任何落地状态 —— 待审核统计立刻归 0，复审这件事整个消失在系统里。
--   ★ 2026-11-06：新增 draft。此前最后一个平台勾成 ✅ 就自动建 pending 单并给
--     审核员推通知；现在改成由打勾人自己确认「是否提交审核通知」——
--     没点提交之前，审核员什么都不会收到，项目只是静静地挂在「待提交审核」。
--   ★ 同一项目再次结项（先取消再勾回来 / 内容变更）会把这条重置成 draft。
CREATE TABLE IF NOT EXISTS project_audits(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ptype TEXT NOT NULL,
  code TEXT NOT NULL,
  project_id INTEGER DEFAULT 0,
  name TEXT DEFAULT '',
  status TEXT NOT NULL DEFAULT 'pending',   -- draft 待提交 / pending 待审核 / audited 待复审 / done 已复审 / void 已撤回
  auditor_id INTEGER DEFAULT 0,             -- 复核人（审核员）
  auditor_name TEXT DEFAULT '',
  created_at TEXT,                          -- 结项时间（项目最后一次变「已完成」的时间）
  submitted_at TEXT,                        -- 提交审核时间；空 = 还没人提交（draft）
  reviewed_at TEXT,                         -- 复核时间
  confirmer_id INTEGER DEFAULT 0,           -- 复审人（管理员）
  confirmer_name TEXT DEFAULT '',
  confirmed_at TEXT,                        -- 复审时间；空 = 还没复审
  UNIQUE(ptype, code)
);
CREATE INDEX IF NOT EXISTS ix_audits_status ON project_audits(status, id);

-- ================= 细胞冻存 =================
-- 一个冻存盒 = 一张卡片 = 一组 n_rows × n_cols 的格位（默认 9×9 = 81 格）。
CREATE TABLE IF NOT EXISTS freeze_boxes(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  kind TEXT NOT NULL DEFAULT 'cell',  -- cell=细胞冻存 / ab=抗体库（2026-12-14 共用同一套表）
  name TEXT NOT NULL DEFAULT '',      -- 盒子名（盒子 1 / 盒子 2 …）
  tank TEXT DEFAULT '',               -- 液氮罐 / 冰箱层位（可选，后续细化）
  color TEXT DEFAULT '',              -- 盒子专属色 key（blue/green/cyan/purple/amber/rose/indigo）
  n_rows INTEGER NOT NULL DEFAULT 9,  -- ⚠️ 列名不能叫 rows（窗口函数关键字）
  n_cols INTEGER NOT NULL DEFAULT 9,
  sort INTEGER NOT NULL DEFAULT 0,    -- 排列顺序
  note TEXT DEFAULT '',
  created_at TEXT,
  updated_at TEXT
);

-- 格位：建盒时一次性铺满 n_rows*n_cols 行，slot_no 从 1 开始。
-- ★ 一格一行 + UNIQUE(box_id, slot_no) —— 网格渲染是一次纯 SELECT，
--   「已占用 / 空闲」统计也只是一次 GROUP BY，不用 left join 补齐。
CREATE TABLE IF NOT EXISTS freeze_slots(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  box_id INTEGER NOT NULL,
  slot_no INTEGER NOT NULL,
  status TEXT NOT NULL DEFAULT '',    -- ''=空闲 / stored=在库（取出后即回空闲，历史看流水）
  cell_name TEXT DEFAULT '',          -- 当前存放的细胞系 / 抗体名（冗余，网格上直接显示）
  remaining REAL NOT NULL DEFAULT 0,  -- 抗体库：剩余体积 μl（每次按流水重算；细胞冻存恒为 0）
  updated_at TEXT,
  UNIQUE(box_id, slot_no)
);
CREATE INDEX IF NOT EXISTS ix_freeze_slots_box ON freeze_slots(box_id, slot_no);

-- 存取流水：每次冻存 / 复苏追加一条；可编辑/删除（2026-12-10 调整），
-- 但任何改动之后都要按「该格最新一条」重算格位状态（见 _recalc_slot）。
CREATE TABLE IF NOT EXISTS freeze_events(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  box_id INTEGER NOT NULL,
  slot_no INTEGER NOT NULL,
  action TEXT NOT NULL,               -- 细胞冻存：freeze/thaw；抗体库：in 入库 / out 取用
  cell_name TEXT DEFAULT '',
  passage TEXT DEFAULT '',            -- 代次（抗体库作「批号」）
  source TEXT DEFAULT '',             -- 细胞：人源/大鼠源/小鼠源/兔源；抗体：宿主种属 goat/rabbit/mouse/rat/human
  react_species TEXT DEFAULT '',      -- 抗体库：反应种属，逗号分隔的 key（rabbit,mouse,…）
  applications TEXT DEFAULT '',       -- 抗体库：应用，逗号分隔的 key（ihc,flow,wb,icc_if）
  tubes INTEGER DEFAULT 1,            -- 旧字段：一格一次就是 1 管，已不再写入/显示，保留兼容老数据
  volume REAL NOT NULL DEFAULT 0,     -- 抗体库：本条体积 μl（方向由 action 决定，恒存正数）
  ev_date TEXT DEFAULT '',            -- 操作日期 YYYY-MM-DD
  viability TEXT DEFAULT '',          -- 活率（复苏时填）
  person TEXT DEFAULT '',             -- 操作人姓名
  user_id INTEGER DEFAULT 0,
  note TEXT DEFAULT '',
  created_at TEXT
);
CREATE INDEX IF NOT EXISTS ix_freeze_events_slot ON freeze_events(box_id, slot_no, id);

-- 细胞 / 抗体字典（2026-12-16）：英文简称 → 中文全称 + 来源。
-- 格位 / 流水里仍只存简称（cell_name），展示时按简称（忽略大小写）查字典拼上全称；
-- 改一处字典，所有在库格位 / 历史流水的全称立刻跟着变。
CREATE TABLE IF NOT EXISTS freeze_dict(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  kind TEXT NOT NULL DEFAULT 'cell',   -- cell=细胞字典 / ab=抗体字典
  code TEXT NOT NULL DEFAULT '',       -- 简称（如 BMSC / A549 / Raw264.7）
  full_name TEXT NOT NULL DEFAULT '',  -- 中文全称
  source TEXT DEFAULT '',              -- 来源：细胞=人源…；抗体=宿主种属
  note TEXT DEFAULT '',
  created_at TEXT,
  updated_at TEXT
);
CREATE INDEX IF NOT EXISTS ix_freeze_dict_kind ON freeze_dict(kind);

-- ================= 动物笼位（2026-12-25 新增） =================
-- 固定笼位：大鼠 5×5＝25 笼（R-01…R-25），小鼠 6 列×7 行＝42 笼（M-01…M-42）。
-- 笼位由 _seed_cages 按常量一次性铺齐，前端只改内容、不增删笼位。
CREATE TABLE IF NOT EXISTS cages(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  kind TEXT NOT NULL DEFAULT 'rat',      -- rat=大鼠笼 / mouse=小鼠笼
  code TEXT NOT NULL DEFAULT '',         -- 笼号 R-01… / M-01…
  strain TEXT DEFAULT '',                -- 品系 / 品类（如 SD 大鼠、C57BL/6J）
  count INTEGER NOT NULL DEFAULT 0,      -- 只数
  sex TEXT DEFAULT '',                   -- 性别 ♂ / ♀ / ♂♀
  model TEXT DEFAULT '',                 -- 模型名称
  status TEXT NOT NULL DEFAULT 'empty',  -- ok 在养 / wait 待取材 / obs 观察期 / empty 空笼
  in_date TEXT DEFAULT '',               -- 入笼日期
  model_date TEXT DEFAULT '',            -- 造模日期
  plan TEXT DEFAULT '',                  -- 取材计划
  keeper TEXT DEFAULT '',                -- 饲养人
  last_change TEXT DEFAULT '',           -- 最近换笼日期
  note TEXT DEFAULT '',
  sort INTEGER NOT NULL DEFAULT 0,
  updated_at TEXT,
  updated_by TEXT DEFAULT '',
  UNIQUE(kind, code)
);
CREATE INDEX IF NOT EXISTS ix_cages_kind ON cages(kind, sort, id);

-- 笼位操作流水：入笼 / 编辑 / 换笼 / 取材 / 清空（按 id 倒序展示）
CREATE TABLE IF NOT EXISTS cage_logs(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  cage_id INTEGER NOT NULL,
  action TEXT NOT NULL,                  -- in / edit / change / take / empty
  note TEXT DEFAULT '',
  user_id INTEGER DEFAULT 0,
  user_name TEXT DEFAULT '',
  created_at TEXT
);
CREATE INDEX IF NOT EXISTS ix_cage_logs_cage ON cage_logs(cage_id, id);
"""

# ------------------------------------------------------------------ 路径
def get_app_dir() -> str:
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def portable_data_dir():
    """随身模式：exe 同目录有 data\\portable.flag 或已存在 data 目录时启用。"""
    app = get_app_dir()
    flag = os.path.join(app, "data", "portable.flag")
    data_dir = os.path.join(app, "data")
    if os.path.exists(flag):
        return data_dir
    # 冻结后默认随身（exe 同目录 data），非冻结默认本机用户目录
    if getattr(sys, "frozen", False):
        return data_dir
    return None


def get_data_dir() -> str:
    override = os.environ.get("PROJLIB_DATA_DIR")
    if override:
        os.makedirs(override, exist_ok=True)
        return override
    portable = portable_data_dir()
    if portable:
        os.makedirs(portable, exist_ok=True)
        return portable
    base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    path = os.path.join(base, APP_NAME, "data")
    os.makedirs(path, exist_ok=True)
    return path


def get_db_path() -> str:
    return os.path.join(get_data_dir(), "projectlib.db")


@contextmanager
def tx():
    conn = sqlite3.connect(get_db_path())
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def _migrate(conn) -> None:
    """老库升级。

    ① 补 projects.seq 列，并把唯一索引从 (ptype,code,disc) 换成带 seq 的四列。
       旧索引会阻止「同编号 + 同内容」的多行并存（同一项目多次返修会被吞掉），
       所以必须换掉；存量数据 seq 默认 0，组内本来就只有一行，迁移后依然唯一。
    ② 补 users.can_audit 列（审核权限，2026-10-14 新增）；
       补 users.can_add_project 列（添加项目权限，2026-11-19 新增）。
    ③ 补 notification_reads.hidden 列（「清空消息中心」按人隐藏，2026-10-14 新增）。
    ④ 补 notifications.target_platform 列（全服通告按平台定向，2026-10-14 新增）。
    ⑤ 补 project_audits 的复审字段（2026-10-28 新增）：
       confirmer_id / confirmer_name / confirmed_at。
       同时把**老库里所有 done** 改成 audited —— 旧版本审核员点「审核完成」就直接 done，
       系统里从来没有「复审」这一步，所以这些单子实际上都还没被管理员复审过。
       判断依据是 confirmed_at 为空：新版本复审/管理员直接审核都会写它，
       因此这条 UPDATE 天然幂等，不会把新的 done 又翻回去。
    ⑥ 回填 projects.created_at（2026-11-02 新增「按加入日期」排序）：
       早期批量导入只写了 updated_at，这里用它兜底，只填空值、幂等。
    ⑦ 补 project_audits.submitted_at（2026-11-06 新增「提交审核」这一步）：
       空值 = 还没人提交。存量单子里 pending / audited / done 都是老流程自动生单的，
       相当于早就提交过了，回填成 created_at，免得界面上显示成「未提交」。
       draft 本来就还没提交，保持空值。
    ⑧ 补 projects.sales 列（2026-11-23 新增「销售」字段）。
    ⑨ 补 freeze_events.source（细胞来源）。
    ⑩ 补 freeze_boxes.color（盒子专属色）。
    ⑪ 抗体库（2026-12-14）：freeze_boxes.kind / freeze_events.volume /
       freeze_slots.remaining —— 细胞冻存与抗体库共用同一套表，靠 kind 区分。
    ⑫ 抗体库补 react_species / applications（宿主种属之外的两个多选维度）。
    """
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(projects)")}
    if "seq" not in cols:
        conn.execute("ALTER TABLE projects ADD COLUMN seq INTEGER NOT NULL DEFAULT 0")
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='index' AND name='uq_projects'"
    ).fetchone()
    if row is not None and "seq" not in (row["sql"] or ""):
        conn.execute("DROP INDEX IF EXISTS uq_projects")
        conn.execute("CREATE UNIQUE INDEX uq_projects ON projects(ptype, code, disc, seq)")
    ucols = {r["name"] for r in conn.execute("PRAGMA table_info(users)")}
    if ucols and "can_audit" not in ucols:
        conn.execute("ALTER TABLE users ADD COLUMN can_audit INTEGER DEFAULT 0")
    if ucols and "can_add_project" not in ucols:
        conn.execute("ALTER TABLE users ADD COLUMN can_add_project INTEGER DEFAULT 0")
    ncols = {r["name"] for r in conn.execute("PRAGMA table_info(notification_reads)")}
    if ncols and "hidden" not in ncols:
        conn.execute("ALTER TABLE notification_reads ADD COLUMN hidden INTEGER NOT NULL DEFAULT 0")
    tcols = {r["name"] for r in conn.execute("PRAGMA table_info(notifications)")}
    if tcols and "target_platform" not in tcols:
        conn.execute("ALTER TABLE notifications ADD COLUMN target_platform TEXT DEFAULT ''")
    # ⑤ 结项审核补「复审」三个字段 + 把老 done 补成待复审（见 docstring）
    acols = {r["name"] for r in conn.execute("PRAGMA table_info(project_audits)")}
    if acols:
        if "confirmer_id" not in acols:
            conn.execute("ALTER TABLE project_audits ADD COLUMN confirmer_id INTEGER DEFAULT 0")
        if "confirmer_name" not in acols:
            conn.execute("ALTER TABLE project_audits ADD COLUMN confirmer_name TEXT DEFAULT ''")
        if "confirmed_at" not in acols:
            conn.execute("ALTER TABLE project_audits ADD COLUMN confirmed_at TEXT")
        conn.execute("UPDATE project_audits SET status='audited' "
                     "WHERE status='done' AND COALESCE(confirmed_at,'')=''")
        # ⑦ 提交审核时间（2026-11-06）：老单子都是自动生单 = 已经提交过，回填结项时间
        if "submitted_at" not in acols:
            conn.execute("ALTER TABLE project_audits ADD COLUMN submitted_at TEXT")
            conn.execute(
                "UPDATE project_audits SET submitted_at=COALESCE(NULLIF(created_at,''),'') "
                "WHERE status IN ('pending','audited','done') "
                "  AND COALESCE(submitted_at,'')=''")
    # ⑥ 回填 projects.created_at（2026-11-02 新增「按加入日期」排序）：
    #    早期版本的批量导入只写了 updated_at，命中 created_at 为空的行。
    #    用 updated_at 兜底，实在没有就填当前时间；只填空值，天然幂等，
    #    不会把已有的真实加入时间覆盖掉。
    pcols = {r["name"] for r in conn.execute("PRAGMA table_info(projects)")}
    # ⑧ 补 projects.sales 列（2026-11-23 新增「销售」字段，位置在备注前一项）。
    #    老库没有该列，ALTER 后默认空串；导入源表也不再覆盖它（见 upsert_projects_bulk）。
    if pcols and "sales" not in pcols:
        conn.execute("ALTER TABLE projects ADD COLUMN sales TEXT DEFAULT ''")
    # ⑨ 补 freeze_events.source（2026-12-10：管数改成「来源」，一格一次就是 1 管）。
    #    tubes 列保留不动：老记录还靠它显示，新记录一律按 1 管处理。
    ecols = {r["name"] for r in conn.execute("PRAGMA table_info(freeze_events)")}
    if ecols and "source" not in ecols:
        conn.execute("ALTER TABLE freeze_events ADD COLUMN source TEXT DEFAULT ''")

    # ⑩ 补 freeze_boxes.color（2026-12-10 晚：每个盒子一个专属色，便于一眼区分）。
    #   老盒子回填一次随机色 —— 只在「空色」时填，不覆盖用户已经有的取值。
    bcols = {r["name"] for r in conn.execute("PRAGMA table_info(freeze_boxes)")}
    if bcols and "color" not in bcols:
        conn.execute("ALTER TABLE freeze_boxes ADD COLUMN color TEXT DEFAULT ''")
        bcols.add("color")
    if "color" in bcols:
        # 逐个挑「还没被别的盒子占用」的颜色，7 个以内必然互不相同；
        # 全占满之后才允许重复。纯 random 很容易两个相邻盒子撞成同一个色。
        used = {r["color"] for r in conn.execute(
            "SELECT color FROM freeze_boxes WHERE COALESCE(color,'')<>''")}
        stale = [r["id"] for r in conn.execute(
            "SELECT id FROM freeze_boxes WHERE COALESCE(color,'')='' ORDER BY sort, id")]
        for bid in stale:
            free = [c for c in FREEZE_BOX_COLORS if c not in used] or FREEZE_BOX_COLORS
            pick = random.choice(free)
            used.add(pick)
            conn.execute("UPDATE freeze_boxes SET color=? WHERE id=?", (pick, bid))

    # ⑪ 抗体库（2026-12-14）：盒子加 kind，流水加 volume，格位缓存 remaining。
    #    · 老库全部盒子 kind='cell' —— 默认值就是 cell，不用回填；
    #    · freeze_slots.remaining 是**派生值**，每次走 _recalc_slot 重算，
    #      这里只加列，老库全是 0（细胞冻存本来就不看体积）。
    if bcols and "kind" not in bcols:
        conn.execute("ALTER TABLE freeze_boxes ADD COLUMN kind TEXT NOT NULL DEFAULT 'cell'")
    ecols = {r["name"] for r in conn.execute("PRAGMA table_info(freeze_events)")}
    if ecols and "volume" not in ecols:
        conn.execute("ALTER TABLE freeze_events ADD COLUMN volume REAL NOT NULL DEFAULT 0")
    # ⑫ 抗体库补「反应种属 / 应用」（2026-12-14 用户指定）：逗号分隔的 key
    if ecols and "react_species" not in ecols:
        conn.execute("ALTER TABLE freeze_events ADD COLUMN react_species TEXT DEFAULT ''")
    if ecols and "applications" not in ecols:
        conn.execute("ALTER TABLE freeze_events ADD COLUMN applications TEXT DEFAULT ''")
    scols = {r["name"] for r in conn.execute("PRAGMA table_info(freeze_slots)")}
    if scols and "remaining" not in scols:
        conn.execute("ALTER TABLE freeze_slots ADD COLUMN remaining REAL NOT NULL DEFAULT 0")
    # ⑬ 细胞字典（2026-12-16）：抗体库不需要字典（一个抗体只占一格），
    #    清掉误建的抗体词条（表由 SCHEMA 建好；老库没有这张表时 executescript 刚补上）
    try:
        conn.execute("DELETE FROM freeze_dict WHERE kind<>'cell'")
    except sqlite3.OperationalError:
        pass
    if "created_at" in pcols:
        conn.execute(
            "UPDATE projects SET created_at = "
            "COALESCE(NULLIF(updated_at,''), datetime('now','localtime')) "
            "WHERE COALESCE(created_at,'') = ''")


def init_db() -> None:
    with tx() as conn:
        conn.executescript(SCHEMA)
        _migrate(conn)
        _seed_cages(conn)


# ------------------------------------------------------------------ 项目
def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


# 排序表达式：先按类型分组（真实→加急→库存→返修），再按所选维度
#   code    → 按编号（A99 排在 A100 前面，用长度再字典序，避免字符串比较的坑）
#   created → 按「加入日期」（项目进库时间，见 _JOIN_AT）
#   src     → 按源表录入顺序（保序，导入后与 Excel 行序一致）
_CODE_KEYS = ("UPPER(SUBSTR(code,1,1))", "LENGTH(code)", "UPPER(code)")

# 「加入日期」：项目真正进库的时间。早期版本的批量导入只写了 updated_at、
# 没写 created_at（见 upsert_projects_bulk 的迁移修复），所以这里用 updated_at
# 兜底，保证老数据也能按日期排，不会整批挤到一端。
_JOIN_AT = "COALESCE(NULLIF(created_at,''), NULLIF(updated_at,''), '')"

# 类型排序表达式：**由 TYPES 生成**，新增类型时不用再回来改 SQL
#   （真实 0 → 加急 1 → 库存 2 → 返修 3 → C端 4，未知类型排最后）
_TYPE_RANK_SQL = "CASE ptype " + " ".join(
    f"WHEN '{k}' THEN {i}" for i, (k, _l) in enumerate(TYPES)
) + f" ELSE {len(TYPES)} END"


def _order_sql(sort: str, direction: str, group: str = "type") -> str:
    """排序 SQL。

    group="type" → 先按类型分组（真实→加急→库存→返修），组内再按所选维度；
    group="all"  → 不分组，全局按所选维度排（编号就是唯一坐标，
                   A393 直接排到 393 该在的位置，不管它属于哪个类型）。

    ★ 返修组的例外（默认档才有）：返修是零散补录的返工单，编号常与原型项目重复，
      按编号排看不出「谁最新」。所以「按编号 + 正序」（也就是默认档）下，
      分组模式里的返修组改按**加入日期倒序**排，新加入的排在返修组最上方。
      用户一旦显式改排序（按加入日期 / 按录入顺序 / 倒序），就完全按所选来。
    """
    grouped = str(group).lower() != "all"
    head = ""
    if grouped:
        head = f"{_TYPE_RANK_SQL}, "
    s = str(sort).lower()
    if s == "created":
        # 显式按加入日期：所有类型组内都按入库时间（方向由正序 / 倒序决定）
        return f"ORDER BY {head}{_JOIN_AT} {direction}, id {direction}"
    if s == "src":
        return f"ORDER BY {head}src_row {direction}, id {direction}"
    code_part = ", ".join(f"{k} {direction}" for k in _CODE_KEYS)
    if not grouped or direction != "ASC":
        return f"ORDER BY {head}{code_part}, id {direction}"
    # 默认档（分组 + 编号 + 正序）：返修组按加入日期倒序（新的在上），其它组按编号
    repair_at = f"CASE WHEN ptype='repair' THEN {_JOIN_AT} END DESC"
    others = ", ".join(
        f"CASE WHEN ptype='repair' THEN NULL ELSE {k} END {direction}" for k in _CODE_KEYS)
    return (f"ORDER BY {head}{repair_at}, {others}, "
            f"CASE WHEN ptype='repair' THEN id END DESC, id {direction}")


def _completed_sql() -> tuple:
    """整项已完成的 SQL 条件（与 project_status 同口径）：
    至少 1 个平台是 ✅，且所有平台都只能是 ✅ 或 "/"（未设计）。
    空白 / ❌ 都算未完成。返回 (sql, args)。"""
    any_done = " OR ".join(f"TRIM(COALESCE({c},''))=?" for c in PLATFORM_KEYS)
    all_settled = " AND ".join(f"TRIM(COALESCE({c},'')) IN (?,?)" for c in PLATFORM_KEYS)
    args = [ST_DONE] * len(PLATFORM_KEYS) + [ST_NONE, ST_DONE] * len(PLATFORM_KEYS)
    return f"(({any_done}) AND ({all_settled}))", args


def list_projects(ptype: str = "", search: str = "", platform: str = "",
                  status: str = "", page: int = 1, page_size: int = 50,
                  order: str = "asc", sort: str = "code",
                  group: str = "type") -> dict:
    """按条件分页查询项目库。

    筛选分三层：类型 ptype → 平台 platform → 完成情况 status，后一层在前一层限定内生效：
      · 选了 platform：只保留**设计了该平台**（值 ≠ "/"）的项目；
      · status（与是否选平台无关）：
          platform 已选：
            "done" / "✅" → 该平台已完成（= ✅）
            "undone"      → 该平台未完成（含空白：≠ "/" 且 ≠ "✅"）
            "❌" / "/"    → 旧接口兼容，按该平台单值精确匹配
          platform 未选：
            "done" / "✅" → 整项已完成（编号后带「已完成」标签的项目）
            "undone"      → 整项未完成（没有「已完成」标签的项目）
        整项完成口径与 project_status 一致：至少设计 1 个平台，且参与的平台全部 ✅。
    """
    where, args = [], []
    if ptype:
        where.append("ptype=?")
        args.append(ptype)
    if search:
        # 销售列也参与搜索（业务常按销售名找项目）
        where.append("(code LIKE ? OR name LIKE ? OR extra LIKE ? OR COALESCE(sales,'') LIKE ?)")
        like = f"%{search}%"
        args += [like, like, like, like]
    col = platform if platform in PLATFORM_KEYS else ""
    if col and status == ST_NONE:
        # 旧接口兼容：只看「该平台未设计」，不能再叠加 <> "/" 否则永远为空
        where.append(f"TRIM(COALESCE({col},''))=?")
        args.append(ST_NONE)
    elif col:
        # 平台层：只留设计了该平台的项目（空白 = 设计了未完成，仍算设计了）
        where.append(f"TRIM(COALESCE({col},''))<>?")
        args.append(ST_NONE)
        if status == "undone":
            where.append(f"TRIM(COALESCE({col},''))<>?")
            args.append(ST_DONE)
        elif status in ("done", ST_DONE):
            where.append(f"TRIM(COALESCE({col},''))=?")
            args.append(ST_DONE)
        elif status == ST_UNDONE:
            where.append(f"TRIM(COALESCE({col},''))=?")
            args.append(status)
    elif status in ("done", ST_DONE):
        sql, a = _completed_sql()
        where.append(sql)
        args += a
    elif status == "undone":
        sql, a = _completed_sql()
        where.append(f"NOT {sql}")
        args += a
    sql_where = ("WHERE " + " AND ".join(where)) if where else ""
    # 排序：默认按类型分组 + 编号（A99 < A100，符合项目库直觉）；
    # sort="created" 按加入日期（入库时间）、sort="src" 按源表录入顺序；
    # group="all" 不分组、全局混排。默认档下返修组按加入日期倒序（见 _order_sql）。
    dir_sql = "DESC" if str(order).lower() == "desc" else "ASC"
    order_sql = _order_sql(sort, dir_sql, group)
    with tx() as conn:
        total = conn.execute(f"SELECT COUNT(*) n FROM projects {sql_where}", args).fetchone()["n"]
        rows = conn.execute(
            f"SELECT * FROM projects {sql_where} {order_sql} LIMIT ? OFFSET ?",
            args + [page_size, (page - 1) * page_size],
        ).fetchall()
    return {"total": total, "page": page, "page_size": page_size,
            "rows": [dict(r) for r in rows]}


def all_projects(ptype: str = "") -> list:
    where, args = ("WHERE ptype=?" if ptype else ""), ([ptype] if ptype else [])
    order = f"ORDER BY {_TYPE_RANK_SQL}, src_row, id"
    with tx() as conn:
        rows = conn.execute(
            f"SELECT * FROM projects {where} {order}", args
        ).fetchall()
    return [dict(r) for r in rows]


def get_project(pid: int):
    with tx() as conn:
        row = conn.execute("SELECT * FROM projects WHERE id=?", (pid,)).fetchone()
    return dict(row) if row else None


def get_project_by_code(ptype: str, code: str, extra: str = ""):
    with tx() as conn:
        row = conn.execute(
            "SELECT * FROM projects WHERE ptype=? AND code=? AND disc=?",
            (ptype, code, str(extra or "").strip() if ptype != "repair" else (str(extra or "").strip() or "")),
        ).fetchone()
    return dict(row) if row else None


def find_by_codes(ptype: str, codes: list) -> list:
    """按类型 + 编号批量取，保持传入编号的顺序；同一编号多条按 src_row 排序。

    编号匹配**忽略大小写**（库里存的都是大写，用户可能填小写），
    返回的 code 统一为库中的原始大写形式。
    """
    if not codes:
        return []
    with tx() as conn:
        found = {}
        for chunk_start in range(0, len(codes), 500):
            chunk = [str(c) for c in codes[chunk_start:chunk_start + 500]]
            marks = ",".join("?" * len(chunk))
            rows = conn.execute(
                f"""SELECT * FROM projects
                    WHERE ptype=? AND UPPER(code) IN ({marks})
                    ORDER BY src_row, id""",
                [ptype] + [c.upper() for c in chunk],
            ).fetchall()
            for r in rows:
                # 以库中 code 的大写形式作为键，方便下面按用户输入匹配
                found.setdefault(str(r["code"]).upper(), []).append(dict(r))
    result = []
    for code in codes:
        for row in found.get(str(code).strip().upper(), []):
            result.append(row)
    return result


def _disc_of(payload: dict) -> str:
    """分组标识：同类型 + 同编号下，用「返修要求 / 报价说明」把多行分成若干组。

    注意：**不再把「内容相同」当成同一条**。同一项目返修多次、要求文字一样
    （例如都是「补实验」）时是两条真实记录，靠 seq 区分并存。
    """
    return str(payload.get("extra") or "").strip()


def _default_seq(conn, ptype: str, code: str, disc: str,
                 payload: dict) -> int:
    """手工新增单条时决定 seq：显式给了就用给的，否则接在该组已有行后面。"""
    if payload.get("seq") not in (None, ""):
        try:
            return int(payload["seq"])
        except (TypeError, ValueError):
            pass
    row = conn.execute(
        "SELECT COALESCE(MAX(seq), -1) AS m FROM projects WHERE ptype=? AND code=? AND disc=?",
        (ptype, code, disc),
    ).fetchone()
    return int(row["m"]) + 1


def upsert_projects_bulk(rows: list) -> tuple:
    """批量 upsert（单连接单事务）。

    判存键 = (ptype, code, disc, seq)。导入时 seq 由 importer 按源表里
    「同编号+同内容」的第几次出现算出，因此：
      - 源表里两行完全相同的内容 → seq 不同 → 两行都保留；
      - 同一份文件重复导入 → seq 相同 → 覆盖更新，不会翻倍。
    返回 (created, updated, created_items)：
      created_items = [{"ptype":..., "code":..., "name":..., "cell":..., "mol":...,
                        "path":..., "animal":...}, ...] 本次**新增**的行，
      供上层（导入接口）生成「xx项目已入库」通知 —— 带上四平台状态，
      通知才能按「状态为 "/" 的平台不打扰」的规则算受众（见 server._live_platforms）。
    """
    if not rows:
        return 0, 0, []

    # 先算出每行的 fields（复用单条逻辑的构造方式，保证字段一致）
    prepared = []
    for payload in rows:
        ptype = (payload.get("ptype") or "").strip()
        code = str(payload.get("code") or "").strip()
        if not ptype or not code:
            continue
        disc = _disc_of(payload)
        try:
            seq = int(payload.get("seq") or 0)
        except (TypeError, ValueError):
            seq = 0
        prepared.append((ptype, code, disc, seq, {
            "name": str(payload.get("name") or "").strip(),
            "src_row": int(payload.get("src_row") or 0),
            "cell": str(payload.get("cell") or ""), "mol": str(payload.get("mol") or ""),
            "path": str(payload.get("path") or ""), "animal": str(payload.get("animal") or ""),
            "extra": str(payload.get("extra") or ""),
            "price": float(payload.get("price") or 0),
            "audit_sun": str(payload.get("audit_sun") or ""),
            "audit_xu": str(payload.get("audit_xu") or ""),
            "send_date": str(payload.get("send_date") or ""),
            "sales": str(payload.get("sales") or ""),
            "note": str(payload.get("note") or ""),
        }, "sales" in payload))
    if not prepared:
        return 0, 0, []

    created = updated = 0
    created_items = []
    now = _now()
    cols = ("name", "src_row", "cell", "mol", "path", "animal",
            "extra", "price", "audit_sun", "audit_xu", "send_date", "sales", "note")
    with tx() as conn:
        for ptype, code, disc, seq, fields, has_sales in prepared:
            row = conn.execute(
                "SELECT id FROM projects WHERE ptype=? AND code=? AND disc=? AND seq=?",
                (ptype, code, disc, seq),
            ).fetchone()
            if row:
                # ★ sales 是程序内字段、源表里没有：导入时不带这个键就**保留库里的值**，
                #   否则每次导入都会把手工填的销售清空（其余字段源表是权威，照旧覆盖）。
                upd = cols if has_sales else tuple(k for k in cols if k != "sales")
                sets = ", ".join(f"{k}=?" for k in upd)
                conn.execute(
                    f"UPDATE projects SET {sets}, updated_at=? WHERE id=?",
                    [fields[k] for k in upd] + [now, row["id"]],
                )
                updated += 1
            else:
                # created_at 必须一起写：它才是「加入日期」（导出 / 按日期排序都用它）。
                # 早先这里漏了，导入进来的项目 created_at 为空，按日期排只能靠 updated_at 兜底。
                collist = ", ".join(("ptype", "code", "disc", "seq") + cols
                                    + ("created_at", "updated_at"))
                marks = ", ".join("?" * (4 + len(cols) + 2))
                conn.execute(
                    f"INSERT INTO projects ({collist}) VALUES ({marks})",
                    [ptype, code, disc, seq] + [fields[k] for k in cols] + [now, now],
                )
                created += 1
                created_items.append({
                    "ptype": ptype, "code": code, "name": fields["name"],
                    "cell": fields["cell"], "mol": fields["mol"],
                    "path": fields["path"], "animal": fields["animal"],
                })
    return created, updated, created_items


def upsert_project(payload: dict) -> int:
    """手工新增/更新单条。

    - 带 seq（或库里已有同组行）→ 按 (ptype, code, disc, seq) 定位；
    - 未带 seq 且该组已存在 → seq 取组内最大值 +1，**新增一次出现**，
      而不是覆盖旧行（同一项目多次返修/多次报价都必须留下）。
      想改已有那条，请走 PUT /api/projects/<id> 的编辑弹窗。
    """
    ptype = (payload.get("ptype") or "").strip()
    code = str(payload.get("code") or "").strip()
    if not ptype or not code:
        raise ValueError("项目类型与项目编号不能为空")
    disc = _disc_of(payload)
    fields = {
        "ptype": ptype, "code": code, "disc": disc,
        "name": str(payload.get("name") or "").strip(),
        "src_row": int(payload.get("src_row") or 0),
        "cell": str(payload.get("cell") or ""), "mol": str(payload.get("mol") or ""),
        "path": str(payload.get("path") or ""), "animal": str(payload.get("animal") or ""),
        "extra": str(payload.get("extra") or ""),
        "price": float(payload.get("price") or 0),
        "audit_sun": str(payload.get("audit_sun") or ""),
        "audit_xu": str(payload.get("audit_xu") or ""),
        "send_date": str(payload.get("send_date") or ""),
        "sales": str(payload.get("sales") or ""),
        "note": str(payload.get("note") or ""),
    }
    has_sales = "sales" in payload
    with tx() as conn:
        # 手工新增且没带源表行号：排到该类型末尾（src_row=0 会冲到列表最前面，
        # 让人误以为「没入库」或「排序乱了」）
        if not fields["src_row"]:
            mx = conn.execute(
                "SELECT COALESCE(MAX(src_row), 0) AS m FROM projects WHERE ptype=?",
                (ptype,),
            ).fetchone()["m"]
            fields["src_row"] = int(mx) + 1
        seq = _default_seq(conn, ptype, code, disc, payload)
        row = conn.execute(
            "SELECT id FROM projects WHERE ptype=? AND code=? AND disc=? AND seq=?",
            (ptype, code, disc, seq),
        ).fetchone()
        if row:
            upd = [k for k in fields if k not in ("ptype", "code", "disc")]
            if not has_sales:
                upd = [k for k in upd if k != "sales"]     # 没传就不动库里的销售值
            sets = ", ".join(f"{k}=?" for k in upd)
            args = [fields[k] for k in upd]
            conn.execute(
                f"UPDATE projects SET {sets}, updated_at=? WHERE id=?",
                args + [_now(), row["id"]],
            )
            return row["id"]
        keys = list(fields.keys()) + ["seq"]
        conn.execute(
            f"INSERT INTO projects({','.join(keys)},created_at,updated_at) "
            f"VALUES({','.join('?' * len(keys))},?,?)",
            [fields[k] for k in fields] + [seq, _now(), _now()],
        )
        return conn.execute("SELECT last_insert_rowid() AS id").fetchone()["id"]


def update_project(pid: int, payload: dict) -> None:
    """更新项目。

    **允许修改「归属类型」(ptype) 与「编号」(code)**：项目从库存转加急这类
    场景不需要删掉重建。换组时自动重算 seq，避开唯一键 (ptype,code,disc,seq)
    冲突；月末填报里引用了该编号的记录也一并跟着换类型/编号（冲突则跳过）。
    """
    allowed = ["name", "cell", "mol", "path", "animal", "extra", "price",
               "audit_sun", "audit_xu", "send_date", "sales", "note"]
    with tx() as conn:
        row = conn.execute("SELECT * FROM projects WHERE id=?", (pid,)).fetchone()
        if not row:
            return
        fields = {k: payload[k] for k in allowed if k in payload}

        new_ptype = str(payload.get("ptype") or row["ptype"]).strip() or row["ptype"]
        new_code = str(payload.get("code") or row["code"]).strip() or row["code"]
        # extra 就是 disc（分组标识），改了它等于换了分组
        new_disc = str(fields.get("extra", row["disc"]) or "").strip()

        seq = row["seq"]
        if (new_ptype, new_code, new_disc) != (row["ptype"], row["code"], row["disc"]):
            mx = conn.execute(
                "SELECT COALESCE(MAX(seq), -1) AS m FROM projects "
                "WHERE ptype=? AND code=? AND disc=?",
                (new_ptype, new_code, new_disc),
            ).fetchone()["m"]
            seq = int(mx) + 1

        sets = ", ".join(f"{k}=?" for k in fields)
        args = list(fields.values())
        sets = (sets + ", " if sets else "") + "ptype=?, code=?, disc=?, seq=?"
        args += [new_ptype, new_code, new_disc, seq]
        conn.execute(
            f"UPDATE projects SET {sets}, updated_at=? WHERE id=?",
            args + [_now(), pid],
        )

        # 月末填报按 (月, 平台, 类型, 编号) 关联；类型/编号变了要跟着走，
        # 否则历史填报会变成「查不到对应项目」的孤儿记录。
        if (new_ptype, new_code) != (row["ptype"], row["code"]):
            conn.execute(
                "UPDATE OR IGNORE month_entries SET ptype=?, code=? "
                "WHERE ptype=? AND code=?",
                (new_ptype, new_code, row["ptype"], row["code"]),
            )


def delete_projects(ids: list) -> int:
    ids = [int(i) for i in (ids or [])]
    if not ids:
        return 0
    with tx() as conn:
        marks = ",".join("?" * len(ids))
        conn.execute(f"DELETE FROM projects WHERE id IN ({marks})", ids)
    return len(ids)


def clear_type(ptype: str = "") -> int:
    with tx() as conn:
        if ptype:
            n = conn.execute("SELECT COUNT(*) n FROM projects WHERE ptype=?", (ptype,)).fetchone()["n"]
            conn.execute("DELETE FROM projects WHERE ptype=?", (ptype,))
        else:
            n = conn.execute("SELECT COUNT(*) n FROM projects").fetchone()["n"]
            conn.execute("DELETE FROM projects")
    return n


# ------------------------------------------------------------------ 统计
def _pct(done: int, total: int) -> float:
    return round(done * 100.0 / total, 1) if total else 0.0


def platform_val(row: dict, key: str) -> str:
    return (row.get(key) or "").strip()


def platform_designed(row: dict, key: str) -> bool:
    """该项目是否设计了该平台的实验：只要不是「/」就算设计了（空白=设计了但未完成）。"""
    return platform_val(row, key) != ST_NONE


def platform_finished(row: dict, key: str) -> bool:
    """该平台实验是否已完成：必须明确为 ✅。"""
    return platform_val(row, key) == ST_DONE


def project_status(row: dict) -> dict:
    """项目整体状态。
    参与平台 = 所有「设计了」的平台（值 ≠ "/"，含空白）；
    全部参与平台 ✅ → 已完成；否则未完成。
    返回 {designed, done, total_designed, completed}
    """
    designed = [k for k, _ in PLATFORMS if platform_designed(row, k)]
    done = [k for k in designed if platform_finished(row, k)]
    return {
        "designed": designed,
        "done": done,
        "total_designed": len(designed),
        "completed": len(designed) > 0 and len(designed) == len(done),
    }


def dashboard() -> dict:
    with tx() as conn:
        rows = conn.execute("SELECT * FROM projects").fetchall()
    rows = [dict(r) for r in rows]
    by_type = {}
    for key, label in TYPES:
        sub = [r for r in rows if r["ptype"] == key]
        by_type[key] = {
            "key": key, "label": label, "count": len(sub),
            "price": round(sum(r["price"] or 0 for r in sub), 2),
            "done": sum(1 for r in sub if project_status(r)["completed"]),
        }
    # 各平台完成情况：
    #   total   = 设计了该平台的项目数（值 ≠ "/"，含空白）
    #   done    = 该平台 ✅
    #   undone  = 该平台 ❌ 或 空白（设计了但没完成）
    #   none    = 该平台 "/"（未设计）—— 仅作展示，不计入完成率
    platforms = []
    for key, label in PLATFORMS:
        designed = [r for r in rows if platform_designed(r, key)]
        done = sum(1 for r in designed if platform_finished(r, key))
        undone = len(designed) - done
        none = sum(1 for r in rows if platform_val(r, key) == ST_NONE)
        platforms.append({
            "key": key, "label": label, "total": len(designed),
            "done": done, "undone": undone, "none": none,
            "pct": _pct(done, len(designed)),
        })
    total_price = round(sum(r["price"] or 0 for r in rows), 2)
    return {
        "total": len(rows),
        "total_price": total_price,
        "by_type": [by_type[k] for k, _ in TYPES],
        "platforms": platforms,
    }


def _platform_done(row: dict) -> int:
    """该记录已完成的平台数（供兼容调用）。"""
    return sum(1 for key, _ in PLATFORMS if platform_finished(row, key))


# ------------------------------------------------------------------ 设置
DEFAULT_SETTINGS = {
    "export_dir": "",
    "company_name": "",
}


def get_settings() -> dict:
    with tx() as conn:
        rows = conn.execute("SELECT key, value FROM settings").fetchall()
    data = dict(DEFAULT_SETTINGS)
    data.update({r["key"]: r["value"] for r in rows})
    return data


def update_settings(payload: dict) -> dict:
    with tx() as conn:
        for k, v in payload.items():
            conn.execute(
                "INSERT INTO settings(key,value) VALUES(?,?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (k, "" if v is None else str(v)),
            )
    return get_settings()


def set_meta(key: str, value: str) -> None:
    with tx() as conn:
        conn.execute(
            "INSERT INTO meta(key,value) VALUES(?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value),
        )


def get_meta(key: str, default: str = "") -> str:
    with tx() as conn:
        row = conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return row["value"] if row else default


def data_info() -> dict:
    info = {"data_dir": get_data_dir(), "db_path": get_db_path()}
    try:
        info["db_size"] = os.path.getsize(get_db_path())
    except OSError:
        info["db_size"] = 0
    with tx() as conn:
        info["total"] = conn.execute("SELECT COUNT(*) n FROM projects").fetchone()["n"]
    info["source_file"] = get_meta("source_file", "")
    info["last_import"] = get_meta("last_import", "")
    return info


# ================================================================== 月末项目统计
def _month_public(row: dict) -> dict:
    return {
        "id": row["id"],
        "name": row["name"],
        "year": row.get("year") or 0,
        "month": row.get("month") or 0,
        "status": row.get("status") or "open",
        "status_name": {"open": "填报中", "locked": "已锁定"}.get(row.get("status"), "填报中"),
        "created_at": row.get("created_at") or "",
        "exported_at": row.get("exported_at") or "",
    }


def list_months() -> list:
    with tx() as conn:
        rows = conn.execute(
            "SELECT * FROM months ORDER BY year DESC, month DESC, id DESC"
        ).fetchall()
    return [_month_public(dict(r)) for r in rows]


def get_month(mid: int):
    with tx() as conn:
        row = conn.execute("SELECT * FROM months WHERE id=?", (mid,)).fetchone()
    return _month_public(dict(row)) if row else None


def create_month(name: str, year: int = 0, month: int = 0, created_by: int = 0) -> dict:
    name = (name or "").strip()
    if not name:
        raise ValueError("月份名称不能为空")
    with tx() as conn:
        if conn.execute("SELECT 1 FROM months WHERE name=?", (name,)).fetchone():
            raise ValueError(f"「{name}」已存在")
        cur = conn.execute(
            "INSERT INTO months(name,year,month,status,created_by,created_at,exported_at) "
            "VALUES(?,?,?,?,?,?,'')",
            (name, int(year or 0), int(month or 0), "open", created_by,
             _now()),
        )
        return _month_public(dict(conn.execute(
            "SELECT * FROM months WHERE id=?", (cur.lastrowid,)).fetchone()))


def delete_month(mid: int) -> None:
    with tx() as conn:
        conn.execute("DELETE FROM month_entries WHERE month_id=?", (mid,))
        conn.execute("DELETE FROM months WHERE id=?", (mid,))


def update_month(mid: int, name=None, year=None, month=None) -> dict:
    """改月份名称 / 年份 / 月份（月份建错了不必删库重建）。

    - 只更新显式传入的字段（None = 保持原值），所以「只改名」或「只改年月」都能用。
    - 名称仍受 UNIQUE(name) 约束；已填写的填报明细（month_entries）完全不动。
    """
    with tx() as conn:
        row = conn.execute("SELECT * FROM months WHERE id=?", (mid,)).fetchone()
        if not row:
            raise ValueError("该月份不存在")
        sets, args = [], []
        if name is not None:
            nm = str(name).strip()
            if not nm:
                raise ValueError("月份名称不能为空")
            if conn.execute("SELECT id FROM months WHERE name=? AND id<>?",
                            (nm, mid)).fetchone():
                raise ValueError(f"「{nm}」已存在")
            sets.append("name=?")
            args.append(nm)
        if year is not None and str(year).strip() != "":
            try:
                yv = int(year)
            except (TypeError, ValueError):
                raise ValueError("年份不合法")
            if yv and not (1900 <= yv <= 2200):
                raise ValueError("年份需在 1900-2200 之间")
            sets.append("year=?")
            args.append(yv)
        if month is not None and str(month).strip() != "":
            try:
                mv = int(month)
            except (TypeError, ValueError):
                raise ValueError("月份不合法")
            if mv and not (1 <= mv <= 12):
                raise ValueError("月份需在 1-12 之间")
            sets.append("month=?")
            args.append(mv)
        if not sets:
            return _month_public(dict(row))
        args.append(mid)
        conn.execute(f"UPDATE months SET {', '.join(sets)} WHERE id=?", args)
        return _month_public(dict(conn.execute(
            "SELECT * FROM months WHERE id=?", (mid,)).fetchone()))


def set_month_status(mid: int, status: str) -> None:
    if status not in ("open", "locked"):
        raise ValueError("状态不合法")
    with tx() as conn:
        conn.execute("UPDATE months SET status=? WHERE id=?", (status, mid))


def touch_month_exported(mid: int) -> None:
    with tx() as conn:
        conn.execute("UPDATE months SET exported_at=? WHERE id=?", (_now(), mid))


def list_entries(mid: int, platform: str = "", ptype: str = "") -> list:
    where, args = ["month_id=?"], [mid]
    if platform:
        where.append("platform=?")
        args.append(platform)
    if ptype:
        where.append("ptype=?")
        args.append(ptype)
    with tx() as conn:
        rows = conn.execute(
            f"SELECT * FROM month_entries WHERE {' AND '.join(where)} "
            "ORDER BY platform, id", args
        ).fetchall()
    return [dict(r) for r in rows]


def add_entry(mid: int, platform: str, ptype: str, code: str, user_id: int = 0) -> int:
    platform = (platform or "").strip()
    ptype = (ptype or "").strip()
    code = str(code or "").strip()
    if platform not in PLATFORM_KEYS:
        raise ValueError("平台不合法")
    if ptype not in TYPE_NAME:
        raise ValueError("项目类型不合法")
    if not code:
        raise ValueError("项目编号不能为空")
    with tx() as conn:
        row = conn.execute(
            "SELECT id FROM month_entries WHERE month_id=? AND platform=? AND ptype=? AND code=?",
            (mid, platform, ptype, code)).fetchone()
        if row:
            return row["id"]
        cur = conn.execute(
            "INSERT INTO month_entries(month_id,platform,ptype,code,user_id,updated_at) "
            "VALUES(?,?,?,?,?,?)",
            (mid, platform, ptype, code, user_id, _now()))
        return cur.lastrowid


def add_entries(mid: int, platform: str, ptype: str, codes: list, user_id: int = 0) -> dict:
    """批量添加 / 更新（同编号同平台同类型视为同一条）。

    编号统一转大写（项目库编号均为大写），小写输入也能与已有记录正确去重。
    """
    codes = [(str(c).strip().upper()) for c in (codes or []) if str(c).strip()]
    added = 0
    skipped = []
    seen = set()
    for code in codes:
        if code in seen:
            continue
        seen.add(code)
        with tx() as conn:
            dup = conn.execute(
                "SELECT 1 FROM month_entries WHERE month_id=? AND platform=? AND ptype=? "
                "AND UPPER(code)=?",
                (mid, platform, ptype, code)).fetchone()
        if dup:
            continue
        try:
            add_entry(mid, platform, ptype, code, user_id)
            added += 1
        except Exception:  # noqa: BLE001
            skipped.append(code)
    return {"added": added, "skipped": skipped}


def sync_entries(mid: int, platform: str, groups: list, user_id: int = 0) -> dict:
    """把某月份、某平台的填报**整体同步**成提交的内容（月末「编辑编号」弹窗用）。

    与逐条增删的差别：这是「所见即所得」的整体替换 ——
      · 提交里没有的旧编号 → 删除；
      · 编号还在但换了类型 → **原地改 ptype**（记录 id 不变，填报人不变）；
      · 新出现的编号 → 新增；
      · 什么都没变的 → 原样保留。

    groups = [(ptype, [code, ...]), ...]，本次提交的全部编号（四类一起给）。
    前端弹窗会把该平台四类现有编号**全部回填**，所以某个类型框留空 = 该类型下没有编号。
    ※ 同一编号出现在两个类型下会各记一条（唯一键含 ptype），这是允许的。
    """
    platform = (platform or "").strip()
    if platform not in PLATFORM_KEYS:
        raise ValueError("平台不合法")

    targets, seen, by_type = [], set(), {}
    for ptype, codes in groups or []:
        ptype = (ptype or "").strip()
        if ptype not in TYPE_NAME:
            raise ValueError("项目类型不合法")
        for c in codes or []:
            code = str(c).strip().upper()
            if not code or (ptype, code) in seen:
                continue
            seen.add((ptype, code))
            targets.append((ptype, code))
            by_type[ptype] = by_type.get(ptype, 0) + 1

    added, moved, removed, kept = [], [], [], 0
    with tx() as conn:
        rows = [dict(r) for r in conn.execute(
            "SELECT * FROM month_entries WHERE month_id=? AND platform=? ORDER BY id",
            (mid, platform))]
        pool = {}
        for r in rows:
            pool.setdefault(str(r["code"]).upper(), []).append(r)

        used = set()
        for ptype, code in targets:
            cands = pool.get(code) or []
            pick = None
            for r in cands:            # 优先同类型那一条：单纯改名不算「改归类」
                if r["id"] not in used and r["ptype"] == ptype:
                    pick = r
                    break
            if pick is None:           # 退一步：同编号但类型变了 → 原地改 ptype
                for r in cands:
                    if r["id"] not in used:
                        pick = r
                        break
            if pick is None:           # 全新的编号
                conn.execute(
                    "INSERT INTO month_entries(month_id,platform,ptype,code,user_id,updated_at) "
                    "VALUES(?,?,?,?,?,?)",
                    (mid, platform, ptype, code, user_id, _now()))
                added.append(code)
            else:
                used.add(pick["id"])
                if pick["ptype"] != ptype:
                    conn.execute(
                        "UPDATE month_entries SET ptype=?, updated_at=? WHERE id=?",
                        (ptype, _now(), pick["id"]))
                    moved.append({"code": code, "from": pick["ptype"], "to": ptype})
                else:
                    kept += 1

        for r in rows:
            if r["id"] not in used:
                conn.execute("DELETE FROM month_entries WHERE id=?", (r["id"],))
                removed.append({"code": r["code"], "ptype": r["ptype"]})

    return {"added": len(added), "added_codes": added,
            "moved": len(moved), "moved_items": moved,
            "removed": len(removed), "removed_items": removed,
            "kept": kept, "total": len(targets), "by_type": by_type}


def delete_entry(eid: int) -> None:
    with tx() as conn:
        conn.execute("DELETE FROM month_entries WHERE id=?", (eid,))


def update_entry(eid: int, platform: str = "", ptype: str = "", code: str = "") -> dict:
    """改一条填报记录的**编号 / 类型 / 平台**（月末统计里拖动归类、弹窗再编辑都用它）。

    - 三个参数留空表示保持原值，所以「只换类型」「只换平台」「只改编号」都能用。
    - 与原记录完全一致时原样返回（unchanged）。
    - 目标位置**已存在**同编号记录时不覆盖、不重复插入，返回 conflict=True，
      由前端提示用户，绝不静默丢数据。
    """
    with tx() as conn:
        row = conn.execute("SELECT * FROM month_entries WHERE id=?", (eid,)).fetchone()
        if not row:
            raise ValueError("记录不存在")
        row = dict(row)
        newp = (platform or row["platform"] or "").strip()
        newt = (ptype or row["ptype"] or "").strip()
        # 编号统一大写（项目库编号均为大写，小写输入也能正确判重）
        newc = str(code or row["code"] or "").strip().upper()
        if not newc:
            raise ValueError("项目编号不能为空")
        if newp not in PLATFORM_KEYS:
            raise ValueError("平台不合法")
        if newt not in TYPE_NAME:
            raise ValueError("项目类型不合法")
        if (newp == row["platform"] and newt == row["ptype"]
                and newc == str(row["code"]).upper()):
            return {"moved": False, "unchanged": True, "entry": row}
        dup = conn.execute(
            "SELECT id FROM month_entries WHERE month_id=? AND platform=? AND ptype=? "
            "AND UPPER(code)=? AND id<>?",
            (row["month_id"], newp, newt, newc, eid)).fetchone()
        if dup:
            return {"moved": False, "conflict": True, "conflict_id": dup["id"],
                    "entry": row, "target": {"platform": newp, "ptype": newt, "code": newc}}
        conn.execute(
            "UPDATE month_entries SET platform=?, ptype=?, code=?, updated_at=? WHERE id=?",
            (newp, newt, newc, _now(), eid))
        new_row = dict(conn.execute(
            "SELECT * FROM month_entries WHERE id=?", (eid,)).fetchone())
        return {
            "moved": True, "entry": new_row,
            "from": {"platform": row["platform"], "ptype": row["ptype"], "code": row["code"]},
        }


def clear_entries(mid: int, platform: str = "", ptype: str = "") -> int:
    where, args = ["month_id=?"], [mid]
    if platform:
        where.append("platform=?")
        args.append(platform)
    if ptype:
        where.append("ptype=?")
        args.append(ptype)
    with tx() as conn:
        rows = conn.execute(
            f"SELECT id FROM month_entries WHERE {' AND '.join(where)}", args).fetchall()
        conn.execute(f"DELETE FROM month_entries WHERE {' AND '.join(where)}", args)
    return len(rows)


def month_detail(mid: int) -> dict:
    """某月份按平台分组 + 关联项目库信息。"""
    month = get_month(mid)
    if not month:
        return {}
    entries = list_entries(mid)
    # 项目库索引：(ptype, 大写编号) -> 记录（同编号多条取第一条）
    all_rows = all_projects()
    index = {}
    for r in all_rows:
        index.setdefault((r["ptype"], str(r["code"]).upper()), r)
    platforms = []
    total = 0
    for pkey, plabel in PLATFORMS:
        sub = [e for e in entries if e["platform"] == pkey]
        items = []
        for e in sub:
            proj = index.get((e["ptype"], str(e["code"]).upper()))
            items.append({
                "id": e["id"],
                "ptype": e["ptype"],
                "type_label": TYPE_NAME.get(e["ptype"], e["ptype"]),
                "code": e["code"],
                "name": (proj or {}).get("name") or "",
                "price": (proj or {}).get("price") or 0,
                "matched": bool(proj),
                "updated_at": e.get("updated_at") or "",
            })
        total += len(items)
        platforms.append({
            "key": pkey, "label": plabel, "count": len(items), "items": items,
        })
    return {"month": month, "platforms": platforms, "total": total}


def save_export_record(mid: int, user_id: int, filename: str, path: str) -> None:
    with tx() as conn:
        conn.execute(
            "INSERT INTO exports(month_id,user_id,filename,path,created_at) "
            "VALUES(?,?,?,?,?)", (mid, user_id, filename, path, _now()))


def list_exports(mid: int = 0) -> list:
    with tx() as conn:
        if mid:
            rows = conn.execute(
                "SELECT * FROM exports WHERE month_id=? ORDER BY id DESC", (mid,)).fetchall()
        else:
            rows = conn.execute("SELECT * FROM exports ORDER BY id DESC LIMIT 100").fetchall()
    return [dict(r) for r in rows]



# ================================================================== 工作日志
# 个人私有：所有读 / 改 / 删都强制带 user_id 过滤，调用方（server）必须传自己的 id。
def _log_public(row: dict) -> dict:
    return {
        "id": row["id"],
        "date": row.get("log_date") or "",
        "title": row.get("title") or "",
        "content": row.get("content") or "",
        "created_at": row.get("created_at") or "",
        "updated_at": row.get("updated_at") or "",
    }


def add_worklog(user_id: int, log_date: str, title: str, content: str) -> int:
    """新增一条日志，返回 id。log_date 为空时回落当天。"""
    ts = _now()
    d = (log_date or "").strip() or datetime.now().strftime("%Y-%m-%d")
    with tx() as conn:
        cur = conn.execute(
            "INSERT INTO worklogs(user_id,log_date,title,content,created_at,updated_at) "
            "VALUES(?,?,?,?,?,?)",
            (user_id, d, (title or "").strip(), (content or "").strip(), ts, ts))
        return cur.lastrowid


def get_worklog(lid: int, user_id: int):
    """取自己的某条日志（对外字段已归一化）。带 user_id → 取不到别人的。"""
    with tx() as conn:
        row = conn.execute(
            "SELECT * FROM worklogs WHERE id=? AND user_id=?", (lid, user_id)).fetchone()
    return _log_public(dict(row)) if row else None


def list_worklogs(user_id: int, month: str = "", keyword: str = "") -> list:
    """某用户的日志列表。month = 'YYYY-MM' 时按月筛选。**永远限定 user_id**。"""
    where, args = ["user_id=?"], [user_id]
    m = (month or "").strip()
    if m:
        where.append("substr(log_date,1,7)=?")
        args.append(m)
    kw = (keyword or "").strip()
    if kw:
        where.append("(title LIKE ? OR content LIKE ?)")
        args.extend([f"%{kw}%", f"%{kw}%"])
    sql = ("SELECT * FROM worklogs WHERE " + " AND ".join(where) +
           " ORDER BY log_date DESC, id DESC")
    with tx() as conn:
        rows = conn.execute(sql, args).fetchall()
    return [_log_public(dict(r)) for r in rows]


def update_worklog(lid: int, user_id: int, payload: dict) -> bool:
    """更新自己的日志。带 user_id 过滤 → 改不到别人的。"""
    sets, args = [], []
    if "date" in payload:
        v = (payload.get("date") or "").strip()
        if v:
            sets.append("log_date=?")
            args.append(v)
    if "title" in payload:
        sets.append("title=?")
        args.append((payload.get("title") or "").strip())
    if "content" in payload:
        sets.append("content=?")
        args.append((payload.get("content") or "").strip())
    if not sets:
        return False
    sets.append("updated_at=?")
    args.append(_now())
    args.extend([lid, user_id])
    with tx() as conn:
        cur = conn.execute(
            f"UPDATE worklogs SET {', '.join(sets)} WHERE id=? AND user_id=?", args)
        return cur.rowcount > 0


def delete_worklog(lid: int, user_id: int) -> bool:
    with tx() as conn:
        cur = conn.execute("DELETE FROM worklogs WHERE id=? AND user_id=?", (lid, user_id))
        return cur.rowcount > 0


def worklog_summary(user_id: int, year: int, month: int) -> dict:
    """统计某用户某月的日志：总条数 + 按日分布 + 有日志的天数。"""
    prefix = f"{int(year):04d}-{int(month):02d}"
    with tx() as conn:
        rows = conn.execute(
            "SELECT log_date AS d, COUNT(*) AS n FROM worklogs "
            "WHERE user_id=? AND substr(log_date,1,7)=? "
            "GROUP BY log_date ORDER BY log_date",
            (user_id, prefix)).fetchall()
    days = [{"date": r["d"], "count": r["n"]} for r in rows]
    return {
        "year": int(year), "month": int(month),
        "label": f"{int(year)}年{int(month)}月",
        "total": sum(d["count"] for d in days),
        "active_days": len(days),
        "days": days,
    }


def worklog_months(user_id: int) -> list:
    """该用户有日志的月份列表（倒序），供前端下拉筛选。"""
    with tx() as conn:
        rows = conn.execute(
            "SELECT substr(log_date,1,7) AS m, COUNT(*) AS n FROM worklogs "
            "WHERE user_id=? GROUP BY m ORDER BY m DESC", (user_id,)).fetchall()
    return [{"month": r["m"], "count": r["n"]} for r in rows]


# ================================================================== 消息中心 / 站内通知
# 规则（2026-10-14 与用户确认，2026-11-06 / 2026-12-03 调整）：
#   · 管理员新增「真实 / 加急 / 返修 / C端」项目（页面新增 / Excel 导入 / 插件同步
#     三条入口同口径）→ 通知普通账户，登录时弹流光横幅；
#     「库存」项目只进消息中心（未读），不弹横幅。
#     ★ 2026-12-03：C端项目（consumer）与加急同口径 —— 新增后同样弹横幅提醒各平台。
#     ★ 2026-12-03：**平台状态为 "/"（未设计）的不通知该平台** ——
#       target_platform 只写「状态不是 "/"」的平台，那些平台的人既收不到这条消息、
#       也不会被弹横幅；四个平台全是 "/" 时不弹横幅，只在消息中心留一条未读。
#   · 单个平台勾成 ✅ → **不发通知**（2026-11-02 调整：避免逐平台刷屏）。
#   · 所有被设计平台都完成（= 结项）→ **也不发通知**（2026-11-06 调整）：
#     最后一个打勾的人会看到「项目已完成，是否提交审核通知」的弹窗，
#     只有他点了确定（把审核单从 draft 提交成 pending）才发通知：
#       project_done 项目已提交审核 → 只发管理员，纯告知、不弹横幅（他的待办只有「复审」）；
#       audit_request 审核通知       → 只发审核员，弹横幅、未审核完成前一直算未读；
#       audit_done 复审通知          → 只发管理员，审核员点「审核完成」时发出。
# 已读状态按用户存（notification_reads），所以「谁看过」互不影响。
NOTIF_PROJECT_IN = "project_in"        # 项目入库
NOTIF_PLATFORM_DONE = "platform_done"  # 平台完成（历史分类：已不再产生，仅保留旧数据展示）
NOTIF_PROJECT_DONE = "project_done"    # 项目结项（管理员 + 审核员，纯告知）
NOTIF_AUDIT_REQUEST = "audit_request"  # 结项待审核（只发有审核权限的普通账户）
NOTIF_AUDIT_DONE = "audit_done"        # 审核完成 → 请复审（只发管理员）
NOTIF_BROADCAST = "broadcast"          # 全服通告（管理员手动发布，可按平台定向）
NOTIF_CATEGORY_NAME = {
    NOTIF_PROJECT_IN: "项目入库",
    NOTIF_PLATFORM_DONE: "平台完成",
    NOTIF_PROJECT_DONE: "项目结项",
    NOTIF_AUDIT_REQUEST: "待审核",
    NOTIF_AUDIT_DONE: "审核完成",
    NOTIF_BROADCAST: "全服通告",
}
ROLE_ADMIN = "admin"
ROLE_USER = "user"
ROLE_AUDITOR = "auditor"   # 不是真实角色，只是「审核员」这一受众标签

# 平台多选上限：四条实验线 + 运营 / 设计（全服通告可选「全体成员」= 传空列表）
BROADCAST_PLATFORM_KEYS = list(PLATFORM_KEYS) + ["ops", "design"]


def norm_target_platform(platforms) -> str:
    """把前端传来的平台列表归一成逗号分隔串（去重、按 SIGNUP_OPTIONS 顺序、非法值丢弃）。

    [] / None / 含未知键 → 返回 ""（= 不限平台，对全体普通账户可见）。
    """
    if not platforms:
        return ""
    if isinstance(platforms, str):
        platforms = [p for p in platforms.replace("，", ",").split(",")]
    picked = {str(p or "").strip().lower() for p in platforms}
    out = [k for k in BROADCAST_PLATFORM_KEYS if k in picked]
    if not out or len(out) == len(BROADCAST_PLATFORM_KEYS):
        return ""                      # 全选 = 不限平台（等价于「全体成员」）
    return ",".join(out)


def target_platform_label(target_platform) -> str:
    """逗号串 → 「细胞、分子」；空串 → 全体成员。"""
    keys = [k for k in str(target_platform or "").split(",") if k]
    if not keys:
        return "全体成员"
    return "、".join(SIGNUP_LABEL.get(k, k) for k in keys)


def _plat_list(platform) -> list:
    """'cell,mol' / ['cell','mol'] / '' → 去重后的平台键列表。"""
    if isinstance(platform, (list, tuple, set)):
        raw = list(platform)
    else:
        raw = str(platform or "").replace("；", ",").replace(";", ",").split(",")
    out = []
    for p in raw:
        p = str(p or "").strip()
        if p and p not in out:
            out.append(p)
    return out


def _plat_where(alias: str, platform) -> tuple[str, list]:
    """受众平台过滤 SQL 片段 + 绑定参数（作用在 notifications.target_platform 上）。

    2026-12-10：一个账号可以有多个平台（'cell,mol'），**命中任意一个**就该收到。
    platform 为空 → 只能看「不限平台」的通告（保持原口径，管理员就是这么走的）。
    ⚠️ 返回的是 (sql, args) 二元组 —— 调用处要把 args 拼进 execute 的参数列表，
      顺序必须和 SQL 里占位符出现的顺序一致。
    """
    plats = _plat_list(platform)
    parts = [f"COALESCE({alias}.target_platform,'')=''"]
    args = []
    for p in plats:
        parts.append(f"INSTR(','||{alias}.target_platform||',', ?)>0")
        args.append(f",{p},")
    return "(" + " OR ".join(parts) + ")", args


def _notif_public(row: dict, read: bool = False) -> dict:
    return {
        "id": row["id"],
        "category": row.get("category") or "",
        "category_name": NOTIF_CATEGORY_NAME.get(row.get("category"), row.get("category") or ""),
        "title": row.get("title") or "",
        "body": row.get("body") or "",
        "ptype": row.get("ptype") or "",
        "type_label": TYPE_NAME.get(row.get("ptype"), row.get("ptype") or ""),
        "code": row.get("code") or "",
        "platform": row.get("platform") or "",
        "platform_label": PLATFORM_LABEL.get(row.get("platform"), row.get("platform") or ""),
        "target_platform": row.get("target_platform") or "",
        "target_platform_label": target_platform_label(row.get("target_platform")),
        "project_id": int(row.get("project_id") or 0),
        "popup": bool(row.get("popup")),
        "created_at": row.get("created_at") or "",
        "read": bool(read),
        # 仅审核类消息（audit_request / audit_done）会填：对应 project_audits 的 id 与当前状态
        "audit_id": 0,
        "audit_status": "",
        "audit_pending": False,       # 还在等审核员复核
        "audit_open": False,          # 流程没走完（待审核 或 待复审）
        "audit_need_confirm": False,  # 已复核，等管理员点「复审通过」
        # sticky = 「粘住不放」：项目还没审核完成时，这条提醒永远按未读渲染、角标也照常计数
        "sticky": False,
        # superseded = 同一项目更新的那轮提醒已经来了，这条是上一轮的历史记录
        "superseded": False,
    }


def _annotate_audits(items: list) -> list:
    """给两类审核消息补上当前审核单的状态。

    覆盖 category：
      · audit_request（发给审核员「请审核」）→ 挂 audit_id / audit_pending / sticky
      · audit_done（发给管理员「请复审」）  → 挂 audit_id / audit_status / audit_open，
        前端据此决定要不要显示「复审通过」按钮。复审这件事以前没有状态，
        消息只是一句空话；现在它挂在审核单的 audited 状态上。

    ★ sticky（只有「请审核」）：点过、点过全部已读、清空过都不算数，
    前端仍按未读渲染，角标也继续计数 —— 只有审核员点「审核完成」才取消。
    目的：消息多的时候不遗漏待审核项目。
    ★ 同一项目可能有多轮提醒（审核完成后又被修改、重新结项 → 又发一条）。
      只让**最新那条**挂当前审核单与 sticky，旧的那条标 superseded ——
      否则旧消息会被新一轮的 pending 单重新点亮，看起来像「重复待办」。
      两类消息**各自**判最新：管理员那条「请复审」不该被审核员那条挤掉。
    """
    cats = (NOTIF_AUDIT_REQUEST, NOTIF_AUDIT_DONE)
    latest = {}
    for x in items:
        if x.get("category") not in cats:
            continue
        k = (x["category"], x["ptype"], str(x["code"] or "").upper())
        if k not in latest or x["id"] > latest[k]:
            latest[k] = x["id"]
    if not latest:
        return items
    amap = audit_map()
    for x in items:
        if x.get("category") not in cats:
            continue
        k = (x["category"], x["ptype"], str(x["code"] or "").upper())
        if x["id"] != latest.get(k):
            # 上一轮的提醒：那一轮已经处理过了，别再拿新单点亮它
            x["superseded"] = True
            continue
        a = amap.get((x["ptype"], str(x["code"] or "").upper()))
        if not a:
            continue
        st = a["status"]
        x["audit_id"] = a["id"]
        x["audit_status"] = st
        x["audit_pending"] = st == AUDIT_PENDING
        x["audit_open"] = st in AUDIT_OPEN
        x["audit_need_confirm"] = st == AUDIT_AUDITED
        if x["category"] == NOTIF_AUDIT_REQUEST:
            x["sticky"] = bool(x["audit_pending"])
        if a.get("auditor_name"):
            x["audit_auditor"] = a["auditor_name"]
        if a.get("confirmer_name"):
            x["audit_confirmer"] = a["confirmer_name"]
    return items


def add_notification(category: str, target_role: str, title: str, body: str = "",
                     ptype: str = "", code: str = "", platform: str = "",
                     project_id: int = 0, popup: bool = False,
                     created_by: int = 0, target_platform: str = "") -> int:
    """写一条通知，返回 id。target_role = 'user'（全员普通账户）/ 'admin'（全员管理员）。

    target_platform 非空时再按平台收窄受众（逗号分隔，见 SCHEMA 里的说明）。
    """
    with tx() as conn:
        cur = conn.execute(
            "INSERT INTO notifications(category,target_role,target_platform,title,body,"
            "ptype,code,platform,project_id,popup,created_by,created_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (category, target_role, str(target_platform or ""), (title or "").strip(),
             (body or "").strip(),
             ptype or "", str(code or ""), platform or "", int(project_id or 0),
             1 if popup else 0, int(created_by or 0), _now()))
        return cur.lastrowid


def add_notifications_bulk(rows: list) -> int:
    """批量写通知（同一事务）。rows = [{category,target_role,title,body,...}, ...]"""
    rows = [r for r in (rows or []) if r and r.get("title")]
    if not rows:
        return 0
    now = _now()
    with tx() as conn:
        for r in rows:
            conn.execute(
                "INSERT INTO notifications(category,target_role,target_platform,title,body,"
                "ptype,code,platform,project_id,popup,created_by,created_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (r.get("category") or "", r.get("target_role") or ROLE_USER,
                 str(r.get("target_platform") or ""),
                 str(r.get("title") or "").strip(), str(r.get("body") or "").strip(),
                 r.get("ptype") or "", str(r.get("code") or ""), r.get("platform") or "",
                 int(r.get("project_id") or 0), 1 if r.get("popup") else 0,
                 int(r.get("created_by") or 0), now))
    return len(rows)


def _role_of(user) -> str:
    return ROLE_ADMIN if (user or {}).get("role") == ROLE_ADMIN else ROLE_USER


def person_label(user) -> str:
    """通知 / 审核记录里显示「这个人是谁」。

    优先账号的**姓名**（display_name）；如果这个账号压根没单独填姓名
    （注册 / 建号时留空，存储层会把姓名兜底成登录名），就明写成「账号 xxx」，
    不把登录名当成人名显示 —— 用户看到的应该是一个人的姓名，而不是登录账号。
    """
    user = user or {}
    name = str(user.get("display_name") or "").strip()
    uname = str(user.get("username") or "").strip()
    if name and name != uname:
        return name
    return f"账号 {uname}" if uname else "审核员"


def roles_for(user) -> list:
    """这个用户能看到哪些受众标签的通知。

    管理员 → ['admin']；普通账户 → ['user']；**有审核权限的普通账户**再多一个 'auditor'，
    这样他既收得到「项目已入库」，也收得到「结项待审核」。
    """
    if (user or {}).get("role") == ROLE_ADMIN:
        return [ROLE_ADMIN]
    roles = [ROLE_USER]
    if (user or {}).get("can_audit"):
        roles.append(ROLE_AUDITOR)
    return roles


def list_notifications(user_id: int, roles, limit: int = 200,
                       unread_only: bool = False, popup_only: bool = False,
                       platform: str = "") -> list:
    """当前用户可见的通知（按受众标签 + 平台 + 自己的已读状态）。倒序。

    roles 可以是单个字符串（兼容旧调用）或列表。
    platform = 当前用户的岗位；只有「不限平台」或**明确包含该平台**的通告才可见。
    """
    if isinstance(roles, str):
        roles = [roles]
    roles = [r for r in (roles or []) if r] or [ROLE_USER]
    plat_sql, plat_args = _plat_where("n", platform)
    where = [f"n.target_role IN ({','.join('?' * len(roles))})", plat_sql]
    args = list(roles) + plat_args
    if unread_only:
        where.append("r.notification_id IS NULL")
    if popup_only:
        where.append("n.popup=1")
    # 「清空消息中心」= 给自己写一条 hidden=1 的记录，只对自己隐藏
    where.append("COALESCE(r.hidden,0)=0")
    sql = (f"SELECT n.*, r.read_at FROM notifications n "
           f"LEFT JOIN notification_reads r "
           f"  ON r.notification_id=n.id AND r.user_id=? "
           f"WHERE {' AND '.join(where)} ORDER BY n.id DESC LIMIT ?")
    with tx() as conn:
        rows = conn.execute(sql, [user_id] + args + [int(limit or 200)]).fetchall()
    return _annotate_audits(
        [_notif_public(dict(r), read=r["read_at"] is not None) for r in rows])


def _sticky_audit_cond(alias: str) -> str:
    """「待审核提醒恒算未读」的 SQL 条件（alias = notifications 表别名）。

    条件成立 ⇔ 这条是 audit_request、它对应的 project_audits 还是 pending，
    并且它**是该最新一轮**的提醒 —— 同一项目重新结项/复核后会有新的提醒，
    旧的那条不能再跟着新单一起变红（否则红点虚高、像重复待办）。
    用在未读计数与「清空消息中心」里，让红点一直亮到「审核完成」为止。
    """
    return (f"({alias}.category=? AND EXISTS(SELECT 1 FROM project_audits a "
            f"WHERE a.status='pending' AND a.ptype={alias}.ptype "
            f"AND UPPER(a.code)=UPPER({alias}.code)) "
            f"AND {alias}.id=(SELECT MAX(n2.id) FROM notifications n2 "
            f"  WHERE n2.category={alias}.category AND n2.ptype={alias}.ptype "
            f"  AND UPPER(n2.code)=UPPER({alias}.code)))")


def notif_unread_count(user_id: int, roles, platform: str = "",
                       can_audit: bool = False) -> int:
    """角标红点数量。

    ★ 审核员的「请审核」提醒**恒算未读**：只要项目还是 pending，这条消息无论
    点过、点过「全部已读」、还是清空过消息中心（见 hide_notifications），角标都不消，
    只有审核员点「审核完成」把 project_audits 置成 audited 才归零。消息多时不遗漏待审核项目。
    ★ can_audit / 管理员的「兜底补漏」：
      · 审核员 → 补上「压根没有提醒消息」的 pending 项目（例如结项那会儿还没有
        审核员，后来才被授予审核权限），否则红点不会亮；
      · 管理员 → 补上还没人复审的 audited 项目（旧库迁移过来的那批「已审核完成，
        请复审」也在此列），否则复审这件事同样会从红点里溜走。
    """
    if isinstance(roles, str):
        roles = [roles]
    roles = [r for r in (roles or []) if r] or [ROLE_USER]
    is_admin = ROLE_ADMIN in roles
    ph = ",".join("?" * len(roles))
    plat_sql, plat_args = _plat_where("n", platform)
    with tx() as conn:
        n = conn.execute(
            f"SELECT COUNT(*) n FROM notifications n "
            f"LEFT JOIN notification_reads r "
            f"  ON r.notification_id=n.id AND r.user_id=? "
            f"WHERE n.target_role IN ({ph}) "
            f"  AND {plat_sql} "
            f"  AND (r.notification_id IS NULL OR {_sticky_audit_cond('n')})",
            [user_id] + roles + plat_args + [NOTIF_AUDIT_REQUEST]).fetchone()["n"]
        if not (is_admin or can_audit):
            return n
        # 管理员数「待复审」，审核员数「待审核」
        want_status = AUDIT_AUDITED if is_admin else AUDIT_PENDING
        want_cat = NOTIF_AUDIT_DONE if is_admin else NOTIF_AUDIT_REQUEST
        miss = conn.execute(
            f"SELECT COUNT(*) n FROM project_audits a WHERE a.status=? "
            f"AND NOT EXISTS (SELECT 1 FROM notifications n "
            f"  WHERE n.category=? AND n.ptype=a.ptype AND UPPER(n.code)=UPPER(a.code) "
            f"  AND n.target_role IN ({ph}) AND {plat_sql})",
            [want_status, want_cat] + roles + plat_args).fetchone()["n"]
    return int(n) + int(miss)

def notif_pending_popups(user_id: int, roles, limit: int = 20,
                        platform: str = "") -> list:
    """需要弹横幅的未读通知（popup=1）。用户标记已读后就不再返回。

    ⚠️「已复核完成」的待审核提醒不再弹：那条 audit_request 只是历史记录，
    再打断审核员毫无意义（列表里仍能看到，状态是 ✅ 已审核）。
    """
    rows = list_notifications(user_id, roles, limit=limit,
                              unread_only=True, popup_only=True, platform=platform)
    return [x for x in rows
            if not x.get("superseded")
            and not (x.get("category") == NOTIF_AUDIT_REQUEST and x.get("audit_id")
                     and not x.get("audit_pending"))]


def mark_notif_read_for_project(user_id: int, category: str, ptype: str,
                                code: str) -> int:
    """把「我」的某项目某类通知标记为已读。

    用于审核完成后自动收掉审核员那条「xx项目已结项，请审核」——
    事情已经办完了，不该继续挂在未读里。
    """
    with tx() as conn:
        rows = conn.execute(
            "SELECT id FROM notifications WHERE category=? AND ptype=? "
            "AND UPPER(code)=UPPER(?)", (category, ptype, str(code or ""))).fetchall()
        now = _now()
        for r in rows:
            conn.execute(
                "INSERT INTO notification_reads(notification_id,user_id,read_at) "
                "VALUES(?,?,?) ON CONFLICT(notification_id,user_id) "
                "DO UPDATE SET read_at=excluded.read_at",
                (r["id"], user_id, now))
    return len(rows)


def mark_notifications_read(user_id: int, ids=None, roles=None,
                            platform: str = "") -> int:
    """标记已读。ids=None 表示「全部已读」，否则只标记给定 id（且必须是自己角色可见的）。

    ⚠️ 全部已读必须按 roles 过滤：审核员还有 target_role='auditor' 的「待审核」消息，
    早期写死 IN ('user','admin') 会让审核员点「全部已读」后那批仍是未读。
    ⚠️ 同时按 platform 过滤，免得把「发给自己平台以外」的通告也写了已读记录
    （万一以后换岗位，那些通告会诡异地显示成已读）。
    """
    ids = [int(i) for i in (ids or [])] if ids is not None else None
    if isinstance(roles, str):
        roles = [roles]
    roles = [r for r in (roles or []) if r] or [ROLE_USER]
    now = _now()
    plat_sql, plat_args = _plat_where("notifications", platform)
    with tx() as conn:
        if ids is None:
            rows = conn.execute(
                f"SELECT id FROM notifications WHERE target_role IN "
                f"({','.join('?' * len(roles))}) AND {plat_sql}",
                roles + plat_args).fetchall()
        else:
            if not ids:
                return 0
            marks = ",".join("?" * len(ids))
            rows = conn.execute(
                f"SELECT id FROM notifications WHERE id IN ({marks})", ids).fetchall()
        n = 0
        for r in rows:
            conn.execute(
                "INSERT INTO notification_reads(notification_id,user_id,read_at) "
                "VALUES(?,?,?) ON CONFLICT(notification_id,user_id) "
                "DO UPDATE SET read_at=excluded.read_at",
                (r["id"], user_id, now))
            n += 1
    return n


def hide_notifications(user_id: int, roles, platform: str = "") -> int:
    """清空「我」的消息中心：把当前用户可见的通知全部标记为已读 + 隐藏。

    通知是按受众标签广播的（没有 per-user 行），所以「清空」只能按人隐藏：
    给当前用户写一条 hidden=1 的已读记录。别人的消息中心完全不受影响，
    「待我审核」这类独立工作台也不受影响。
    ★ 例外：**待审核项目的「请审核」提醒清不掉** —— 项目还没审核完成，
    红点与那条消息都必须留着，否则「清空一下」就把待办藏起来了。
    """
    if isinstance(roles, str):
        roles = [roles]
    roles = [r for r in (roles or []) if r] or [ROLE_USER]
    now = _now()
    plat_sql, plat_args = _plat_where("notifications", platform)
    with tx() as conn:
        rows = conn.execute(
            f"SELECT id FROM notifications WHERE target_role IN "
            f"({','.join('?' * len(roles))}) AND {plat_sql} "
            f"AND NOT {_sticky_audit_cond('notifications')}",
            roles + plat_args + [NOTIF_AUDIT_REQUEST]).fetchall()
        for r in rows:
            conn.execute(
                "INSERT INTO notification_reads(notification_id,user_id,read_at,hidden) "
                "VALUES(?,?,?,1) ON CONFLICT(notification_id,user_id) "
                "DO UPDATE SET read_at=excluded.read_at, hidden=1",
                (r["id"], user_id, now))
    return len(rows)


def clear_notifications() -> int:
    """清空全部通知与已读记录（数据维护用）。"""
    with tx() as conn:
        n = conn.execute("SELECT COUNT(*) n FROM notifications").fetchone()["n"]
        conn.execute("DELETE FROM notifications")
        conn.execute("DELETE FROM notification_reads")
    return n


# ================================================================== 全服通告
# 管理员手动发布的公告（如「月末了，请及时填写月末统计」），可选定接收平台；
# 命中平台的普通账户会在消息中心收到，并按 popup 决定要不要弹横幅。
def platform_member_counts() -> dict:
    """各岗位在用的普通账户数（{'cell':3,..., '__total__':9}）。"""
    with tx() as conn:
        rows = conn.execute(
            "SELECT platform, COUNT(*) n FROM users WHERE role=? AND active=1 "
            "GROUP BY platform", (ROLE_USER,)).fetchall()
    out = {k: 0 for k in BROADCAST_PLATFORM_KEYS}
    out["__total__"] = 0
    for r in rows:
        n = int(r["n"] or 0)
        out["__total__"] += n
        out[str(r["platform"] or "")] = n
    return out


def broadcast_audience(target_platform, counts: dict = None) -> int:
    """某条通告的受众规模（人）。target_platform 为空 = 全体普通账户。"""
    counts = counts if counts is not None else platform_member_counts()
    keys = [k for k in str(target_platform or "").split(",") if k]
    if not keys:
        return int(counts.get("__total__") or 0)
    return sum(int(counts.get(k) or 0) for k in keys)


def get_notification(nid: int):
    with tx() as conn:
        row = conn.execute("SELECT * FROM notifications WHERE id=?",
                           (int(nid or 0),)).fetchone()
    return _notif_public(dict(row)) if row else None


def add_broadcast(title: str, body: str, platforms, popup: bool = True,
                  created_by: int = 0) -> dict:
    """发布一条全服通告，返回该记录（含受众标签）。

    platforms = 平台键列表；空 / 全选 → 不限平台（全体普通账户可见）。
    """
    title = (title or "").strip()
    if not title:
        raise ValueError("通告标题不能为空")
    tp = norm_target_platform(platforms)
    nid = add_notification(NOTIF_BROADCAST, ROLE_USER, title, body,
                           popup=bool(popup), created_by=int(created_by or 0),
                           target_platform=tp)
    item = get_notification(nid) or {}
    item["audience"] = broadcast_audience(tp)
    item["read_count"] = 0
    return item


def list_broadcasts(limit: int = 100) -> list:
    """已发布通告列表（倒序），带「受众人数 / 已读人数」统计。"""
    counts = platform_member_counts()
    with tx() as conn:
        rows = conn.execute(
            "SELECT * FROM notifications WHERE category=? ORDER BY id DESC LIMIT ?",
            (NOTIF_BROADCAST, int(limit or 100))).fetchall()
        out = []
        for r in rows:
            d = _notif_public(dict(r))
            keys = [k for k in str(d["target_platform"]).split(",") if k]
            sql = ("SELECT COUNT(*) n FROM notification_reads rd "
                   "JOIN users u ON u.id=rd.user_id "
                   "WHERE rd.notification_id=? AND rd.read_at IS NOT NULL "
                   "  AND u.role=? AND u.active=1")
            args = [d["id"], ROLE_USER]
            if keys:
                sql += f" AND u.platform IN ({','.join('?' * len(keys))})"
                args += keys
            d["read_count"] = int(conn.execute(sql, args).fetchone()["n"] or 0)
            d["audience"] = broadcast_audience(d["target_platform"], counts)
            out.append(d)
    return out


def broadcast_receipts(bid: int):
    """某条全服通告的送达明细：谁看过（含时间）、谁还没看。

    受众口径与 broadcast_audience() 完全一致 —— **启用中的普通账户**（role='user'），
    岗位命中 target_platform（空 = 全体成员）。管理员不算受众（通告是发给成员干活的）。

    已读判定 = notification_reads.read_at 非空，与 list_broadcasts 的计数口径一致。
    ⚠️ hidden=1 的记录是「清空消息中心」时被顺带标成已读的（见 hide_notifications），
    并不代表他点开看过 —— 单独标成 cleared 让管理员自己判断，不改变已读/未读的划分。
    """
    bid = int(bid or 0)
    with tx() as conn:
        row = conn.execute("SELECT * FROM notifications WHERE id=?", (bid,)).fetchone()
        if not row or (row["category"] or "") != NOTIF_BROADCAST:
            return None
        item = _notif_public(dict(row))
        keys = [k for k in str(item["target_platform"]).split(",") if k]
        sql = ("SELECT u.id, u.username, u.display_name, u.platform, "
               "       rd.read_at, COALESCE(rd.hidden,0) AS hidden "
               "FROM users u "
               "LEFT JOIN notification_reads rd "
               "       ON rd.notification_id=? AND rd.user_id=u.id "
               "WHERE u.role=? AND u.active=1")
        args = [bid, ROLE_USER]
        if keys:
            sql += f" AND u.platform IN ({','.join('?' * len(keys))})"
            args += keys
        rows = conn.execute(sql, args).fetchall()

    order = {k: i for i, k in enumerate(BROADCAST_PLATFORM_KEYS)}
    people = []
    for r in rows:
        d = dict(r)
        read_at = d.get("read_at") or ""
        plat = d.get("platform") or ""
        people.append({
            "id": int(d["id"]),
            "username": d["username"],
            "display_name": d.get("display_name") or d["username"],
            "platform": plat,
            "platform_label": SIGNUP_LABEL.get(plat, "全部平台"),
            "read": bool(read_at),
            "read_at": read_at,
            "cleared": bool(read_at) and bool(d.get("hidden")),
        })
    # 未读在前（管理员最关心「还差谁」），同组内按岗位顺序、再按账号 id
    people.sort(key=lambda p: (0 if not p["read"] else 1,
                               order.get(p["platform"], 99), p["id"]))
    read_n = sum(1 for p in people if p["read"])
    item["users"] = people
    item["audience"] = len(people)
    item["read_count"] = read_n
    item["unread_count"] = len(people) - read_n
    item["cleared_count"] = sum(1 for p in people if p["cleared"])
    return item


def delete_broadcast(bid: int) -> bool:
    """撤回通告：连同已读记录一起删掉（广播类没有 per-user 行，直接删干净）。"""
    bid = int(bid or 0)
    with tx() as conn:
        row = conn.execute("SELECT category FROM notifications WHERE id=?", (bid,)).fetchone()
        if not row or (row["category"] or "") != NOTIF_BROADCAST:
            return False
        conn.execute("DELETE FROM notification_reads WHERE notification_id=?", (bid,))
        conn.execute("DELETE FROM notifications WHERE id=?", (bid,))
    return True


# ================================================================== 结项审核
# 状态机（三段式，2026-11-06 起）：
#   draft --打勾人点「提交审核通知」--> pending
#   draft --打勾人点「不提交」--> skipped（终态：不通知任何人，记录留档）
#   pending --审核员「审核完成」--> audited --管理员「复审通过」--> done
#   draft / pending / audited --项目退出已完成 / 退回返工--> void
#   内容变更（平台完成情况变过）→ 重置回 draft，由打勾人重新确认提交。
AUDIT_DRAFT = "draft"
AUDIT_PENDING = "pending"
AUDIT_AUDITED = "audited"
AUDIT_DONE = "done"
AUDIT_SKIPPED = "skipped"
AUDIT_VOID = "void"
AUDIT_STATUS_NAME = {
    AUDIT_DRAFT: "待提交审核",
    AUDIT_PENDING: "待审核",
    AUDIT_AUDITED: "已复核待复审",
    AUDIT_DONE: "已复审通过",
    AUDIT_SKIPPED: "未提交审核",
    AUDIT_VOID: "已撤回（项目退回未完成）",
}
# 「还没处理完」的状态：审核员看待办只认 pending，管理员再加上待复审。
# draft 不算「待审核」—— 还没提交，谁都不该在待办里看到它。
AUDIT_OPEN = (AUDIT_PENDING, AUDIT_AUDITED)


def _audit_public(row: dict) -> dict:
    st = row.get("status") or AUDIT_PENDING
    return {
        "id": row["id"],
        "ptype": row.get("ptype") or "",
        "type_label": TYPE_NAME.get(row.get("ptype"), row.get("ptype") or ""),
        "code": row.get("code") or "",
        "name": row.get("name") or "",
        "project_id": int(row.get("project_id") or 0),
        "status": st,
        "status_name": AUDIT_STATUS_NAME.get(st, AUDIT_STATUS_NAME[AUDIT_PENDING]),
        # 还在流程里（待审核 或 待复审）→ 前端要给出对应的按钮
        "open": st in AUDIT_OPEN,
        "need_confirm": st == AUDIT_AUDITED,
        # 项目已完成、但打勾人还没确认「提交审核通知」
        "need_submit": st == AUDIT_DRAFT,
        "auditor_id": int(row.get("auditor_id") or 0),
        "auditor_name": row.get("auditor_name") or "",
        "confirmer_id": int(row.get("confirmer_id") or 0),
        "confirmer_name": row.get("confirmer_name") or "",
        "created_at": row.get("created_at") or "",
        "submitted_at": row.get("submitted_at") or "",
        "reviewed_at": row.get("reviewed_at") or "",
        "confirmed_at": row.get("confirmed_at") or "",
    }


def upsert_audit(ptype: str, code: str, project_id: int = 0, name: str = "",
                 status: str = AUDIT_DRAFT) -> dict:
    """项目结项 → 生成/重置一条审核单（同一项目只保留一条）。

    2026-11-06 起默认落 **draft（待提交审核）**：项目刚完成时不通知任何人，
    由最后打勾的人在弹窗里点「提交审核通知」才转成 pending（见 submit_audit）。
    先取消勾选再重新勾上（重新结项）、或已复核/已复审后内容又变了（复核争议），
    都会重置回 draft，审核人 / 复审人信息一并清空，重新走一遍。
    """
    ptype = (ptype or "").strip()
    code = str(code or "").strip().upper()
    if not ptype or not code:
        raise ValueError("项目类型与编号不能为空")
    status = status if status in (AUDIT_DRAFT, AUDIT_PENDING) else AUDIT_DRAFT
    now = _now()
    with tx() as conn:
        conn.execute(
            "INSERT INTO project_audits(ptype,code,project_id,name,status,"
            "auditor_id,auditor_name,created_at,submitted_at,reviewed_at,"
            "confirmer_id,confirmer_name,confirmed_at) "
            "VALUES(?,?,?,?,?,0,'',?,?,'',0,'','') "
            "ON CONFLICT(ptype,code) DO UPDATE SET "
            "  project_id=excluded.project_id, name=excluded.name, status=excluded.status, "
            "  auditor_id=0, auditor_name='', created_at=excluded.created_at, "
            "  submitted_at=excluded.submitted_at, reviewed_at='', "
            "  confirmer_id=0, confirmer_name='', confirmed_at=''",
            (ptype, code, int(project_id or 0), (name or "").strip(), status,
             now, now if status == AUDIT_PENDING else ""))
        row = conn.execute(
            "SELECT * FROM project_audits WHERE ptype=? AND code=?", (ptype, code)).fetchone()
    return _audit_public(dict(row))


def submit_audit(aid: int):
    """打勾人确认「提交审核通知」：draft → pending（审核员这时才收到提醒）。

    只有 draft 能提交；已经 pending / audited / done / void 的返回 None，
    由接口层给出提示（重复提交不会重复发通知）。
    """
    aid = int(aid or 0)
    with tx() as conn:
        row = conn.execute("SELECT * FROM project_audits WHERE id=?", (aid,)).fetchone()
        if not row or (row["status"] or "") != AUDIT_DRAFT:
            return None
        conn.execute(
            "UPDATE project_audits SET status=?, submitted_at=? WHERE id=?",
            (AUDIT_PENDING, _now(), aid))
        new = dict(conn.execute("SELECT * FROM project_audits WHERE id=?", (aid,)).fetchone())
    return _audit_public(new)


def skip_audit(aid: int):
    """打勾人选「不提交」：draft → skipped。

    项目已经做完，但这一轮不打算送审 —— 不发任何通知、不进任何人的待办，
    只把审核单留成一条历史记录（列表里不再出现「待提交审核」标记）。
    以后又改了内容、重新结项，会重新生成一条 draft 再问一次。
    """
    aid = int(aid or 0)
    with tx() as conn:
        row = conn.execute("SELECT * FROM project_audits WHERE id=?", (aid,)).fetchone()
        if not row or (row["status"] or "") != AUDIT_DRAFT:
            return None
        conn.execute("UPDATE project_audits SET status=? WHERE id=?", (AUDIT_SKIPPED, aid))
        new = dict(conn.execute("SELECT * FROM project_audits WHERE id=?", (aid,)).fetchone())
    return _audit_public(new)


def get_audit(aid: int):
    with tx() as conn:
        row = conn.execute("SELECT * FROM project_audits WHERE id=?", (int(aid or 0),)).fetchone()
    return _audit_public(dict(row)) if row else None


def get_audit_by(ptype: str, code: str):
    """按 (类型, 编号) 取审核单（编号忽略大小写）。没有则 None。"""
    with tx() as conn:
        row = conn.execute(
            "SELECT * FROM project_audits WHERE ptype=? AND UPPER(code)=UPPER(?)",
            ((ptype or "").strip(), str(code or "").strip())).fetchone()
    return _audit_public(dict(row)) if row else None


def audit_map() -> dict:
    """{(ptype, CODE): {id, status, auditor_name, confirmer_name}} 一次取全，供通知列表打标。

    code 一律按大写做键 —— 通知里存的编号大小写不一定和审核单一致。
    """
    with tx() as conn:
        rows = conn.execute("SELECT id, ptype, code, status, auditor_name, confirmer_name "
                            "FROM project_audits").fetchall()
    return {(r["ptype"], str(r["code"] or "").upper()):
            {"id": r["id"], "status": r["status"],
             "auditor_name": r["auditor_name"] or "",
             "confirmer_name": r["confirmer_name"] or ""} for r in rows}


def _audit_where(status: str):
    """审核单查询条件。status='open' = 待审核 + 待复审（还没走完流程）。"""
    if not status:
        return "", []
    if status == "open":
        return "WHERE status IN (?,?)", [AUDIT_PENDING, AUDIT_AUDITED]
    return "WHERE status=?", [str(status)]


def list_audits(status: str = "pending", limit: int = 200) -> list:
    where, args = _audit_where(status)
    with tx() as conn:
        rows = conn.execute(
            f"SELECT * FROM project_audits {where} ORDER BY id DESC LIMIT ?",
            args + [int(limit or 200)]).fetchall()
    return [_audit_public(dict(r)) for r in rows]


def list_open_audits(is_admin: bool = False, limit: int = 200,
                     review_only: bool = False) -> list:
    """「待我处理」清单。

    ★ 审核员只算 pending（他复核完就交出去了）。
    ★ 管理员**只算 audited（复审）**：复核是审核员的活，管理员插进去只会看到
      同一件事出现在两处（2026-11-06 用户反馈：管理员账号又收到「待审核」卡片）。
      唯一例外：全站还没配审核员（has_auditor() 为假）时才把 pending 一并给他，
      否则那条单子没人能审，流程会卡死。
    ★ draft（项目已完成、还没提交审核）**不进任何人的待办**：它只是一个
      「谁都能补提交」的中间态，由打勾人自己弹窗确认；只有管理员能在
      「待审核项目」弹窗里看到那一小段清单（见 api_audits?status=draft）。
    ★ review_only=True：消息中心工作台只要「待复审」，与上面的口径一致。
    """
    if is_admin:
        if review_only or has_auditor():
            return list_audits(AUDIT_AUDITED, limit=limit)
        return list_audits("open", limit=limit)
    return list_audits(AUDIT_PENDING, limit=limit)


def void_audit(ptype: str, code: str) -> int:
    """撤回审核单：项目退出「已完成」状态（取消勾选 / 复核不通过退回返工）时用。

    待提交、待审核、待复审都要撤 —— 项目都没做完，管理员点「复审通过」更说不通。
    已复审（done）的历史记录保留。
    """
    with tx() as conn:
        cur = conn.execute(
            "UPDATE project_audits SET status=?, reviewed_at=? "
            "WHERE ptype=? AND UPPER(code)=UPPER(?) AND status IN (?,?,?)",
            (AUDIT_VOID, _now(), (ptype or "").strip(), str(code or "").strip(),
             AUDIT_DRAFT, AUDIT_PENDING, AUDIT_AUDITED))
        return int(cur.rowcount or 0)


def count_audits(status: str = "pending") -> int:
    where, args = _audit_where(status)
    with tx() as conn:
        return conn.execute(f"SELECT COUNT(*) n FROM project_audits {where}", args).fetchone()["n"]


def complete_audit(aid: int, auditor: dict, final: bool = False):
    """审核员复核完成。已处理过则返回 None（避免重复通知 / 重复开单）。

    final=False → status='audited'，交回管理员复审（管理员的消息中心会多一条「请复审」）；
    final=True  → 管理员自己点的「审核完成」，一步到位 done（不给自己发复审提醒）。

    ⚠️ auditor_name 存的是**姓名**（见 person_label）；账号没填姓名时存「账号 xxx」，
    不存登录名 —— 消息中心里显示的是「✅ 已审核（某某某）」。
    """
    auditor = auditor or {}
    with tx() as conn:
        row = conn.execute("SELECT * FROM project_audits WHERE id=?", (int(aid or 0),)).fetchone()
        if not row:
            return None
        row = dict(row)
        if (row.get("status") or AUDIT_PENDING) != AUDIT_PENDING:
            return None
        now = _now()
        uid = int(auditor.get("id") or 0)
        who = person_label(auditor)
        if final:
            conn.execute(
                "UPDATE project_audits SET status=?, auditor_id=?, auditor_name=?, "
                "reviewed_at=?, confirmer_id=?, confirmer_name=?, confirmed_at=? WHERE id=?",
                (AUDIT_DONE, uid, who, now, uid, who, now, row["id"]))
        else:
            conn.execute(
                "UPDATE project_audits SET status=?, auditor_id=?, auditor_name=?, "
                "reviewed_at=? WHERE id=?",
                (AUDIT_AUDITED, uid, who, now, row["id"]))
        new = dict(conn.execute("SELECT * FROM project_audits WHERE id=?", (row["id"],)).fetchone())
    return _audit_public(new)


def confirm_audit(aid: int, confirmer: dict):
    """管理员复审通过：audited → done，记下复审人。

    只认 audited —— pending 说明审核员还没复核（管理员想直接审请走 complete_audit(final=True)），
    done/void 都不该再被点。状态不对返回 None，由接口层给出提示。
    """
    confirmer = confirmer or {}
    with tx() as conn:
        row = conn.execute("SELECT * FROM project_audits WHERE id=?", (int(aid or 0),)).fetchone()
        if not row:
            return None
        row = dict(row)
        if (row.get("status") or "") != AUDIT_AUDITED:
            return None
        conn.execute(
            "UPDATE project_audits SET status=?, confirmer_id=?, confirmer_name=?, "
            "confirmed_at=? WHERE id=?",
            (AUDIT_DONE, int(confirmer.get("id") or 0), person_label(confirmer),
             _now(), row["id"]))
        new = dict(conn.execute("SELECT * FROM project_audits WHERE id=?", (row["id"],)).fetchone())
    return _audit_public(new)


def list_auditors() -> list:
    """有审核权限、且启用中的普通账户。"""
    with tx() as conn:
        rows = conn.execute(
            "SELECT id, username, display_name, platform FROM users "
            "WHERE role=? AND can_audit=1 AND active=1 ORDER BY id",
            (ROLE_USER,)).fetchall()
    return [dict(r) for r in rows]


def has_auditor() -> bool:
    with tx() as conn:
        return bool(conn.execute(
            "SELECT 1 FROM users WHERE role=? AND can_audit=1 AND active=1 LIMIT 1",
            (ROLE_USER,)).fetchone())


# ================================================================ 细胞冻存 / 抗体库
# 模型约定：
#   · 一个盒子 = n_rows × n_cols 个格位，建盒时一次性铺满，slot_no 从 1 起
#   · 格位只有「在库(stored)」和「空闲('')」两种物理状态
#   · 流水是「存取记录」的唯一事实来源；**可以编辑和删除**（2026-12-10 用户要求），
#     所以任何增 / 改 / 删之后都必须调 _recalc_slot 重算格位状态，
#     否则会出现「流水里写着在库、格子上却是空的」这种对不上的情况
#   · 动作只保留「冻存 / 复苏」（2026-12-10 晚删除 take 取用 / discard 废弃：
#     实操里它们和复苏没有区分度，多两个选项只会让记账变慢）
#
# ★ 抗体库（2026-12-14）：**同一套表**，靠 freeze_boxes.kind 区分 ——
#   cell = 细胞冻存（一格有管没管），ab = 抗体库（一格看剩余体积 μl）。
#   · 动作完全分开：细胞 冻存/复苏；抗体 入库/取用（key 用 in/out，别复用 freeze/thaw，
#     否则老流水的 take 停用逻辑会和取用撞车）
#   · 抗体库的格位状态不只看「最新一条」，而是**按整格流水累计**：
#     剩余 = Σ入库 − Σ取用，>0 才是在库；取到 0 自动回空闲。
#   · 字段沿用冻存那套：passage 在抗体库界面叫「批号」，source 仍是宿主来源。
FREEZE_ACTIONS = [
    ("freeze", "冻存"),
    ("thaw", "复苏"),
]
AB_ACTIONS = [
    ("in", "入库"),
    ("out", "取用"),
]
# 两个库的元信息：接口 /api/freeze/boxes 会按 kind 下发一份，
# 前端首屏另有自带的同口径文案（FZ_UI），加库时两边都要加，别只改一处。
FREEZE_KINDS = {
    "cell": {
        "label": "细胞冻存",
        "box_label": "冻存盒",
        "item_label": "细胞",
        "unit": "管",
        "actions": FREEZE_ACTIONS,
        "source_label": "细胞来源",
        "passage_label": "代次",
    },
    "ab": {
        "label": "抗体库",
        "box_label": "抗体盒",
        "item_label": "抗体",
        "unit": "支",
        "actions": AB_ACTIONS,
        "source_label": "宿主种属",
        "passage_label": "批号",
    },
}
# 盒子专属色（2026-12-10 晚）。取值全部来自项目既有的语义色，所以明暗两套主题下
# 自动有对应变深/变亮版本，不会跳出一个跟界面不搭的野色。
# ⚠️ 这份列表同时被 _migrate 用来给老盒子回填随机色，别改成 dict 结构。
FREEZE_BOX_COLORS = ["blue", "green", "cyan", "purple", "amber", "rose", "indigo"]
# ⚠️ 标签表必须**多于**动作表：早期版本可能已经写进 take / discard 的流水，
# 删掉标签会让那些老记录在界面上只剩裸 key（take），没法读也不方便改正。
FREEZE_ACTION_LABEL = dict(FREEZE_ACTIONS)
FREEZE_ACTION_LABEL.update({"take": "取用（已停用）", "discard": "废弃（已停用）"})
FREEZE_ACTION_LABEL.update(dict(AB_ACTIONS))
FREEZE_STATUS_LABEL = {"stored": "在库", "": "空闲"}
# 动作 → 处理完之后该格的状态。同时也是「合法动作」白名单：
# 不在表里的（含旧的 take / discard）一律拒绝新建 / 改名成该动作。
# ⚠️ 抗体库的 stored 只是「登记了一下」，最终状态由剩余体积决定（见 _recalc_slot）。
_FREEZE_AFTER = {"freeze": "stored", "thaw": ""}
_AB_AFTER = {"in": "stored", "out": "stored"}
_AFTER_BY_KIND = {"cell": _FREEZE_AFTER, "ab": _AB_AFTER}
# 细胞来源（2026-12-10 取代「管数」：一格一次就是 1 管，管数没有意义）
# 2026-12-16 用户要求：来源展示统一改成英文（Human / Rat / Mouse / Rabbit），与抗体库口径一致；
# 存的仍是 key（human/rat/mouse/rabbit），老数据不用迁移，改标签即全站生效。
FREEZE_SOURCES = [
    ("human", "Human"),
    ("rat", "Rat"),
    ("mouse", "Mouse"),
    ("rabbit", "Rabbit"),
]
FREEZE_SOURCE_LABEL = dict(FREEZE_SOURCES)

# ---------------- 抗体库的选项（2026-12-14 用户指定，用英文原词） ----------------
# 宿主种属：抗体是在哪种动物里制备的（Goat 是新增的，细胞库不用）
AB_HOSTS = [
    ("goat", "Goat"),
    ("rabbit", "Rabbit"),
    ("mouse", "Mouse"),
    ("rat", "Rat"),
    ("human", "Human"),
]
AB_HOST_LABEL = dict(AB_HOSTS)
# 反应种属：这支抗体能识别哪些种属的抗原（没有 Goat）
AB_REACT_SPECIES = [
    ("rabbit", "Rabbit"),
    ("mouse", "Mouse"),
    ("rat", "Rat"),
    ("human", "Human"),
]
AB_REACT_LABEL = dict(AB_REACT_SPECIES)
# 应用：可多选，写库存成逗号分隔的 key
AB_APPLICATIONS = [
    ("ihc", "IHC"),
    ("flow", "Flow Cyt"),
    ("wb", "WB"),
    ("icc_if", "ICC/IF"),
]
AB_APP_LABEL = dict(AB_APPLICATIONS)

# 每种库的「来源」选项与标签表：细胞是中文来源，抗体是宿主种属
SOURCES_BY_KIND = {"cell": FREEZE_SOURCES, "ab": AB_HOSTS}
SOURCE_LABEL_BY_KIND = {"cell": FREEZE_SOURCE_LABEL, "ab": AB_HOST_LABEL}
# 盒子的行列上限：防止误填 999×999 把库撑爆（99 格是常规规格，多留一档）
FREEZE_MAX_SIDE = 30


def freeze_kind(kind) -> str:
    """库种类归一化：空值按细胞冻存处理（老接口不带 kind 时行为不变）。"""
    k = str(kind or "").strip() or "cell"
    if k not in FREEZE_KINDS:
        raise ValueError("库类型不合法")
    return k


def _kind_actions(kind: str) -> dict:
    return _AFTER_BY_KIND[freeze_kind(kind)]


def _norm_volume(value) -> float:
    """抗体体积：空值 = 0，非数字 / 负数一律拒绝，最多两位小数。

    允许用户直接粘「100μl」「100 ul」，省得因为单位被卡住。
    """
    if value is None:
        return 0.0
    s = str(value).strip().lower().replace("μl", "").replace("µl", "")
    s = s.replace("ul", "").replace("μ", "").strip()
    if not s:
        return 0.0
    try:
        v = float(s)
    except (TypeError, ValueError):
        raise ValueError("体积必须是数字（单位 μl）")
    if v < 0:
        raise ValueError("体积不能是负数")
    if v > 1000000:
        raise ValueError("体积过大，请检查单位（μl）")
    return round(v, 2)


def _fmt_vol(v) -> str:
    """体积展示：95 / 12.5 / 100，不带多余的 0。"""
    s = f"{round(float(v or 0), 2):.2f}".rstrip("0").rstrip(".")
    return s or "0"


def _freeze_box_public(row) -> dict:
    d = dict(row)
    total = int(d.get("total") or 0)
    used = int(d.get("used") or 0)
    return {
        "id": d["id"],
        "kind": d.get("kind") or "cell",
        "name": d.get("name") or "",
        "tank": d.get("tank") or "",
        "color": d.get("color") or "blue",
        "n_rows": int(d.get("n_rows") or 9),
        "n_cols": int(d.get("n_cols") or 9),
        "sort": int(d.get("sort") or 0),
        "note": d.get("note") or "",
        "created_at": d.get("created_at") or "",
        "updated_at": d.get("updated_at") or "",
        "total": total,
        "used": used,
        "free": max(total - used, 0),
        # 抗体库：整盒剩余体积合计（细胞冻存恒为 0）
        "remain_total": round(float(d.get("remain_total") or 0), 2),
    }


def _freeze_event_public(row, kind: str = "cell", dmap: dict | None = None) -> dict:
    d = dict(row)
    act = d.get("action") or ""
    src = d.get("source") or ""
    k = freeze_kind(kind)
    react = _sort_keys([x for x in str(d.get("react_species") or "").split(",") if x],
                       AB_REACT_LABEL)
    apps = _sort_keys([x for x in str(d.get("applications") or "").split(",") if x],
                      AB_APP_LABEL)
    cell_name = d.get("cell_name") or ""
    full_name = ""
    if dmap is not None:
        full_name = (dmap.get(_dict_code_key(cell_name)) or {}).get("full_name") or ""
    return {
        "id": d["id"],
        "box_id": d["box_id"],
        "slot_no": d["slot_no"],
        "action": act,
        "action_label": FREEZE_ACTION_LABEL.get(act, act),
        "cell_name": cell_name,
        "cell_full_name": full_name,
        "passage": d.get("passage") or "",
        "source": src,
        "source_label": SOURCE_LABEL_BY_KIND[k].get(src, src),
        "react_species": react,
        "react_labels": [AB_REACT_LABEL.get(x, x) for x in react],
        "applications": apps,
        "application_labels": [AB_APP_LABEL.get(x, x) for x in apps],
        "volume": round(float(d.get("volume") or 0), 2),
        "date": d.get("ev_date") or "",
        "viability": d.get("viability") or "",
        "person": d.get("person") or "",
        "note": d.get("note") or "",
        "created_at": d.get("created_at") or "",
    }


def list_freeze_boxes(kind: str = "cell") -> list:
    """某一类库的全部盒子 + 每盒「总数 / 已占用 / 空闲 / 剩余体积」+ 全部格位。

    格位一并带回来：网格页要把所有盒子一次画满，分盒再请求 N 次反而慢
    （10 盒 × 81 格也就几百条，JSON 十几 KB）。
    """
    k = freeze_kind(kind)
    sql = (
        "SELECT b.*, COUNT(s.id) AS total, "
        "COALESCE(SUM(CASE WHEN s.status='stored' THEN 1 ELSE 0 END), 0) AS used, "
        "COALESCE(SUM(s.remaining), 0) AS remain_total "
        "FROM freeze_boxes b LEFT JOIN freeze_slots s ON s.box_id = b.id "
        "WHERE b.kind=? "
        "GROUP BY b.id ORDER BY b.sort, b.id"
    )
    with tx() as conn:
        rows = conn.execute(sql, (k,)).fetchall()
        slot_rows = conn.execute(
            "SELECT s.box_id, s.slot_no, s.status, s.cell_name, s.remaining "
            "FROM freeze_slots s JOIN freeze_boxes b ON b.id = s.box_id "
            "WHERE b.kind=? ORDER BY s.box_id, s.slot_no", (k,)).fetchall()
        dmap = _dict_map(conn, k)
    boxes = [_freeze_box_public(r) for r in rows]
    by_id = {b["id"]: b for b in boxes}
    for b in boxes:
        b["slots"] = []
    for s in slot_rows:
        b = by_id.get(s["box_id"])
        if b is not None:
            name = s["cell_name"] or ""
            b["slots"].append({"slot_no": int(s["slot_no"]),
                               "status": s["status"] or "",
                               "cell_name": name,
                               "full_name": (dmap.get(_dict_code_key(name)) or {}).get(
                                   "full_name") or "",
                               "remaining": round(float(s["remaining"] or 0), 2)})
    return boxes


def create_freeze_box(name: str = "", n_rows: int = 9, n_cols: int = 9,
                      tank: str = "", note: str = "", kind: str = "cell") -> dict:
    """建盒：插一条 freeze_boxes，并按 n_rows×n_cols 铺满格位。

    ★ 铺格和建盒在**同一个事务**里 —— 否则中途失败会留下一个没有格子的空盒子，
      前端渲染出来就是一片空白，看上去像 bug。
    ★ kind 决定这是细胞冻存盒还是抗体盒；名字自动编号也**按种类分别数**，
      否则细胞冻存有几盒会把抗体盒的默认名挤成「盒子 4」。
    """
    k = freeze_kind(kind)
    try:
        nr = int(n_rows or 9)
        nc = int(n_cols or 9)
    except (TypeError, ValueError):
        raise ValueError("格位行列数必须是数字")
    if not (1 <= nr <= FREEZE_MAX_SIDE and 1 <= nc <= FREEZE_MAX_SIDE):
        raise ValueError(f"行列数需在 1~{FREEZE_MAX_SIDE} 之间")
    now = _now()
    with tx() as conn:
        if not (name or "").strip():
            n = conn.execute("SELECT COUNT(*) FROM freeze_boxes WHERE kind=?",
                             (k,)).fetchone()[0]
            name = f"盒子 {int(n) + 1}"
        nxt = conn.execute(
            "SELECT COALESCE(MAX(sort), 0) + 1 FROM freeze_boxes WHERE kind=?",
            (k,)).fetchone()[0]
        # 专属色：优先挑还没被别的盒子占用的颜色（7 个以内必然不撞），
        # 都被占满了才退化成从全色盘随机。建好之后固定不变，刷新也不会换色。
        used = {r["color"] for r in conn.execute(
            "SELECT color FROM freeze_boxes WHERE COALESCE(color,'')<>''")}
        free = [c for c in FREEZE_BOX_COLORS if c not in used] or FREEZE_BOX_COLORS
        color = random.choice(free)
        cur = conn.execute(
            "INSERT INTO freeze_boxes(kind, name, tank, color, n_rows, n_cols, sort, note, "
            "created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
            (k, name.strip(), (tank or "").strip(), color, nr, nc, int(nxt or 1),
             (note or "").strip(), now, now))
        bid = cur.lastrowid
        conn.executemany(
            "INSERT INTO freeze_slots(box_id, slot_no, status, cell_name, remaining, "
            "updated_at) VALUES(?,?,'','',0,?)",
            [(bid, i + 1, now) for i in range(nr * nc)])
        row = conn.execute(
            "SELECT b.*, COUNT(s.id) AS total, "
            "COALESCE(SUM(CASE WHEN s.status='stored' THEN 1 ELSE 0 END), 0) AS used, "
            "COALESCE(SUM(s.remaining), 0) AS remain_total "
            "FROM freeze_boxes b LEFT JOIN freeze_slots s ON s.box_id=b.id "
            "WHERE b.id=? GROUP BY b.id", (bid,)).fetchone()
    return _freeze_box_public(row)


def update_freeze_box(bid: int, payload: dict) -> bool:
    sets, args = [], []
    if "name" in payload:
        v = (payload.get("name") or "").strip()
        if not v:
            raise ValueError("盒子名不能为空")
        sets.append("name=?")
        args.append(v)
    if "tank" in payload:
        sets.append("tank=?")
        args.append((payload.get("tank") or "").strip())
    if "note" in payload:
        sets.append("note=?")
        args.append((payload.get("note") or "").strip())
    if not sets:
        return False
    sets.append("updated_at=?")
    args.append(_now())
    args.append(int(bid))
    with tx() as conn:
        return conn.execute(
            f"UPDATE freeze_boxes SET {', '.join(sets)} WHERE id=?", args).rowcount > 0


def delete_freeze_box(bid: int) -> bool:
    """删盒：连同格位与流水一起清掉（管理员操作，前端要二次确认）。"""
    with tx() as conn:
        cur = conn.execute("DELETE FROM freeze_boxes WHERE id=?", (int(bid),))
        if cur.rowcount <= 0:
            return False
        conn.execute("DELETE FROM freeze_slots WHERE box_id=?", (int(bid),))
        conn.execute("DELETE FROM freeze_events WHERE box_id=?", (int(bid),))
    return True


def freeze_box_detail(bid: int) -> dict | None:
    """盒子详情：盒子信息 + 全部格位（网格数据，slot_no 升序）。"""
    with tx() as conn:
        row = conn.execute(
            "SELECT b.*, COUNT(s.id) AS total, "
            "COALESCE(SUM(CASE WHEN s.status='stored' THEN 1 ELSE 0 END), 0) AS used, "
            "COALESCE(SUM(s.remaining), 0) AS remain_total "
            "FROM freeze_boxes b LEFT JOIN freeze_slots s ON s.box_id=b.id "
            "WHERE b.id=? GROUP BY b.id", (int(bid),)).fetchone()
        if not row:
            return None
        slots = conn.execute(
            "SELECT slot_no, status, cell_name, remaining FROM freeze_slots "
            "WHERE box_id=? ORDER BY slot_no", (int(bid),)).fetchall()
        dmap = _dict_map(conn, row["kind"] or "cell")
    box = _freeze_box_public(row)
    box["slots"] = [{"slot_no": int(s["slot_no"]),
                     "status": s["status"] or "",
                     "cell_name": s["cell_name"] or "",
                     "full_name": (dmap.get(_dict_code_key(s["cell_name"])) or {}).get(
                         "full_name") or "",
                     "remaining": round(float(s["remaining"] or 0), 2)} for s in slots]
    return box


def freeze_slot_events(bid: int, slot_no: int) -> list:
    """某一格的存取流水（倒序：最新一条在最上面）。"""
    with tx() as conn:
        box = conn.execute("SELECT kind FROM freeze_boxes WHERE id=?", (int(bid),)).fetchone()
        kind = freeze_kind(box["kind"]) if box else "cell"
        rows = conn.execute(
            "SELECT * FROM freeze_events WHERE box_id=? AND slot_no=? "
            "ORDER BY id DESC", (int(bid), int(slot_no))).fetchall()
        dmap = _dict_map(conn, kind)
    return [_freeze_event_public(r, kind, dmap) for r in rows]


def search_freeze_cells(keyword: str, limit: int = 200, kind: str = "cell") -> list:
    """按细胞名 / 抗体名搜**所有在库格位**（跨盒子）。

    只搜 status='stored' 的格 —— 已经复苏/取完的位置不该出现在结果里，
    否则查出来一堆空位，等于没查。
    代次 / 来源 / 入库日期取该格**最近一条「入库类」记录**（用相关子查询，
    结果集最多几百条，一次查完比拼 N+1 更省事）。抗体库（kind=ab）额外带剩余体积。
    """
    k = freeze_kind(kind)
    first_act = "in" if k == "ab" else "freeze"
    kw = (keyword or "").strip()
    if not kw:
        return []
    needle = kw.casefold()
    # ⚠️ LIKE 里 % 和 _ 是通配符：用户随手输入一个「_」会把整库都捞出来。
    #    这里转义成字面量（ESCAPE '\'），同时不影响大小写不敏感匹配
    #    —— SQLite 的 LIKE 对 ASCII 本来就忽略大小写，GAPDH / gapdh / Gapdh 都能命中。
    esc = kw.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    like = f"%{esc}%"
    base_sql = (
        "SELECT s.box_id, s.slot_no, s.cell_name, s.remaining, b.name AS box_name, b.tank, "
        "  (SELECT e.passage FROM freeze_events e WHERE e.box_id=s.box_id "
        "     AND e.slot_no=s.slot_no AND e.action=? ORDER BY e.id DESC LIMIT 1) AS passage, "
        "  (SELECT e.source  FROM freeze_events e WHERE e.box_id=s.box_id "
        "     AND e.slot_no=s.slot_no AND e.action=? ORDER BY e.id DESC LIMIT 1) AS source, "
        "  (SELECT e.ev_date FROM freeze_events e WHERE e.box_id=s.box_id "
        "     AND e.slot_no=s.slot_no AND e.action=? ORDER BY e.id DESC LIMIT 1) AS ev_date "
        "FROM freeze_slots s JOIN freeze_boxes b ON b.id=s.box_id "
        "WHERE b.kind=? AND s.status='stored' "
    )
    with tx() as conn:
        dmap = _dict_map(conn, k)
        # 字典命中（简称或中文全称包含关键词）→ 这些简称的格子也要搜出来
        dict_codes = [e["code"] for key, e in dmap.items()
                      if needle in key or needle in (e.get("full_name") or "").casefold()]
        where = "AND s.cell_name LIKE ? ESCAPE '\\'"
        params = [first_act, first_act, first_act, k, like]
        if dict_codes:
            where = ("AND (s.cell_name LIKE ? ESCAPE '\\' "
                     "OR LOWER(TRIM(s.cell_name)) IN (" + ",".join("?" for _ in dict_codes) + "))")
            params.extend(c.strip().lower() for c in dict_codes)
        sql = base_sql + where + " ORDER BY b.sort, b.id, s.slot_no LIMIT ?"
        rows = conn.execute(sql, (*params, int(limit or 200))).fetchall()
        # ★ Unicode 兜底：SQLite 的 LIKE 只对 ASCII 忽略大小写，
        #   希腊/西里尔大写（如 Β-actin vs β-actin）折不了，这类关键词会 0 命中。
        #   只在「一条都没搜到」且关键词确实存在大小写差异时才补一轮 Python
        #   casefold 比对 —— 常规搜索不受影响，大库也不会每次全表扫。
        if not rows and kw.casefold() != kw:
            base = conn.execute(
                base_sql + "ORDER BY b.sort, b.id, s.slot_no",
                (first_act, first_act, first_act, k)).fetchall()
            rows = []
            for r in base:
                key = _dict_code_key(r["cell_name"])
                full = ((dmap.get(key) or {}).get("full_name") or "").casefold()
                if needle in (r["cell_name"] or "").casefold() or needle in full or needle in key:
                    rows.append(r)
            rows = rows[:int(limit or 200)]
    out = []
    for r in rows:
        name = r["cell_name"] or ""
        entry = dmap.get(_dict_code_key(name)) or {}
        # 字典里填了来源就以字典为准（展示口径统一，旧流水漏同步也能对上）
        src = entry.get("source") or r["source"] or ""
        out.append({
            "box_id": int(r["box_id"]),
            "box_name": r["box_name"] or "",
            "tank": r["tank"] or "",
            "slot_no": int(r["slot_no"]),
            "cell_name": name,
            "full_name": entry.get("full_name") or "",
            "remaining": round(float(r["remaining"] or 0), 2),
            "passage": r["passage"] or "",
            "source": src,
            "source_label": SOURCE_LABEL_BY_KIND[k].get(src, src),
            "date": r["ev_date"] or "",
        })
    return out


def add_freeze_events_batch(payload: dict, user=None) -> dict:
    """一次给多个格位写同一条记录（批量冻存 / 批量复苏 / 批量入库 / 批量取用）。

    ★ 不静默覆盖：
      · 批量入库（冻存） → 目标格**已经有东西**的直接跳过，记进 skipped；
      · 批量取用（复苏） → 目标格**本来就是空的**同样跳过。
      · 抗体库取用时**体积不够的格**单独记进 short，不写好再算成负数。
      调用方拿 skipped / short 去提示用户，比一句「成功」诚实。
    ★ 全部格位先校验范围，再开始写 —— 有一个越界就整单拒绝，不写一半。
    """
    user = user or {}
    try:
        bid = int(payload.get("box_id") or 0)
    except (TypeError, ValueError):
        raise ValueError("盒子编号不合法")
    raw = payload.get("slots")
    if not isinstance(raw, (list, tuple)) or not raw:
        raise ValueError("请先选择要处理的格位")
    slots = []
    for s in raw:
        try:
            v = int(s)
        except (TypeError, ValueError):
            raise ValueError("格位编号不合法")
        if v not in slots:
            slots.append(v)
    if len(slots) > 200:
        raise ValueError("一次最多处理 200 格")
    now = _now()
    added, skipped, short = [], [], []
    with tx() as conn:
        box = conn.execute("SELECT * FROM freeze_boxes WHERE id=?", (bid,)).fetchone()
        if not box:
            raise ValueError("盒子不存在")
        kind = freeze_kind(box["kind"])
        after = _kind_actions(kind)
        action = str(payload.get("action") or "").strip()
        if action not in after:
            raise ValueError("动作不合法")
        cell = str(payload.get("cell_name") or "").strip()
        if action == "freeze" and not cell:
            raise ValueError("冻存需要填写细胞名称")
        if kind == "ab" and action == "in" and not cell:
            raise ValueError("入库需要填写抗体名称")
        volume = _norm_volume(payload.get("volume")) if kind == "ab" else 0.0
        if kind == "ab" and volume <= 0:
            raise ValueError("请填写体积（μl）")
        source = _freeze_norm_source(payload.get("source"), kind)
        if not source:
            source = _dict_source(conn, kind, cell)      # 字典里有来源就自动带出
        react = (_norm_multi(payload.get("react_species"), AB_REACT_LABEL, "反应种属")
                 if kind == "ab" else [])
        apps = (_norm_multi(payload.get("applications"), AB_APP_LABEL, "应用")
                if kind == "ab" else [])
        react_s, apps_s = _join_keys(react), _join_keys(apps)
        ev_date = str(payload.get("ev_date") or "").strip() or datetime.now().strftime("%Y-%m-%d")
        person = str(payload.get("person") or "").strip()
        if not person:
            person = person_label(user) if (user and user.get("username")) else ""
        passage = str(payload.get("passage") or "").strip()
        viability = str(payload.get("viability") or "").strip()
        note = str(payload.get("note") or "").strip()
        total = int(box["n_rows"] or 9) * int(box["n_cols"] or 9)
        for slot in slots:
            if not (1 <= slot <= total):
                raise ValueError(f"格位 {slot} 超出范围（1~{total}）")
        for slot in slots:
            row = conn.execute(
                "SELECT status, remaining FROM freeze_slots WHERE box_id=? AND slot_no=?",
                (bid, slot)).fetchone()
            if row is None:
                skipped.append(slot)
                continue
            st = row["status"] or ""
            if action == "freeze" and st == "stored":
                skipped.append(slot)
                continue
            if action not in ("freeze", "in") and st != "stored":
                skipped.append(slot)
                continue
            # 抗体库取用：体积不够就整格跳过，别写成负数再夹回 0（对不上账）
            if kind == "ab" and action == "out":
                if volume > float(row["remaining"] or 0) + 0.005:
                    short.append(slot)
                    continue
            conn.execute(
                "INSERT INTO freeze_events(box_id, slot_no, action, cell_name, passage, "
                "source, react_species, applications, volume, ev_date, viability, person, "
                "user_id, note, created_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (bid, slot, action, cell, passage, source, react_s, apps_s, volume, ev_date,
                 viability, person, int(user.get("id") or 0), note, now))
            _recalc_slot(conn, bid, slot)
            added.append(slot)
    return {"added": added, "skipped": skipped, "short": short, "action": action,
            "action_label": FREEZE_ACTION_LABEL.get(action, action)}


def _freeze_norm_source(value, kind: str = "cell") -> str:
    """来源校验：只认该库种类白名单里的键（细胞=中文来源，抗体=宿主种属），空值允许。"""
    s = str(value or "").strip()
    if not s:
        return ""
    labels = SOURCE_LABEL_BY_KIND[freeze_kind(kind)]
    if s not in labels:
        raise ValueError("宿主种属不合法" if freeze_kind(kind) == "ab" else "来源不合法")
    return s


def _norm_multi(value, labels: dict, what: str) -> list:
    """多选字段归一化：接受列表或逗号分隔串，只留白名单里的键（按传入顺序去重）。

    空值 → []（不选就存空串），出现不认识的值直接拒，免得库里有读不懂的裸 key。
    """
    if isinstance(value, (list, tuple, set)):
        raw = [str(v or "").strip() for v in value]
    else:
        raw = [x.strip() for x in str(value or "").replace("；", ",").split(",")]
    out = []
    for k in raw:
        if not k:
            continue
        if k not in labels:
            raise ValueError(f"{what}不合法：{k}")
        if k not in out:
            out.append(k)
    return out


def _join_keys(keys: list) -> str:
    return ",".join(keys or [])


def _sort_keys(keys: list, labels: dict) -> list:
    """把多选键按**选项定义顺序**排一下（只影响显示，不改库里的存储顺序）。

    多选控件是按选项顺序勾的，存库时也是那个顺序；但如果先勾 Human 再勾 Mouse，
    存的顺序就跟着点击顺序走。让接口统一按 Rabbit/Mouse/Rat/Human、
    IHC/Flow Cyt/WB/ICC-IF 的固定顺序返回，界面上「表单里的已选」和
    「流水里的反应 Mouse、Rat、Human」就不会对不上。
    """
    order = {k: i for i, k in enumerate(labels.keys())}
    return sorted(keys or [], key=lambda k: (order.get(k, len(order)), k))


def _recalc_slot(conn, box_id: int, slot_no: int, kind: str | None = None) -> None:
    """按整格流水重算格位状态（细胞冻存 = 最新一条；抗体库 = 累计剩余体积）。

    ★ 这是流水可编辑/删除之后的**唯一状态来源**：新增、编辑、删除都要走它。
      细胞冻存口径：
        最新一条是 freeze → stored + 记下细胞名；其余动作 → 空闲 + 清空细胞名。
        历史流水里可能还有已停用的 take / discard，_FREEZE_AFTER 里查不到 → 同样算空闲。
      抗体库口径（2026-12-14）：
        剩余 = Σ入库体积 − Σ取用体积（流水顺序无关，全累计）；
        剩余 > 0 → 在库（名字取最后一次入库的名字），否则空闲并把名字清掉。
        取用不可能把体积取成负数 —— 写入前就拦了，这里再夹一次兜底老数据。
      一条都不剩（全删光）→ 空闲。
    """
    bid, sno = int(box_id), int(slot_no)
    if kind is None:
        row = conn.execute("SELECT kind FROM freeze_boxes WHERE id=?", (bid,)).fetchone()
        kind = freeze_kind(row["kind"]) if row else "cell"
    else:
        kind = freeze_kind(kind)
    remain = 0.0
    if kind == "ab":
        rows = conn.execute(
            "SELECT action, cell_name, volume FROM freeze_events "
            "WHERE box_id=? AND slot_no=? ORDER BY id", (bid, sno)).fetchall()
        name = ""
        for r in rows:
            v = float(r["volume"] or 0)
            if (r["action"] or "") == "in":
                remain += v
                if (r["cell_name"] or "").strip():
                    name = r["cell_name"].strip()
            elif (r["action"] or "") == "out":
                remain -= v
        remain = max(round(remain, 2), 0.0)
        status = "stored" if remain > 0.005 else ""
        if not status:
            name = ""
    else:
        last = conn.execute(
            "SELECT action, cell_name FROM freeze_events "
            "WHERE box_id=? AND slot_no=? ORDER BY id DESC LIMIT 1",
            (bid, sno)).fetchone()
        if not last:
            status, name = "", ""
        else:
            status = _FREEZE_AFTER.get(last["action"] or "", "")
            name = (last["cell_name"] or "") if status == "stored" else ""
    conn.execute(
        "UPDATE freeze_slots SET status=?, cell_name=?, remaining=?, updated_at=? "
        "WHERE box_id=? AND slot_no=?",
        (status, name, remain, _now(), bid, sno))


def _freeze_event_row(conn, eid: int):
    return conn.execute("SELECT * FROM freeze_events WHERE id=?", (int(eid),)).fetchone()


def add_freeze_event(payload: dict, user=None) -> dict:
    """记一条存取流水，并把对应格位的状态同步过来。

    校验要点：
      · 盒子和格位必须真实存在（格位越界 / 盒子被删都会在这里被拦下）
      · 动作必须属于该库种类（细胞 冻存/复苏；抗体 入库/取用），**不认识的直接拒**
      · 「冻存 / 入库」必须给名称，否则网格上只剩一个色块，等于没记
      · 来源要么空，要么必须是该库白名单里的值（细胞=人源…；抗体=宿主种属）
      · 抗体的反应种属 / 应用只能是预设选项，应用可多选
      · 抗体库必须有体积；取用不能超过该格剩余体积（否则账目会变成负数）
    """
    user = user or {}
    try:
        bid = int(payload.get("box_id") or 0)
        slot = int(payload.get("slot_no") or 0)
    except (TypeError, ValueError):
        raise ValueError("盒子或格位编号不合法")
    cell = str(payload.get("cell_name") or "").strip()
    ev_date = str(payload.get("ev_date") or "").strip() or datetime.now().strftime("%Y-%m-%d")
    person = str(payload.get("person") or "").strip()
    if not person:
        # person_label 在没有账号时兜底成「审核员」，那是审核模块的文案，
        # 冻存流水里留空更诚实（前端一般会把当前登录人预填进来）。
        person = person_label(user) if (user and user.get("username")) else ""
    now = _now()
    with tx() as conn:
        box = conn.execute("SELECT * FROM freeze_boxes WHERE id=?", (bid,)).fetchone()
        if not box:
            raise ValueError("盒子不存在")
        kind = freeze_kind(box["kind"])
        action = str(payload.get("action") or "").strip()
        if action not in _kind_actions(kind):
            raise ValueError("动作不合法")
        if action == "freeze" and not cell:
            raise ValueError("冻存需要填写细胞名称")
        if kind == "ab" and action == "in" and not cell:
            raise ValueError("入库需要填写抗体名称")
        volume = _norm_volume(payload.get("volume")) if kind == "ab" else 0.0
        if kind == "ab" and volume <= 0:
            raise ValueError("请填写体积（μl）")
        source = _freeze_norm_source(payload.get("source"), kind)
        if not source:
            source = _dict_source(conn, kind, cell)
        react = (_norm_multi(payload.get("react_species"), AB_REACT_LABEL, "反应种属")
                 if kind == "ab" else [])
        apps = (_norm_multi(payload.get("applications"), AB_APP_LABEL, "应用")
                if kind == "ab" else [])
        total = int(box["n_rows"] or 9) * int(box["n_cols"] or 9)
        if not (1 <= slot <= total):
            raise ValueError(f"格位超出范围（1~{total}）")
        if kind == "ab" and action == "out":
            cur = conn.execute(
                "SELECT remaining FROM freeze_slots WHERE box_id=? AND slot_no=?",
                (bid, slot)).fetchone()
            remain = float(cur["remaining"] or 0) if cur else 0.0
            if volume > remain + 0.005:
                raise ValueError(f"取用量超过剩余体积（剩余 {_fmt_vol(remain)} μl）")
        cur = conn.execute(
            "INSERT INTO freeze_events(box_id, slot_no, action, cell_name, passage, "
            "source, react_species, applications, volume, ev_date, viability, person, "
            "user_id, note, created_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (bid, slot, action, cell, str(payload.get("passage") or "").strip(),
             source, _join_keys(react), _join_keys(apps), volume, ev_date,
             str(payload.get("viability") or "").strip(),
             person, int(user.get("id") or 0), str(payload.get("note") or "").strip(), now))
        eid = cur.lastrowid
        _recalc_slot(conn, bid, slot, kind)
        ev = _freeze_event_row(conn, eid)
        dmap = _dict_map(conn, kind)
    return _freeze_event_public(ev, kind, dmap)


def update_freeze_event(eid: int, payload: dict):
    """改一条流水。盒子与格位**不允许改**（要挪位置就重新记一条）。

    改完必须重算该格状态 —— 比如把「冻存」改成「复苏」，格子就该回空闲；
    抗体库改体积 / 改方向后，剩余体积也要重新累计。
    返回新的 event；单子不存在返回 None。
    """
    action = str(payload.get("action") or "").strip()
    source = payload.get("source")
    with tx() as conn:
        row = _freeze_event_row(conn, eid)
        if not row:
            return None
        row = dict(row)
        box = conn.execute("SELECT kind FROM freeze_boxes WHERE id=?",
                           (int(row["box_id"]),)).fetchone()
        kind = freeze_kind(box["kind"]) if box else "cell"
        after = _kind_actions(kind)
        if action and action not in after:
            raise ValueError("动作不合法")
        new_action = action or row.get("action") or ""
        cell = (str(payload.get("cell_name")).strip() if "cell_name" in payload
                else (row.get("cell_name") or ""))
        if new_action == "freeze" and not cell:
            raise ValueError("冻存需要填写细胞名称")
        if kind == "ab" and new_action == "in" and not cell:
            raise ValueError("入库需要填写抗体名称")
        new_volume = (float(row.get("volume") or 0) if kind != "ab"
                      else (_norm_volume(payload.get("volume")) if "volume" in payload
                            else float(row.get("volume") or 0)))
        if kind == "ab":
            if new_volume <= 0:
                raise ValueError("请填写体积（μl）")
            # 改完之后不能把该格算成负数：拿「除本条以外的累计」做一次预演
            others = conn.execute(
                "SELECT action, volume FROM freeze_events "
                "WHERE box_id=? AND slot_no=? AND id<>?",
                (int(row["box_id"]), int(row["slot_no"]), int(eid))).fetchall()
            total = 0.0
            for r in others:
                v = float(r["volume"] or 0)
                total += v if (r["action"] or "") == "in" else -v
            total += new_volume if new_action == "in" else -new_volume
            if total < -0.005:
                raise ValueError("改完之后该格剩余体积会变成负数，请先调小取用量")
        sets, args = [], []
        if action:
            sets.append("action=?")
            args.append(action)
        if "cell_name" in payload:
            sets.append("cell_name=?")
            args.append(cell)
        if kind == "ab" and "volume" in payload:
            sets.append("volume=?")
            args.append(new_volume)
        if "passage" in payload:
            sets.append("passage=?")
            args.append(str(payload.get("passage") or "").strip())
        if source is not None:
            sets.append("source=?")
            args.append(_freeze_norm_source(source, kind))
        if kind == "ab" and "react_species" in payload:
            sets.append("react_species=?")
            args.append(_join_keys(_norm_multi(payload.get("react_species"),
                                               AB_REACT_LABEL, "反应种属")))
        if kind == "ab" and "applications" in payload:
            sets.append("applications=?")
            args.append(_join_keys(_norm_multi(payload.get("applications"),
                                               AB_APP_LABEL, "应用")))
        if "ev_date" in payload:
            sets.append("ev_date=?")
            args.append(str(payload.get("ev_date") or "").strip())
        if "viability" in payload:
            sets.append("viability=?")
            args.append(str(payload.get("viability") or "").strip())
        if "person" in payload:
            sets.append("person=?")
            args.append(str(payload.get("person") or "").strip())
        if "note" in payload:
            sets.append("note=?")
            args.append(str(payload.get("note") or "").strip())
        if not sets:
            return _freeze_event_public(row, kind, _dict_map(conn, kind))
        args.append(int(eid))
        conn.execute(f"UPDATE freeze_events SET {', '.join(sets)} WHERE id=?", args)
        _recalc_slot(conn, row["box_id"], row["slot_no"], kind)
        new = _freeze_event_row(conn, eid)
        dmap = _dict_map(conn, kind)
    return _freeze_event_public(new, kind, dmap)


def delete_freeze_event(eid: int) -> bool:
    """删一条流水，并重算该格状态（删掉最后一条冻存 → 格子回空闲）。"""
    with tx() as conn:
        row = _freeze_event_row(conn, eid)
        if not row:
            return False
        conn.execute("DELETE FROM freeze_events WHERE id=?", (int(eid),))
        _recalc_slot(conn, row["box_id"], row["slot_no"])
    return True


def update_ab_slot_props(bid: int, slot_no: int, payload: dict) -> bool:
    """修改抗体库某一格的「抗体信息」（名称/批号/宿主种属/反应种属/应用/说明）。

    ★ 2026-12-16 用户要求：抗体信息写错了后续也要能改（前端「抗体」栏的编辑按钮）。
      抗体一格就是一个抗体，所以改动写回**该格全部流水**：
        · 名称 / 批号 / 宿主种属 / 反应种属 / 应用 → 所有流水一起更新（历史显示不错位）；
        · 说明只写回入库流水（取用流水的 note 是操作备注，不覆盖）；
        · 最后走 _recalc_slot 重算格位 —— 在库时格位 cell_name 取最后一次入库的名称，
          所以改名后网格上的抗体名也会跟着变。
    """
    try:
        bid = int(bid)
        slot = int(slot_no)
    except (TypeError, ValueError):
        raise ValueError("盒子或格位编号不合法")
    cell = str(payload.get("cell_name") or "").strip()
    if not cell:
        raise ValueError("抗体名称不能为空")
    passage = str(payload.get("passage") or "").strip()
    source = _freeze_norm_source(payload.get("source"), "ab")
    react = _norm_multi(payload.get("react_species"), AB_REACT_LABEL, "反应种属")
    apps = _norm_multi(payload.get("applications"), AB_APP_LABEL, "应用")
    note = str(payload.get("note") or "").strip()
    with tx() as conn:
        box = conn.execute("SELECT * FROM freeze_boxes WHERE id=?", (bid,)).fetchone()
        if not box:
            raise ValueError("盒子不存在")
        if freeze_kind(box["kind"]) != "ab":
            raise ValueError("只有抗体库支持编辑抗体信息")
        total = int(box["n_rows"] or 9) * int(box["n_cols"] or 9)
        if not (1 <= slot <= total):
            raise ValueError(f"格位超出范围（1~{total}）")
        cnt = conn.execute(
            "SELECT COUNT(*) FROM freeze_events WHERE box_id=? AND slot_no=?",
            (bid, slot)).fetchone()[0]
        if not cnt:
            raise ValueError("这一格还没有入库记录，请先入库")
        conn.execute(
            "UPDATE freeze_events SET cell_name=?, passage=?, source=?, "
            "react_species=?, applications=? WHERE box_id=? AND slot_no=?",
            (cell, passage, source, _join_keys(react), _join_keys(apps), bid, slot))
        conn.execute(
            "UPDATE freeze_events SET note=? WHERE box_id=? AND slot_no=? AND action='in'",
            (note, bid, slot))
        _recalc_slot(conn, bid, slot, "ab")
    return True


def freeze_summary(kind: str = "cell") -> dict:
    """某一类库的全局概览：几个盒子、多少格、在库多少（管 / 支）、剩余总体积。"""
    k = freeze_kind(kind)
    with tx() as conn:
        row = conn.execute(
            "SELECT (SELECT COUNT(*) FROM freeze_boxes WHERE kind=?) AS boxes, "
            "(SELECT COUNT(*) FROM freeze_slots s JOIN freeze_boxes b ON b.id=s.box_id "
            "   WHERE b.kind=?) AS slots, "
            "(SELECT COUNT(*) FROM freeze_slots s JOIN freeze_boxes b ON b.id=s.box_id "
            "   WHERE b.kind=? AND s.status='stored') AS stored, "
            "(SELECT COALESCE(SUM(s.remaining), 0) FROM freeze_slots s "
            "   JOIN freeze_boxes b ON b.id=s.box_id WHERE b.kind=?) AS remain",
            (k, k, k, k)).fetchone()
    return {"kind": k,
            "boxes": int(row["boxes"] or 0),
            "slots": int(row["slots"] or 0),
            "stored": int(row["stored"] or 0),
            "remain": round(float(row["remain"] or 0), 2)}


def freeze_box_kind(bid: int) -> str | None:
    """盒子属于哪个库（权限判定要用）；盒子不存在返回 None。"""
    with tx() as conn:
        row = conn.execute("SELECT kind FROM freeze_boxes WHERE id=?", (int(bid),)).fetchone()
    return freeze_kind(row["kind"]) if row else None


def freeze_event_kind(eid: int) -> str | None:
    """一条流水属于哪个库（改 / 删流水时按它判权限）；不存在返回 None。"""
    with tx() as conn:
        row = conn.execute(
            "SELECT b.kind FROM freeze_events e JOIN freeze_boxes b ON b.id=e.box_id "
            "WHERE e.id=?", (int(eid),)).fetchone()
    return freeze_kind(row["kind"]) if row else None


# ================================================================ 细胞字典
# （2026-12-16 用户要求）
#   · 把「英文简称（BMSC / A549 / Raw264.7…）」和「中文全称 + 来源」解耦：
#     格位 / 流水里仍只存简称（cell_name），网格上继续保持短名不换行；
#     中文全称在展示时按简称（忽略大小写）查字典补上 —— 改一处字典，
#     所有在库格位、搜索、格子详情立刻跟着变，不用动任何一条流水。
#   · 来源（细胞=人源…；抗体=宿主种属）字典里有值时，会**同步写回**该简称
#     在对应库里所有流水的 source（历史 + 在库都同步）——改一处全库生效；
#     来源留空 = 不同步，保留各条流水自己的来源。
#   · 新登记冻存 / 入库流水时如果没选来源，后端会自动用字典里的来源兜底；
#     前端也会在输入简称时实时提示全称并自动选好来源。
# 说明：**只有细胞冻存有字典**（2026-12-16 用户确认）—— 抗体库一个抗体只会占一个格位，
# 不存在「同一抗体散落在多格、需要改一处全库同步」的场景，所以抗体库不再提供字典。
# 表里保留了 kind 列（历史兼容），但所有字典读写只接受 kind=cell；初始化时清理老抗体词条。
def _dict_code_key(code) -> str:
    """字典匹配键：去空格 + 忽略大小写（BMSC / bmsc / Bmsc 视为同一简称）。"""
    return str(code or "").strip().casefold()


def _freeze_dict_public(row, kind: str = "cell") -> dict:
    d = dict(row)
    k = freeze_kind(d.get("kind") or kind)
    src = d.get("source") or ""
    return {
        "id": d["id"],
        "kind": k,
        "code": d.get("code") or "",
        "full_name": d.get("full_name") or "",
        "source": src,
        "source_label": SOURCE_LABEL_BY_KIND[k].get(src, src),
        "note": d.get("note") or "",
        "created_at": d.get("created_at") or "",
        "updated_at": d.get("updated_at") or "",
    }


def _dict_map(conn, kind: str) -> dict:
    """{简称.casefold(): 词条} —— 仅在已打开的连接里用，给展示层补全称。"""
    if freeze_kind(kind) != "cell":
        return {}      # 抗体库没有字典
    rows = conn.execute("SELECT * FROM freeze_dict WHERE kind='cell' ORDER BY id").fetchall()
    return {_dict_code_key(r["code"]): _freeze_dict_public(r, "cell") for r in rows}


def _dict_source(conn, kind: str, code: str) -> str:
    """按简称查字典里的来源（没有登记 / 没填来源返回空串）。只有细胞库有字典。"""
    if freeze_kind(kind) != "cell":
        return ""
    key = _dict_code_key(code)
    if not key:
        return ""
    for k2, e in _dict_map(conn, kind).items():
        if k2 == key:
            return e.get("source") or ""
    return ""


def _sync_dict_source(conn, kind: str, code: str, source: str) -> int:
    """把字典来源同步到该简称在该库里的全部流水。返回被改动的流水条数。"""
    if freeze_kind(kind) != "cell":
        return 0
    if not source:
        return 0
    k = "cell"
    key = _dict_code_key(code)
    rows = conn.execute(
        "SELECT e.id, e.cell_name, e.source FROM freeze_events e "
        "JOIN freeze_boxes b ON b.id=e.box_id WHERE b.kind=?", (k,)).fetchall()
    ids = [int(r["id"]) for r in rows
           if _dict_code_key(r["cell_name"]) == key and (r["source"] or "") != source]
    if ids:
        conn.executemany("UPDATE freeze_events SET source=? WHERE id=?",
                         [(source, i) for i in ids])
    return len(ids)


def list_freeze_dict(kind: str = "cell") -> list:
    """细胞字典词条列表（抗体库没有字典，传 ab 返回空表）。"""
    if freeze_kind(kind) != "cell":
        return []
    with tx() as conn:
        rows = conn.execute(
            "SELECT * FROM freeze_dict WHERE kind='cell' ORDER BY code COLLATE NOCASE, id"
        ).fetchall()
    return [_freeze_dict_public(r, "cell") for r in rows]


def list_freeze_used_names(kind: str = "cell") -> list:
    """细胞库里出现过的简称（在库格位 + 历史流水），带回当前在库格数。

    字典弹窗用它把「已经冻存过但还没进字典」的简称也列出来，直接补全称 / 来源。
    抗体库没有字典，传 ab 返回空表。
    """
    k = freeze_kind(kind)
    if k != "cell":
        return []
    with tx() as conn:
        # 在库格位按当前名字计数（同名不同大小写最后在 Python 里合并）
        stored = conn.execute(
            "SELECT TRIM(s.cell_name) AS name, COUNT(*) AS n "
            "FROM freeze_slots s JOIN freeze_boxes b ON b.id=s.box_id "
            "WHERE b.kind=? AND s.status='stored' AND TRIM(COALESCE(s.cell_name,''))<>'' "
            "GROUP BY TRIM(s.cell_name)", (k,)).fetchall()
        hist = conn.execute(
            "SELECT TRIM(e.cell_name) AS name FROM freeze_events e "
            "JOIN freeze_boxes b ON b.id=e.box_id "
            "WHERE b.kind=? AND TRIM(COALESCE(e.cell_name,''))<>'' "
            "GROUP BY TRIM(e.cell_name)", (k,)).fetchall()
    names, counts = {}, {}
    for r in stored:
        key = _dict_code_key(r["name"])
        names.setdefault(key, r["name"])
        counts[key] = counts.get(key, 0) + int(r["n"] or 0)
    for r in hist:
        key = _dict_code_key(r["name"])
        names.setdefault(key, r["name"])
        counts.setdefault(key, 0)
    out = [{"code": names[key], "stored": counts.get(key, 0)} for key in names]
    out.sort(key=lambda x: x["code"].casefold())
    return out


def create_freeze_dict(kind: str, payload: dict) -> dict:
    """新增细胞字典词条：简称不能和同库已有词条重复（忽略大小写）。"""
    k = freeze_kind(kind)
    if k != "cell":
        raise ValueError("抗体库不需要字典，只有细胞冻存有细胞字典")
    code = str(payload.get("code") or "").strip()
    if not code:
        raise ValueError("请填写简称（如 BMSC / A549）")
    if len(code) > 60:
        raise ValueError("简称太长了（最多 60 字）")
    full_name = str(payload.get("full_name") or "").strip()
    if len(full_name) > 120:
        raise ValueError("中文全称太长了（最多 120 字）")
    source = _freeze_norm_source(payload.get("source"), k)
    note = str(payload.get("note") or "").strip()
    now = _now()
    with tx() as conn:
        rows = conn.execute("SELECT code FROM freeze_dict WHERE kind=?", (k,)).fetchall()
        if any(_dict_code_key(r["code"]) == _dict_code_key(code) for r in rows):
            raise ValueError(f"字典里已经有「{code}」了")
        cur = conn.execute(
            "INSERT INTO freeze_dict(kind, code, full_name, source, note, created_at, updated_at) "
            "VALUES(?,?,?,?,?,?,?)", (k, code, full_name, source, note, now, now))
        did = cur.lastrowid
        _sync_dict_source(conn, k, code, source)
        row = conn.execute("SELECT * FROM freeze_dict WHERE id=?", (did,)).fetchone()
    return _freeze_dict_public(row, k)


def update_freeze_dict(did: int, payload: dict):
    """改词条：简称不可改（格位按简称匹配，改了等于换了一个词）。

    只传了哪些字段就改哪些；来源有值就同步回该简称在库里的全部流水。
    """
    with tx() as conn:
        row = conn.execute("SELECT * FROM freeze_dict WHERE id=?", (int(did),)).fetchone()
        if not row:
            return None
        k = freeze_kind(row["kind"])
        if k != "cell":
            raise ValueError("抗体库不需要字典，只有细胞冻存有细胞字典")
        code = row["code"] or ""
        sets, args = [], []
        if "full_name" in payload:
            full_name = str(payload.get("full_name") or "").strip()
            if len(full_name) > 120:
                raise ValueError("中文全称太长了（最多 120 字）")
            sets.append("full_name=?")
            args.append(full_name)
        source = row["source"] or ""
        if "source" in payload:
            source = _freeze_norm_source(payload.get("source"), k)
            sets.append("source=?")
            args.append(source)
        if "note" in payload:
            sets.append("note=?")
            args.append(str(payload.get("note") or "").strip())
        if not sets:
            return _freeze_dict_public(row, k)
        sets.append("updated_at=?")
        args.append(_now())
        args.append(int(did))
        conn.execute(f"UPDATE freeze_dict SET {', '.join(sets)} WHERE id=?", args)
        if "source" in payload:
            _sync_dict_source(conn, k, code, source)
        new = conn.execute("SELECT * FROM freeze_dict WHERE id=?", (int(did),)).fetchone()
    return _freeze_dict_public(new, k)


def delete_freeze_dict(did: int) -> bool:
    """删词条：只删字典本身，格位 / 流水不受影响（简称仍在，只是不再显示中文全称）。"""
    with tx() as conn:
        return conn.execute("DELETE FROM freeze_dict WHERE id=?", (int(did),)).rowcount > 0


def freeze_dict_kind(did: int) -> str | None:
    """词条属于哪个库（鉴权用）；不存在返回 None。"""
    with tx() as conn:
        row = conn.execute("SELECT kind FROM freeze_dict WHERE id=?", (int(did),)).fetchone()
    return freeze_kind(row["kind"]) if row else None


# ================================================================ 动物笼位（2026-12-25）
# 规格由用户指定：大鼠 5×5＝25 笼（R-01…R-25），小鼠 6 列×7 行＝42 笼（M-01…M-42）。
# ★ 位移常量：要调网格只改 CAGE_KINDS + 前端 CAGE_LAYOUT；_seed_cages 幂等补位，
#   已有笼位内容一律不动。
CAGE_KINDS = [
    ("rat", "大鼠笼", 5, 5, "R"),      # key, 名称, 列数, 行数, 笼号前缀
    ("mouse", "小鼠笼", 6, 7, "M"),    # 小鼠 6 列 × 7 行 ＝ 42
]
CAGE_KIND_META = {
    k: {"key": k, "label": label, "cols": cols, "rows": rows, "prefix": prefix}
    for k, label, cols, rows, prefix in CAGE_KINDS
}
CAGE_STATUS = [("ok", "在养"), ("wait", "待取材"), ("obs", "观察期"), ("empty", "空笼")]
CAGE_STATUS_LABEL = dict(CAGE_STATUS)
CAGE_ACTION_LABEL = {
    "in": "入笼", "edit": "编辑信息", "change": "换笼", "take": "取材", "empty": "清空笼位",
    "care": "操作登记",
}
# 日常饲养护理动作（洗笼 / 消毒 / 换垫料 / 换水 / 换笼）：一次可多选，合并记一条 care 流水；
# 另可由人员自由填写「其他操作」(custom, 最多 60 字)，与预设动作一起记入流水。
# 空笼只能用预设的洗笼 / 消毒（自定义操作不限）；含 change 时更新「最近换笼」日期。
CAGE_CARE = [
    ("bedding", "换垫料"), ("water", "换水"), ("wash", "洗笼"),
    ("disinfect", "消毒"), ("change", "换笼"),
]
CAGE_CARE_LABEL = dict(CAGE_CARE)
CAGE_CARE_EMPTY_OK = ("wash", "disinfect")
_CAGE_SEX = ("", "♂", "♀", "♂♀")
_CAGE_FIELD_LABEL = {
    "strain": "品系", "count": "只数", "sex": "性别", "model": "模型名称",
    "in_date": "入笼日期", "model_date": "造模日期", "plan": "取材计划",
    "keeper": "饲养人", "note": "备注",
}


def _seed_cages(conn) -> None:
    """按固定规格补齐笼位行（幂等）：只插缺的笼号，已有笼位内容不动。"""
    for kind, _label, cols, rows, prefix in CAGE_KINDS:
        for i in range(1, cols * rows + 1):
            code = f"{prefix}-{i:02d}"
            conn.execute(
                "INSERT OR IGNORE INTO cages(kind, code, sort, status) VALUES(?,?,?,?)",
                (kind, code, i, "empty"))


def _cage_public(row) -> dict:
    d = dict(row)
    st = d.get("status") or "empty"
    if st not in CAGE_STATUS_LABEL:
        st = "empty"
    return {
        "id": int(d["id"]),
        "kind": d.get("kind") or "rat",
        "code": d.get("code") or "",
        "strain": d.get("strain") or "",
        "count": int(d.get("count") or 0),
        "sex": d.get("sex") or "",
        "model": d.get("model") or "",
        "status": st,
        "status_label": CAGE_STATUS_LABEL[st],
        "in_date": d.get("in_date") or "",
        "model_date": d.get("model_date") or "",
        "plan": d.get("plan") or "",
        "keeper": d.get("keeper") or "",
        "last_change": d.get("last_change") or "",
        "note": d.get("note") or "",
        "sort": int(d.get("sort") or 0),
        "updated_at": d.get("updated_at") or "",
        "updated_by": d.get("updated_by") or "",
    }


def _cage_summary(cages: list) -> dict:
    out = {"total": 0, "used": 0, "animals": 0, "wait": 0, "empty": 0}
    for c in cages:
        kind = c["kind"]
        if kind not in out:
            out[kind] = {"total": 0, "used": 0, "animals": 0, "wait": 0, "empty": 0}
        for bucket in (out, out[kind]):
            bucket["total"] += 1
            if c["status"] == "empty":
                bucket["empty"] += 1
            else:
                bucket["used"] += 1
                bucket["animals"] += int(c["count"] or 0)
                if c["status"] == "wait":
                    bucket["wait"] += 1
    return out


def list_cages() -> list:
    """全部笼位（按 大鼠→小鼠、笼号顺序）。一次返回，前端直接铺满整页。"""
    order = " ".join(f"WHEN '{k}' THEN {i}" for i, (k, *_r) in enumerate(CAGE_KINDS))
    with tx() as conn:
        rows = conn.execute(
            f"SELECT * FROM cages ORDER BY CASE kind {order} ELSE 99 END, sort, id"
        ).fetchall()
    return [_cage_public(r) for r in rows]


def _cage_log(conn, cage_id: int, action: str, note: str, user=None) -> None:
    user = user or {}
    conn.execute(
        "INSERT INTO cage_logs(cage_id, action, note, user_id, user_name, created_at) "
        "VALUES(?,?,?,?,?,?)",
        (int(cage_id), action, str(note or "")[:300], int(user.get("id") or 0),
         person_label(user) if (user and user.get("username")) else "", _now()))


def _cage_text(payload: dict, key: str, cur: dict, maxlen: int) -> str:
    if key not in payload:
        return cur.get(key) or ""
    v = str(payload.get(key) or "").strip()
    if len(v) > maxlen:
        raise ValueError(f"{_CAGE_FIELD_LABEL.get(key, key)}太长了（最多 {maxlen} 字）")
    return v


def _cage_count(payload: dict, cur: dict) -> int:
    if "count" not in payload:
        return int(cur.get("count") or 0)
    raw = payload.get("count")
    if raw is None or str(raw).strip() == "":
        return 0
    try:
        n = int(str(raw).strip())
    except (TypeError, ValueError):
        raise ValueError("只数必须是整数")
    if n < 0:
        raise ValueError("只数不能是负数")
    if n > 999:
        raise ValueError("只数过大（最多 999）")
    return n


def save_cage(cid: int, payload: dict, user=None) -> dict:
    """保存笼位信息（新增 / 编辑 / 清空都走这里）。

    自动记流水：
      · 空笼 → 在养：入笼
      · 其它字段变化：编辑信息（note 里写明改了哪些项）
    清空（非空 → 空笼）时把品系 / 只数 / 模型 / 日期 / 计划 / 饲养人 一并清掉，
    只留备注（没填则清空），并且**连同该笼位的全部饲养与操作记录一起删除**。
    """
    payload = payload or {}
    with tx() as conn:
        row = conn.execute("SELECT * FROM cages WHERE id=?", (int(cid),)).fetchone()
        if not row:
            raise LookupError("笼位不存在")
        cur = _cage_public(row)
        status = str(payload.get("status") if "status" in payload else cur["status"]).strip()
        if status not in CAGE_STATUS_LABEL:
            raise ValueError("笼位状态不合法")
        new = {
            "strain": _cage_text(payload, "strain", cur, 40),
            "count": _cage_count(payload, cur),
            "sex": _cage_text(payload, "sex", cur, 4),
            "model": _cage_text(payload, "model", cur, 120),
            "in_date": _cage_text(payload, "in_date", cur, 40),
            "model_date": _cage_text(payload, "model_date", cur, 40),
            "plan": _cage_text(payload, "plan", cur, 60),
            "keeper": _cage_text(payload, "keeper", cur, 40),
            "note": _cage_text(payload, "note", cur, 300),
        }
        if new["sex"] not in _CAGE_SEX:
            raise ValueError("性别只能是 ♂ / ♀ / ♂♀")
        if status == "empty":
            # 清空：内容全部归零，备注保留用户本次填的（没填就清掉）
            for k in ("strain", "model", "in_date", "model_date", "plan", "keeper"):
                new[k] = ""
            new["count"] = 0
            new["sex"] = ""
            if "note" not in payload:
                new["note"] = ""
            new["status"] = "empty"
            last_change = ""
        else:
            new["status"] = status
            if not new["strain"]:
                raise ValueError("请填写品系 / 品类")
            if new["count"] <= 0:
                raise ValueError("非空笼位的只数需大于 0")
            last_change = cur["last_change"]
            if cur["status"] == "empty" and not last_change:
                last_change = datetime.now().strftime("%Y-%m-%d")

        changed = [k for k in _CAGE_FIELD_LABEL if new[k] != cur[k]]
        status_changed = new["status"] != cur["status"]
        if not changed and not status_changed:
            return cur

        if cur["status"] == "empty" and new["status"] != "empty":
            action = "in"
            note = f"入笼：{new['strain']} ×{new['count']} 只"
            if new["model"]:
                note += f"，{new['model']}"
        elif cur["status"] != "empty" and new["status"] == "empty":
            # 清空笼位：连同全部饲养与操作记录一起清掉，不留「清空笼位」流水
            action = None
            note = ""
        else:
            action = "edit"
            parts = [_CAGE_FIELD_LABEL[k] for k in changed if k != "note"]
            if status_changed:
                parts.append(f"状态 {cur['status_label']} → {CAGE_STATUS_LABEL[new['status']]}")
            note = "修改：" + "、".join(parts) if parts else "修改备注"

        conn.execute(
            "UPDATE cages SET strain=?, count=?, sex=?, model=?, status=?, in_date=?, "
            "model_date=?, plan=?, keeper=?, last_change=?, note=?, updated_at=?, updated_by=? "
            "WHERE id=?",
            (new["strain"], new["count"], new["sex"], new["model"], new["status"],
             new["in_date"], new["model_date"], new["plan"], new["keeper"], last_change,
             new["note"], _now(), person_label(user) if (user and user.get("username")) else "",
             int(cid)))
        if action is None:
            conn.execute("DELETE FROM cage_logs WHERE cage_id=?", (int(cid),))
        else:
            _cage_log(conn, cid, action, note, user)
        fresh = conn.execute("SELECT * FROM cages WHERE id=?", (int(cid),)).fetchone()
    return _cage_public(fresh)


def change_cage(cid: int, payload: dict, user=None) -> dict:
    """换笼登记：只把 last_change 记为今天，并追加一条「换笼」流水。"""
    payload = payload or {}
    note = str(payload.get("note") or "").strip()
    if len(note) > 200:
        raise ValueError("备注太长了（最多 200 字）")
    with tx() as conn:
        row = conn.execute("SELECT * FROM cages WHERE id=?", (int(cid),)).fetchone()
        if not row:
            raise LookupError("笼位不存在")
        cur = _cage_public(row)
        if cur["status"] == "empty":
            raise ValueError("空笼位不需要换笼")
        today = datetime.now().strftime("%Y-%m-%d")
        conn.execute(
            "UPDATE cages SET last_change=?, updated_at=?, updated_by=? WHERE id=?",
            (today, _now(), person_label(user) if (user and user.get("username")) else "", int(cid)))
        _cage_log(conn, cid, "change", note or "更换垫料与饮水，笼具消毒", user)
        fresh = conn.execute("SELECT * FROM cages WHERE id=?", (int(cid),)).fetchone()
    return _cage_public(fresh)


def take_cage(cid: int, payload: dict, user=None) -> dict:
    """取材登记：可选择本次取材数量（payload.count，缺省=全部）。

    · 未取完（count < 当前只数）：只扣减只数，品系/模型/状态/饲养人等全部保留，
      笼位继续显示剩余只数；记录「取材 N 只，剩余 M 只」。
    · 全部取完：清空笼位回到空笼，备注记为「已取材，待消杀」。
    """
    payload = payload or {}
    note = str(payload.get("note") or "").strip()
    if len(note) > 200:
        raise ValueError("备注太长了（最多 200 字）")
    with tx() as conn:
        row = conn.execute("SELECT * FROM cages WHERE id=?", (int(cid),)).fetchone()
        if not row:
            raise LookupError("笼位不存在")
        cur = _cage_public(row)
        if cur["status"] == "empty":
            raise ValueError("空笼位没有动物可取材")
        total = int(cur["count"] or 0)
        if total <= 0:
            raise ValueError("当前笼位只数为 0，无法取材")
        raw = payload.get("count", None)
        if raw is None or str(raw).strip() == "":
            take_n = total
        else:
            try:
                take_n = int(str(raw).strip())
            except (TypeError, ValueError):
                raise ValueError("取材数量必须是整数")
            if take_n < 1:
                raise ValueError("取材数量至少为 1")
            if take_n > total:
                raise ValueError(f"取材数量不能超过当前只数（{total} 只）")
        remaining = total - take_n
        summary = f"{cur['strain']} ×{total} 只"
        if cur["model"]:
            summary += f" · {cur['model']}"
        updater = person_label(user) if (user and user.get("username")) else ""
        if remaining <= 0:
            log_note = "取材完成：" + summary + (f"；{note}" if note else "")
            conn.execute(
                "UPDATE cages SET strain='', count=0, sex='', model='', status='empty', "
                "in_date='', model_date='', plan='', keeper='', last_change='', "
                "note='已取材，待消杀', updated_at=?, updated_by=? WHERE id=?",
                (_now(), updater, int(cid)))
        else:
            log_note = f"取材 {take_n} 只，剩余 {remaining} 只：{summary}" + (f"；{note}" if note else "")
            conn.execute(
                "UPDATE cages SET count=?, updated_at=?, updated_by=? WHERE id=?",
                (remaining, _now(), updater, int(cid)))
        _cage_log(conn, cid, "take", log_note, user)
        fresh = conn.execute("SELECT * FROM cages WHERE id=?", (int(cid),)).fetchone()
    return _cage_public(fresh)


def care_cage(cid: int, payload: dict, user=None) -> dict:
    """操作登记：预设动作（换垫料 / 换水 / 洗笼 / 消毒 / 换笼）可多选 + 人员自定义操作，
    合并写一条 action='care'（标签「操作登记」）的流水。

    · 至少要有一个预设动作或自定义操作（custom）；只有备注不算登记。
    · 空笼位不能用预设的换垫料 / 换水 / 换笼；自定义操作不限。
    · 选了「换笼」时把 last_change 记为今天（空笼不允许选换笼）。
    · 所有动作都不改变笼位状态 / 动物信息。
    """
    payload = payload or {}
    raw = payload.get("items")
    if raw is None:
        raw = []
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, list):
        raise ValueError("操作列表不合法")
    unknown = [str(x) for x in raw if str(x) not in CAGE_CARE_LABEL]
    if unknown:
        raise ValueError("不支持的操作：" + "、".join(unknown))
    picked = {str(x) for x in raw}
    items = [k for k, _lbl in CAGE_CARE if k in picked]
    custom = str(payload.get("custom") or "").strip()
    if len(custom) > 60:
        raise ValueError("自定义操作太长了（最多 60 字）")
    if not items and not custom:
        raise ValueError("请至少选择一个或填写一个操作")
    note = str(payload.get("note") or "").strip()
    if len(note) > 200:
        raise ValueError("备注太长了（最多 200 字）")
    with tx() as conn:
        row = conn.execute("SELECT * FROM cages WHERE id=?", (int(cid),)).fetchone()
        if not row:
            raise LookupError("笼位不存在")
        cur = _cage_public(row)
        if cur["status"] == "empty":
            bad = [CAGE_CARE_LABEL[k] for k in items if k not in CAGE_CARE_EMPTY_OK]
            if bad:
                raise ValueError("空笼位不能登记：" + "、".join(bad))
        today = datetime.now().strftime("%Y-%m-%d")
        last_change = cur["last_change"]
        if "change" in picked and cur["status"] != "empty":
            last_change = today
        conn.execute(
            "UPDATE cages SET last_change=?, updated_at=?, updated_by=? WHERE id=?",
            (last_change, _now(), person_label(user) if (user and user.get("username")) else "", int(cid)))
        parts = [CAGE_CARE_LABEL[k] for k in items]
        if custom:
            parts.append(custom)
        desc = "、".join(parts)
        _cage_log(conn, cid, "care", desc + (f"；{note}" if note else ""), user)
        fresh = conn.execute("SELECT * FROM cages WHERE id=?", (int(cid),)).fetchone()
    return _cage_public(fresh)


def _cage_log_public(row) -> dict:
    d = dict(row)
    act = d.get("action") or ""
    ts = d.get("created_at") or ""
    return {
        "id": int(d["id"]),
        "cage_id": int(d["cage_id"]),
        "action": act,
        "action_label": CAGE_ACTION_LABEL.get(act, act),
        "note": d.get("note") or "",
        "user_name": d.get("user_name") or "",
        "created_at": ts,
        "date": ts[:10],
        "time": ts[11:16] if len(ts) >= 16 else "",
    }


def list_cage_logs(cid: int) -> list:
    """某个笼位的操作流水（最新在前）。"""
    with tx() as conn:
        exists = conn.execute("SELECT 1 FROM cages WHERE id=?", (int(cid),)).fetchone()
        if not exists:
            return []
        rows = conn.execute(
            "SELECT * FROM cage_logs WHERE cage_id=? ORDER BY id DESC LIMIT 100",
            (int(cid),)).fetchall()
    return [_cage_log_public(r) for r in rows]


def update_cage_log(lid: int, payload: dict, user=None) -> dict:
    """编辑一条饲养与操作记录（只改记录本身的类型 / 内容，不动笼位当前状态）。"""
    payload = payload or {}
    with tx() as conn:
        row = conn.execute("SELECT * FROM cage_logs WHERE id=?", (int(lid),)).fetchone()
        if not row:
            raise LookupError("记录不存在")
        old = dict(row)
        action = str(payload.get("action") if "action" in payload else old.get("action")).strip()
        if action not in CAGE_ACTION_LABEL:
            raise ValueError("记录类型不合法")
        note = str(payload.get("note") if "note" in payload else (old.get("note") or "")).strip()
        if len(note) > 300:
            raise ValueError("记录内容太长了（最多 300 字）")
        conn.execute("UPDATE cage_logs SET action=?, note=? WHERE id=?",
                     (action, note, int(lid)))
        fresh = conn.execute("SELECT * FROM cage_logs WHERE id=?", (int(lid),)).fetchone()
    return _cage_log_public(fresh)


def delete_cage_log(lid: int) -> None:
    """删除一条饲养与操作记录（不动笼位当前状态）。"""
    with tx() as conn:
        row = conn.execute("SELECT id FROM cage_logs WHERE id=?", (int(lid),)).fetchone()
        if not row:
            raise LookupError("记录不存在")
        conn.execute("DELETE FROM cage_logs WHERE id=?", (int(lid),))
