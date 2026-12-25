# -*- coding: utf-8 -*-
"""用户 / 会话 / 权限。

规则：
- 系统**内置一个管理员账号**（用户名/初始密码见下方 `BUILTIN_ADMIN_*` 常量，首次启动自动创建）。
  ⚠️ 该账号信息**严禁出现在任何前端页面或免登录接口响应里**。
- 自助注册**一律只能注册普通用户**（必须选岗位）。
- 管理员可以在「用户管理」里：新增/编辑管理员、重置任意账号密码、停用/删除普通用户。
- 登录后签发随机 token，存 sessions 表，浏览器用 Cookie 携带。
- 角色：admin（管理员）/ user（普通用户）。普通用户绑定一个平台岗位
  （cell/mol/path/animal 可填报；ops/design 只读）。
"""
from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import threading
from datetime import datetime, timedelta

import db

ROLE_ADMIN = "admin"
ROLE_USER = "user"
ROLE_NAME = {ROLE_ADMIN: "管理员", ROLE_USER: "普通用户"}

# 内置管理员账号（首次启动自动创建；用户可在系统内改密码/改名）
BUILTIN_ADMIN_USER = "admin"
BUILTIN_ADMIN_PASS = "123456"
BUILTIN_ADMIN_NAME = "管理员"

SESSION_DAYS = 30
SESSION_COOKIE = "projlib_sid"
_LOGIN_LOCK = threading.Lock()


# ------------------------------------------------------------------ 口令
def hash_password(password: str, salt: str = "") -> tuple[str, str]:
    salt = salt or secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"),
                             bytes.fromhex(salt), 120_000)
    return dk.hex(), salt


def verify_password(password: str, password_hash: str, salt: str) -> bool:
    calc, _ = hash_password(password, salt)
    return hmac.compare_digest(calc, password_hash or "")


# ------------------------------------------------------------------ 用户
def user_count() -> int:
    with db.tx() as conn:
        return conn.execute("SELECT COUNT(*) n FROM users").fetchone()["n"]


def admin_exists() -> bool:
    with db.tx() as conn:
        n = conn.execute("SELECT COUNT(*) n FROM users WHERE role=?",
                         (ROLE_ADMIN,)).fetchone()["n"]
    return n > 0


def ensure_builtin_admin() -> bool:
    """确保内置管理员存在（首次启动创建 admin/123456）。返回是否新建。"""
    with _LOGIN_LOCK:
        with db.tx() as conn:
            row = conn.execute("SELECT 1 FROM users WHERE username=?",
                               (BUILTIN_ADMIN_USER,)).fetchone()
            if row:
                return False
            pw_hash, salt = hash_password(BUILTIN_ADMIN_PASS)
            conn.execute(
                "INSERT INTO users(username,display_name,password_hash,salt,role,"
                "platform,created_at,last_login,active) VALUES(?,?,?,?,?,'',?,'',1)",
                (BUILTIN_ADMIN_USER, BUILTIN_ADMIN_NAME, pw_hash, salt,
                 ROLE_ADMIN, datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
            )
    return True


def register(username: str, password: str, display_name: str = "",
             platform: str = "") -> dict:
    """自助注册——**只能注册普通用户**，必须选择岗位。"""
    username = (username or "").strip()
    display_name = (display_name or "").strip() or username
    if len(username) < 3:
        raise ValueError("用户名至少 3 个字符")
    if len(password or "") < 6:
        raise ValueError("密码至少 6 位")
    # 自助注册页仍是单选，但接口层统一支持多平台（"cell,mol"）
    if not split_platforms(platform):
        raise ValueError("请选择所属岗位（细胞 / 分子 / 病理 / 动物 / 运营 / 设计）")
    platform = norm_platforms_or_raise(platform)

    pw_hash, salt = hash_password(password)
    with db.tx() as conn:
        exists = conn.execute("SELECT 1 FROM users WHERE username=?",
                              (username,)).fetchone()
        if exists:
            raise ValueError("该用户名已被注册")
        cur = conn.execute(
            "INSERT INTO users(username,display_name,password_hash,salt,role,"
            "platform,created_at,last_login,active) VALUES(?,?,?,?,?,?,?,'',1)",
            (username, display_name, pw_hash, salt, ROLE_USER, platform,
             datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
        )
        uid = cur.lastrowid
    return get_user(uid)


def create_admin(username: str, password: str, display_name: str = "") -> dict:
    """管理员创建另一个管理员账号。"""
    username = (username or "").strip()
    display_name = (display_name or "").strip() or username
    if len(username) < 3:
        raise ValueError("用户名至少 3 个字符")
    if len(password or "") < 6:
        raise ValueError("密码至少 6 位")
    pw_hash, salt = hash_password(password)
    with db.tx() as conn:
        exists = conn.execute("SELECT 1 FROM users WHERE username=?",
                              (username,)).fetchone()
        if exists:
            raise ValueError("该用户名已存在")
        cur = conn.execute(
            "INSERT INTO users(username,display_name,password_hash,salt,role,"
            "platform,created_at,last_login,active) VALUES(?,?,?,?,?,'',?,'',1)",
            (username, display_name, pw_hash, salt, ROLE_ADMIN,
             datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
        )
        uid = cur.lastrowid
    return get_user(uid)


def update_user(uid: int, display_name: str = None, platform: str = None,
                role: str = None, active: bool = None, can_audit: bool = None,
                can_add_project: bool = None) -> dict:
    """管理员修改账号信息（显示名 / 岗位 / 角色 / 启用状态 / 审核权限 / 添加项目权限）。

    can_audit（拥有审核功能）只对普通用户有意义：项目结项后由这些账号复核，
    复核完成后系统会给管理员发「某某某已审核完成，请复审」。管理员恒为 0。

    can_add_project（项目管理权）同样只对普通用户有意义：开启后能在项目库里
    新增、编辑项目，并标记各平台的完成情况（cell/mol/path/animal）；
    删除 / 批量删除 / 导入 / 导出仍是管理员专属。管理员恒为 0。
    """
    with db.tx() as conn:
        row = conn.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
        if not row:
            raise ValueError("账号不存在")
        row = dict(row)
        new_name = row["display_name"] if display_name is None else (display_name.strip() or row["username"])
        new_role = row["role"] if role is None else role
        if new_role not in (ROLE_ADMIN, ROLE_USER):
            raise ValueError("角色不合法")
        # 岗位：管理员为空；普通用户**至少一个**合法岗位（支持多平台，逗号分隔）
        if new_role == ROLE_ADMIN:
            new_plat = ""
        else:
            new_plat = row["platform"] if platform is None else norm_platforms_or_raise(platform)
            if not split_platforms(new_plat):
                raise ValueError("请至少选择一个岗位")
        new_active = row.get("active", 1) if active is None else (1 if active else 0)
        cur_audit = int(row.get("can_audit") or 0)
        new_audit = cur_audit if can_audit is None else (1 if can_audit else 0)
        cur_add = int(row.get("can_add_project") or 0)
        new_add = cur_add if can_add_project is None else (1 if can_add_project else 0)
        if new_role == ROLE_ADMIN:
            new_audit = 0                     # 管理员不需要「审核员」身份，本身就能复审
            new_add = 0                       # 管理员本来就能添加项目，不留标记
        # 不允许停用最后一个启用中的管理员
        if new_role != ROLE_ADMIN or not new_active:
            admins = conn.execute(
                "SELECT COUNT(*) n FROM users WHERE role=? AND active=1 AND id<>?",
                (ROLE_ADMIN, uid)).fetchone()["n"]
            losing = (row["role"] == ROLE_ADMIN and row.get("active", 1))
            if losing and admins == 0:
                raise ValueError("至少保留一个启用中的管理员")
        conn.execute(
            "UPDATE users SET display_name=?, platform=?, role=?, active=?, "
            "can_audit=?, can_add_project=? WHERE id=?",
            (new_name, new_plat, new_role, new_active, new_audit, new_add, uid))
    return get_user(uid)


def get_user(uid: int):
    with db.tx() as conn:
        row = conn.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
    return _public(dict(row)) if row else None


def get_user_raw(uid: int):
    with db.tx() as conn:
        row = conn.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
    return dict(row) if row else None


# ------------------------------------------------------------------ 岗位（多平台）
# 2026-12-10：一个账号可以同时在多个平台下（如「细胞 + 分子」）。
# 存储仍是 users.platform 一个 TEXT 列，改成**逗号分隔**（"cell,mol"）——
# 老库里存的单值（"cell"）天然就是合法输入，不需要迁移数据。
def split_platforms(value) -> list:
    """把 'cell,mol' / ['cell','mol'] / 'cell' / '' 统一成合法岗位列表。

    认识的岗位才会留下（顺序按输入、自动去重），非法项直接忽略 ——
    需要「非法就报错」的场景请用 norm_platforms_or_raise。
    """
    if isinstance(value, (list, tuple, set)):
        raw = list(value)
    else:
        raw = str(value or "").replace("；", ",").replace(";", ",").split(",")
    out = []
    for k in raw:
        k = str(k or "").strip()
        if k and k in db.SIGNUP_LABEL and k not in out:
            out.append(k)
    return out


def norm_platforms_or_raise(value) -> str:
    """归一化成逗号分隔字符串；出现不认识的岗位就抛错（写库前用这个）。"""
    if isinstance(value, (list, tuple, set)):
        raw = [str(x or "").strip() for x in value]
    else:
        raw = [x.strip() for x in
               str(value or "").replace("；", ",").replace(";", ",").split(",")]
    keys = [k for k in raw if k]
    bad = [k for k in keys if k not in db.SIGNUP_LABEL]
    if bad:
        raise ValueError("岗位不合法：" + "、".join(bad))
    out = []
    for k in keys:
        if k not in out:
            out.append(k)
    return ",".join(out)


def user_platforms(user) -> list:
    """当前账号拥有的岗位列表（_public 里已经算好 platforms 就直接用）。"""
    user = user or {}
    if isinstance(user.get("platforms"), list):
        return list(user["platforms"])
    return split_platforms(user.get("platform"))


def _public(row: dict) -> dict:
    plats = split_platforms(row.get("platform"))
    names = [db.SIGNUP_LABEL.get(k, k) for k in plats]
    return {
        "id": row["id"],
        "username": row["username"],
        "display_name": row.get("display_name") or row["username"],
        "role": row["role"],
        "role_name": ROLE_NAME.get(row["role"], row["role"]),
        "platform": ",".join(plats),          # 兼容老前端：逗号分隔字符串
        "platforms": plats,                    # 新前端读这个
        "platform_name": " / ".join(names),
        # 只读：所有岗位都是只读岗（运营 / 设计）才算；
        # 同时挂着「细胞 + 运营」的账号以可写为准（有一个能写的平台就不算只读）。
        "readonly": bool(plats) and all(k in db.READONLY_PLATFORMS for k in plats),
        "can_audit": bool(row.get("can_audit") or 0),
        "can_add_project": bool(row.get("can_add_project") or 0),
        "active": bool(row.get("active", 1)),
        "created_at": row.get("created_at") or "",
        "last_login": row.get("last_login") or "",
    }


def list_users() -> list:
    with db.tx() as conn:
        rows = conn.execute(
            "SELECT * FROM users ORDER BY CASE role WHEN 'admin' THEN 0 ELSE 1 END, id"
        ).fetchall()
    return [_public(dict(r)) for r in rows]


def set_user_password(uid: int, password: str) -> None:
    if len(password or "") < 6:
        raise ValueError("密码至少 6 位")
    pw_hash, salt = hash_password(password)
    with db.tx() as conn:
        conn.execute("UPDATE users SET password_hash=?, salt=? WHERE id=?",
                     (pw_hash, salt, uid))


def set_user_active(uid: int, active: bool) -> None:
    with db.tx() as conn:
        conn.execute("UPDATE users SET active=? WHERE id=?",
                     (1 if active else 0, uid))


def set_user_platform(uid: int, platform: str) -> None:
    val = norm_platforms_or_raise(platform)
    with db.tx() as conn:
        conn.execute("UPDATE users SET platform=? WHERE id=?", (val, uid))


def delete_user(uid: int) -> None:
    u = get_user_raw(uid)
    if u and u["role"] == ROLE_ADMIN:
        raise ValueError("管理员账号不可删除")
    with db.tx() as conn:
        conn.execute("DELETE FROM sessions WHERE user_id=?", (uid,))
        conn.execute("DELETE FROM users WHERE id=?", (uid,))


# ------------------------------------------------------------------ 会话
def create_session(uid: int) -> str:
    token = secrets.token_urlsafe(32)
    expires = (datetime.now() + timedelta(days=SESSION_DAYS)).strftime("%Y-%m-%d %H:%M:%S")
    with db.tx() as conn:
        conn.execute("INSERT INTO sessions(token,user_id,created_at,expires_at) "
                     "VALUES(?,?,?,?)",
                     (token, uid, datetime.now().strftime("%Y-%m-%d %H:%M:%S"), expires))
        conn.execute("UPDATE users SET last_login=? WHERE id=?",
                     (datetime.now().strftime("%Y-%m-%d %H:%M:%S"), uid))
    return token


def resolve_session(token: str):
    if not token:
        return None
    with db.tx() as conn:
        row = conn.execute(
            "SELECT u.*, s.expires_at FROM sessions s JOIN users u ON u.id=s.user_id "
            "WHERE s.token=?", (token,)).fetchone()
    if not row:
        return None
    data = dict(row)
    try:
        if datetime.strptime(data["expires_at"], "%Y-%m-%d %H:%M:%S") < datetime.now():
            destroy_session(token)
            return None
    except Exception:  # noqa: BLE001
        pass
    if not data.get("active", 1):
        return None
    return _public(data)


def destroy_session(token: str) -> None:
    if not token:
        return
    with db.tx() as conn:
        conn.execute("DELETE FROM sessions WHERE token=?", (token,))


def login(username: str, password: str) -> dict:
    username = (username or "").strip()
    with db.tx() as conn:
        row = conn.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
    if not row:
        raise ValueError("用户名或密码错误")
    row = dict(row)
    if not verify_password(password, row["password_hash"], row["salt"]):
        raise ValueError("用户名或密码错误")
    if not row.get("active", 1):
        raise ValueError("账号已被停用，请联系管理员")
    return get_user(row["id"])


# ------------------------------------------------------------------ 权限判定
def is_admin(user) -> bool:
    return bool(user) and user.get("role") == ROLE_ADMIN


def can_edit_platform(user, platform: str) -> bool:
    """该用户能否填写/修改指定平台板块的数据。

    - 管理员：可操作全部平台
    - 普通账号：**目标平台在本人岗位列表里**才行（支持一人多平台）
    - 运营 / 设计 是只读岗位，不在 cell/mol/path/animal 里，
      所以「目标平台是否属于我」这个判定天然就把它们挡住了
    """
    if not user:
        return False
    if is_admin(user):
        return True
    return str(platform or "") in user_platforms(user)


def can_add_project(user) -> bool:
    """项目管理权（用户管理里的「添加项目」开关）。

    - 管理员：恒可
    - 普通账户：仅当管理员开了这个开关
    ★ 一个开关 = 新增 + 编辑 + 标记四平台状态，三处判定同口径：
      api_create_project（POST /api/projects）、api_update_project（PUT）、
      api_set_platform_status（PUT /api/projects/<id>/status）。
      删除（DELETE / 批量删 / 清空）、导入、导出仍然是管理员专属。
    """
    if not user:
        return False
    if is_admin(user):
        return True
    return bool(user.get("can_add_project"))


def can_edit_freeze(user) -> bool:
    """细胞冻存模块的写入权限（2026-12-10 用户明确要求收窄）。

    - 管理员：可写
    - **只有「细胞」平台的账号可写**（一人多平台时，含 cell 就算）
    - 分子 / 病理 / 动物 / 运营 / 设计：只能看
    模块本身对所有登录用户可见，删除盒子另外限定为管理员（在接口层判）。
    """
    if not user:
        return False
    if is_admin(user):
        return True
    return "cell" in user_platforms(user)


# 抗体库（2026-12-14）可写的岗位：细胞 / 分子 / 病理。
# ★ 动物岗不在里面 —— 用户明确点名的是这三个（管理员恒可）。
AB_WRITE_PLATFORMS = ("cell", "mol", "path")


def can_edit_ab(user) -> bool:
    """抗体库的写入权限（与细胞冻存**不同**：细胞 / 分子 / 病理 都能写）。

    - 管理员：可写
    - 普通账号：岗位里含 cell / mol / path 任一即可
    - 动物 / 运营 / 设计：只能看（删除盒子仍限管理员）
    """
    if not user:
        return False
    if is_admin(user):
        return True
    return bool({"cell", "mol", "path"} & set(user_platforms(user)))


def can_edit_lib(user, kind: str) -> bool:
    """按库种类分派写权限（cell=细胞冻存 / ab=抗体库）。"""
    return can_edit_ab(user) if str(kind or "") == "ab" else can_edit_freeze(user)


def can_edit_cage(user) -> bool:
    """动物笼位的写入权限（2026-12-25 用户明确要求）。

    - 管理员：可编辑
    - 普通账号：岗位里含「动物」(animal) 即可（一人多平台也算）
    - 其余岗位 / 只读岗位：只能查看
    模块本身对所有登录用户可见。
    """
    if not user:
        return False
    if is_admin(user):
        return True
    return "animal" in user_platforms(user)
