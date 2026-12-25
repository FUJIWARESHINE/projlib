# -*- coding: utf-8 -*-
"""HTTP 服务：静态资源 + REST API + 多用户鉴权。"""
from __future__ import annotations

import base64
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import zipfile
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlparse

import auth
import backup
import db
import export_excel
import importer

MIME = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".ico": "image/x-icon",
    ".json": "application/json; charset=utf-8",
}

# 无需登录即可访问的接口
PUBLIC_ROUTES = {
    ("GET", "/api/auth/status"),
    ("POST", "/api/auth/register"),
    ("POST", "/api/auth/login"),
}

# 仅管理员可访问的接口（⚠️ 实际鉴权走下面的 ADMIN_KEY_SET；这份是按前缀的旧清单，
#   只作参考保留，新增管理员接口记得两边都补）
ADMIN_ROUTES = {
    ("GET", "/api/users"),
    ("POST", "/api/users"),
    ("PUT", "/api/users"),
    ("DELETE", "/api/users"),
    ("POST", "/api/projects"),
    ("PUT", "/api/projects"),
    ("DELETE", "/api/projects"),
    ("POST", "/api/projects/delete"),
    ("POST", "/api/projects/clear"),
    ("POST", "/api/import/preview"),
    ("POST", "/api/import/run"),
    ("POST", "/api/import/path"),
    ("POST", "/api/system/pick-file"),
    ("GET", "/api/export/all"),
}


def resource_path(rel: str) -> str:
    base = getattr(sys, "_MEIPASS", None)
    if base:
        return os.path.join(base, rel)
    return os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), rel)


def find_free_port(start: int = 8775, tries: int = 60) -> int:
    for port in range(start, start + tries):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                s.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    raise RuntimeError("未找到可用端口")


IS_WINDOWS = os.name == "nt"


def open_path(path: str, select: bool = False) -> bool:
    """在服务端打开文件 / 目录。仅在 Windows 桌面模式下有效，
    容器（Linux 无桌面）下返回 False，由前端改用下载方式。"""
    if not IS_WINDOWS:
        return False
    path = os.path.abspath(path)
    try:
        if select:
            subprocess.Popen(["explorer", "/select,", path])
        else:
            os.startfile(path)
        return True
    except Exception:  # noqa: BLE001
        return False


def ok(data=None, **extra):
    payload = {"ok": True, "data": data}
    payload.update(extra)
    return payload


def fail(msg: str, code: int = 400, **extra):
    payload = {"ok": False, "error": msg}
    payload.update(extra)
    return payload, code


def api_logout(_q, _b):
    return ok(True)


# ------------------------------------------------------------------ 工具
def _split_codes(text: str) -> list:
    """把粘贴的编号文本切成有序去重列表：支持换行/逗号/空格/分号分隔。"""
    parts = re.split(r"[\s,，;；、|]+", str(text or ""))
    seen, out = set(), []
    for p in parts:
        p = p.strip()
        if not p:
            continue
        if p in seen:
            continue
        seen.add(p)
        out.append(p)
    return out


def _prefix_fail(codes):
    """编号缺字母前缀（如把 A539 填成 539）时的统一 400 响应。

    前端弹窗会先拦一道，这里是服务端兜底 —— 绕过页面直接 POST 也拦得住。
    返回 None 表示全部合格。响应里带 codes 字段，前端可直接列出问题编号。
    """
    bad = db.codes_without_prefix(codes)
    if not bad:
        return None
    shown = "、".join(bad[:8]) + ("…" if len(bad) > 8 else "")
    return fail(f"请添加项目编号前缀（{shown}）", 400, codes=bad)


# ------------------------------------------------------------ 消息中心（通知）
# 触发规则见 db.py 里「消息中心 / 站内通知」一节。日志式写库，失败只记日志，
# 绝不影响主流程（新增项目 / 改状态必须照常成功）。
def _safe_notify(fn, *args, **kw):
    try:
        return fn(*args, **kw)
    except Exception as exc:  # noqa: BLE001
        print(f"[notify] 通知写入失败：{exc}", file=sys.stderr, flush=True)
        return 0


# 新增项目时「不弹流光横幅」的类型。目前只有库存：
# 库存体量大、经常整批入库，每来一条就弹横幅会把页面刷满，所以只在消息中心留未读。
# 其余类型（真实 / 加急 / 返修 / **C端**）一律宽幅通知：消息中心 + 登录后弹流光横幅。
# ★ 2026-12-03：C端项目（consumer）按用户要求与加急同等待遇 ——
#    新增加急项目会弹窗提醒各平台，新增 C端项目同样要弹，别只默默进消息中心。
NO_POPUP_TYPES = {"stock"}


def _project_added_popup(ptype: str) -> bool:
    """新增 / 导入某类型的项目时，是否要弹流光横幅（库存除外）。"""
    return str(ptype or "") not in NO_POPUP_TYPES


def _live_platforms(row: dict) -> list:
    """项目里「真的要动手」的平台（细胞 / 分子 / 病理 / 动物 顺序）。

    ★ 2026-12-03 用户要求：平台状态为 "/"（未设计）的，**不弹窗通知该平台**。
      · "/"   → 未设计，这个平台不用做 → 不进通知受众；
      · ""    → 已设计未完成（要做）→ 通知；
      · "✅"  → 已完成（当次入库也算这条线的活儿）→ 通知；
      · "❌"  → 未完成 → 通知。
    返回空列表 = 四个平台全是 "/"，这次入库没有任何平台需要做。
    """
    return [key for key, _label in db.PLATFORMS
            if str((row or {}).get(key) or "").strip() not in (db.ST_NONE, "／")]


def _notify_project_added(ptype: str, code: str, name: str, created_by: int = 0,
                          row: dict | None = None) -> int:
    """新增项目 → 通知普通账户。

    · 库存：只进消息中心，不弹横幅、不限平台（谁都能在消息中心看到）；
    · 真实 / 加急 / 返修 / C端：弹「流光横幅」，且**只发给状态不是 "/" 的平台** ——
      某个平台这次不用做（"/"），就不去打扰那个平台的实验员；
    · 四个平台全是 "/"：没有平台要做，不弹横幅，只在消息中心留一条未读。
    """
    label = db.TYPE_NAME.get(ptype, ptype)
    live = _live_platforms(row or {})
    if _project_added_popup(ptype) and live:
        popup, target = True, ",".join(live)
    else:
        popup, target = False, ""
    return db.add_notification(
        db.NOTIF_PROJECT_IN, db.ROLE_USER,
        f"{code} 项目已入库，请查看",
        f"{label}｜{name}" if name else label,
        ptype=ptype, code=code, popup=popup, created_by=created_by,
        target_platform=target)


def _notify_import_created(created_items: list, created_by: int = 0) -> int:
    """导入产生的新项目 → 按类型汇总成一条通知（避免一次几十条刷屏）。

    单个编号时文案就是「A539 项目已入库，请查看」；多个时变成
    「加急项目已入库 5 个，请查看」，编号清单放正文。
    受众平台 = 该类型这批新项目里「状态不是 "/"」的平台的并集；
    一个都没有（全是 "/"）就不弹横幅，只留消息中心未读。
    """
    if not created_items:
        return 0
    by_type = {}
    for it in created_items:
        by_type.setdefault(it.get("ptype") or "", []).append(it)
    rows = []
    for ptype, items in by_type.items():
        label = db.TYPE_NAME.get(ptype, ptype)
        codes = [str(it.get("code") or "") for it in items if it.get("code")]
        if len(codes) == 1:
            title = f"{codes[0]} 项目已入库，请查看"
        else:
            title = f"{label}已入库 {len(items)} 个，请查看"
        body = "、".join(codes[:15]) + ("…" if len(codes) > 15 else "")
        live = set()
        for it in items:
            live.update(_live_platforms(it))
        live = [key for key, _label in db.PLATFORMS if key in live]
        popup = _project_added_popup(ptype) and bool(live)
        rows.append({
            "category": db.NOTIF_PROJECT_IN, "target_role": db.ROLE_USER,
            "title": title, "body": body, "ptype": ptype,
            "code": codes[0] if len(codes) == 1 else "",
            # 库存只进消息中心；其余类型弹横幅，且只弹给状态不是 "/" 的平台
            "popup": popup,
            "target_platform": ",".join(live) if popup else "",
            "created_by": created_by,
        })
    return db.add_notifications_bulk(rows)


def _notify_after_import(result: dict, ctx) -> None:
    """导入完成后按「新增项目」广播入库通知。

    明细（created_items）从响应里摘掉，避免 /api/import/run 的返回体过大。
    """
    items = result.pop("created_items", None) or []
    if not items:
        return
    created_by = int(((ctx or {}).get("user") or {}).get("id") or 0)
    _safe_notify(_notify_import_created, items, created_by)


def _audit_content_changed(before: dict, after: dict) -> bool:
    """项目是否发生了**需要重新审核**的变更。

    ★ 只认「平台完成情况」：cell / mol / path / animal 四列的值。
      改发送日期、改项目名、改报价/备注/孙徐审核标记 一律**不算**变更，
      不会再把已经审核完的项目重新拉回待审核。
      （2026-10-22 用户反馈：项目已结项、审核也完成了，只改了个发送日期就又开
      了一轮审核；口径收窄为「只有动平台完成情况才重审」。）
    ★ 另外把「项目身份」（类型 ptype / 编号 code）也算变更 —— 换类型、改编号
      等于换了一个项目，旧审核单本来就会作废，新编号下需要重新走一遍审核。
    ★ 不看 updated_at —— 前端编辑弹窗「原样保存」也会写 updated_at，
      拿它判断会天天重开审核。
    """
    if not before or not after:
        return False
    if (str(before.get("ptype") or "") != str(after.get("ptype") or "")
            or str(before.get("code") or "").strip().upper()
            != str(after.get("code") or "").strip().upper()):
        return True
    for key, _label in db.PLATFORMS:
        if str(before.get(key) or "").strip() != str(after.get(key) or "").strip():
            return True
    return False


def _notify_status_change(before: dict, after: dict, user: dict):
    """项目平台状态写入后的收尾（项目库列表内联点勾 / 编辑弹窗共用）。

    返回值：项目**刚刚变成「已完成」**、需要问打勾人「要不要提交审核」时，
    返回一份 ask_submit 信息（见下方 ③），否则 None。

    ① 单个平台完成（非 ✅ → ✅）：**不发任何通知**。
       以前每勾一个平台就给管理员推一条「XX 平台已完成」，四个平台就是四条，
       消息中心被刷屏。
    ② 结项 / 复核：写入后项目处于「已完成」状态，且**平台完成情况确实变了**，才建单。
       · 首次结项（未完成 → 完成）→ 建一条 **draft（待提交审核）** 单；
       · 已复核（audited，等管理员复审）/ 已复审（done）之后又改了平台完成情况
         （cell/mol/path/animal 任一列）→ 重置回 draft，重新确认提交；
       · 只改发送日期 / 项目名 / 报价 / 备注 / 孙徐审核标记 → **不算变更，不重开审核**；
         原样保存、已经是 pending 或 draft → 同样不动，避免重复刷单。
       **与操作者角色无关**：管理员替实验员把最后一个平台勾完，一样要问一遍。
    ③ 2026-11-06 起「不再自动审核」：建单只落 draft，**一条通知都不发**。
       最后一个打勾的人拿到 ask_submit 后由前端弹窗问「项目已完成，是否提交审核通知」，
       点了确定才走 api_submit_audit（draft → pending，这时审核员才收到提醒）。
       没人提交的话，项目就停在「待提交审核」——不进任何人的待办、不发任何通知，
       列表里带「待提交审核」标记，随时可以补提交（见 api_submit_audit）。
    """
    if after is None:
        return None
    before = before or {}
    pid = int(after.get("id") or 0)
    code = after.get("code") or ""
    name = after.get("name") or ""
    ptype = after.get("ptype") or ""
    type_label = db.TYPE_NAME.get(ptype, ptype)

    # ② 结项 / 复核：只认「写入后已完成」+「内容确实变过」
    st_before = db.project_status(before)
    st_after = db.project_status(after)
    if not st_after["completed"]:
        # 复核不通过 / 取消勾选 → 项目退出完成态，撤掉它的审核单（含待提交），
        # 否则审核员会看到一个还没做完的项目挂在「待审核」里
        if st_before["completed"]:
            _safe_notify(db.void_audit,
                         before.get("ptype") or ptype, before.get("code") or code)
        return None
    if st_before["completed"] and not _audit_content_changed(before, after):
        return None
    cur = db.get_audit_by(ptype, code)
    if cur and cur.get("status") in (db.AUDIT_DRAFT, db.AUDIT_PENDING):
        # 已经在待提交 / 待审核里，别重复建单（也不会重复刷弹窗）
        return None
    reopened = bool(cur)             # 有历史单（已审核过）→ 这一轮是复核

    # ③ 只落一张「待提交审核」的单子：不发通知、不进待办
    audit = _safe_notify(db.upsert_audit, ptype, code, pid, name, db.AUDIT_DRAFT)
    if not isinstance(audit, dict) or not audit.get("id"):
        return None
    return {
        "audit_id": int(audit["id"]),
        "ptype": ptype,
        "type_label": type_label,
        "code": code,
        "name": name,
        "project_id": pid,
        "reopened": bool(reopened),
        "done_labels": "、".join(db.PLATFORM_LABEL.get(k, k) for k in st_after["done"]),
    }


def _notify_audit_submitted(audit: dict, user: dict) -> None:
    """打勾人点了「提交审核通知」→ 这时才发通知（2026-11-06 调整）。

    收件人分工：
      · 审核通知（audit_request）→ **只发审核员**，弹横幅、未审核完成前一直算未读；
        全站还没配审核员时兜底发给管理员，否则这条单子没人能处理。
      · 项目结项告知（project_done）→ **只发管理员**一条，纯告知、不弹横幅：
        写「已提交审核，等待 XX 复核」，让他知道进展；他的待办仍是复核完后的「复审」。
    """
    uid = int((user or {}).get("id") or 0)
    ptype = audit.get("ptype") or ""
    code = audit.get("code") or ""
    pid = int(audit.get("project_id") or 0)
    type_label = audit.get("type_label") or db.TYPE_NAME.get(ptype, ptype)
    body = f"{type_label}｜{audit.get('name') or ''}"
    if audit.get("done_labels"):
        body += f"｜完成平台：{audit['done_labels']}"

    _safe_notify(db.add_notification,
                 db.NOTIF_PROJECT_DONE, db.ROLE_ADMIN,
                 f"{code}项目已提交审核，等待复核", body,
                 ptype=ptype, code=code, project_id=pid, created_by=uid)

    audit_title = f"{code}项目已结项，请审核"
    audit_body = body + "｜复核无误后在消息中心点「审核完成」"
    if not db.has_auditor():
        # 兜底发给管理员：标题标明原因，免得管理员以为「审核」也该他做
        audit_title = f"{code}项目已结项，请审核（暂无审核员）"
    if db.has_auditor():
        _safe_notify(db.add_notification,
                     db.NOTIF_AUDIT_REQUEST, db.ROLE_AUDITOR, audit_title, audit_body,
                     ptype=ptype, code=code, project_id=pid, popup=True,
                     created_by=uid)
    else:
        _safe_notify(db.add_notification,
                     db.NOTIF_AUDIT_REQUEST, db.ROLE_ADMIN, audit_title, audit_body,
                     ptype=ptype, code=code, project_id=pid, popup=True,
                     created_by=uid)


def _can_submit_audit(user) -> bool:
    """谁能把「待提交审核」的单子提交出去：

    管理员、开了审核权限的账号（可以先自己核对再提交），
    以及任一可填报平台（细胞/分子/病理/动物）的实验员 —— 运营 / 设计只读，不能提交。
    """
    user = user or {}
    if not user:
        return False
    if auth.is_admin(user) or user.get("can_audit"):
        return True
    return any(auth.can_edit_platform(user, k) for k, _label in db.PLATFORMS)


def _submit_audit(aid: int, user: dict):
    """draft → pending，并发出「请审核」通知。返回审核单；状态不对返回 None。"""
    audit = _safe_notify(db.submit_audit, int(aid or 0))
    if not isinstance(audit, dict) or not audit.get("id"):
        return None
    _notify_audit_submitted(audit, user)
    return audit


def api_audits(query, _b, ctx=None):
    """结项审核清单。仅「有审核权限的普通账户」与管理员可看。

    ?status=pending（默认）= **待我处理**，按角色分开算：
      · 审核员 → pending（等他复核）；
      · 管理员 → audited（只等复审）；全站没有审核员时才兜底带上 pending。
      这是「待审核」统计的唯一口径，前端角标 / 待审核弹窗都取这里。
    ?status=draft = 项目已完成、但还没提交审核（只有管理员会看这段，用来提醒处理）；
      它不属于任何人的待办，所以不计入 pending。
    ?status=done / void / skipped / audited / all 查历史（只读展示用）。
    """
    user = (ctx or {}).get("user") or {}
    is_admin = auth.is_admin(user)
    if not (user.get("can_audit") or is_admin):
        return fail("没有审核权限", 403)
    status = (query.get("status", ["pending"])[0] or "pending").strip()
    if status not in ("pending", "open", "audited", "draft", "done", "void", "skipped", "all"):
        return fail("参数有误，请刷新页面后重试", 400)
    if status in ("pending", "open"):
        items = db.list_open_audits(is_admin)
    elif status == "all":
        items = db.list_audits("")
    else:
        items = db.list_audits(status)
    return ok({"items": items,
               "pending": db.count_audits("pending"),
               "audited": db.count_audits("audited"),
               "open": db.count_audits("open"),
               # 已完成、但打勾人还没点「提交审核通知」的单子（没人待办，只是让人看得见）
               "draft": db.count_audits("draft"),
               "can_audit": bool(user.get("can_audit")),
               "is_admin": is_admin,
               # 还没配审核员时，前端的待审核清单会说明「由管理员处理」
               "no_auditor": not db.has_auditor(),
               "can_submit": _can_submit_audit(user)})


def api_submit_audit(_q, _b, aid, ctx=None):
    """把「待提交审核」的单子正式提交 —— 审核员**到这一步才**收到审核通知。

    2026-11-06 起不再「勾完最后一个平台就自动审核」：
    最后一个打勾的人在弹窗里点「提交审核通知」→ 这里把 draft 置成 pending，
    同时给审核员发「请审核」横幅、给管理员发一条「已提交审核」的纯告知。
    重复提交（已 pending / 已复审）返回 409，不会重复通知。
    """
    user = (ctx or {}).get("user") or {}
    if not _can_submit_audit(user):
        return fail("没有提交审核的权限", 403)
    cur = db.get_audit(aid)
    if not cur:
        return fail("该审核记录不存在", 404)
    if cur.get("status") != db.AUDIT_DRAFT:
        return fail(f"该项目{cur.get('status_name') or '已提交'}，无需重复提交", 409, audit=cur)
    audit = _submit_audit(aid, user)
    if not audit:
        return fail("提交失败，请刷新后重试", 409, audit=db.get_audit(aid))
    return ok({"audit": audit})


def api_skip_audit(_q, _b, aid, ctx=None):
    """打勾人选「不提交」：draft → skipped，不发通知、不再提示。

    与「稍后通知」的区别：稍后通知只是把单子留在「待提交审核」等以后再点，
    不提交则是明确放弃这一轮审核，列表里也不会再出现「待提交审核」标记。
    """
    user = (ctx or {}).get("user") or {}
    if not _can_submit_audit(user):
        return fail("没有提交审核的权限", 403)
    cur = db.get_audit(aid)
    if not cur:
        return fail("该审核记录不存在", 404)
    if cur.get("status") != db.AUDIT_DRAFT:
        return fail(f"该项目{cur.get('status_name') or '已处理'}，无需再操作", 409, audit=cur)
    skipped = db.skip_audit(aid)
    if not skipped:
        return fail("操作失败，请刷新后重试", 409, audit=db.get_audit(aid))
    return ok({"audit": skipped})


def api_audit_done(_q, _b, aid, ctx=None):
    """复核完成。审核员 → 置 audited 并通知管理员「请复审」；管理员自己看 → 直接 done。

    ★ 只有 pending 能点。audited 说明已经复核过了，等的是管理员复审，
      再点「审核完成」没有任何意义（也免得同一个人既审核又复审、把单子刷成 done）。
    """
    user = (ctx or {}).get("user") or {}
    is_admin = auth.is_admin(user)
    if not (user.get("can_audit") or is_admin):
        return fail("没有审核权限", 403)
    cur = db.get_audit(aid)
    if not cur:
        return fail("该审核记录不存在", 404)
    if cur.get("status") != db.AUDIT_PENDING:
        return fail(f"该项目{cur.get('status_name') or '已处理'}，无需再复核", 409, audit=cur)
    done = db.complete_audit(aid, user, final=is_admin)
    if not done:
        return fail("该项目已经审核过了", 409, audit=db.get_audit(aid))
    # 通知文案里的人名一律取账号**姓名**（db.person_label；账号没填姓名则写成「账号 xxx」）
    who = db.person_label(user)
    # 事已办完 —— 把「我」那条「请审核」提醒收掉，别再挂在未读里、也别再弹横幅
    _safe_notify(db.mark_notif_read_for_project,
                 int(user.get("id") or 0), db.NOTIF_AUDIT_REQUEST,
                 done["ptype"], done["code"])
    if is_admin:
        # 管理员本来就有复审权，一步到位，不给自己再发一条「请复审」
        return ok({"audit": done, "auditor": who, "final": True})
    _safe_notify(db.add_notification,
                 db.NOTIF_AUDIT_DONE, db.ROLE_ADMIN,
                 f"{done['code']}项目 {who}已审核完成，请复审",
                 f"{done['type_label']}｜{done['name']}",
                 ptype=done["ptype"], code=done["code"],
                 project_id=done["project_id"], created_by=int(user.get("id") or 0))
    return ok({"audit": done, "auditor": who, "final": False})


def api_audit_confirm(_q, _b, aid, ctx=None):
    """管理员复审通过：audited → done，并把「我」那条「请复审」提醒收掉。

    复审是两段式的第二段 —— 以前缺这一段，所以「请复审」只是句空话：
    审核员点完「审核完成」，待审核统计立刻归 0，项目也再没出现在任何待办里。
    """
    user = (ctx or {}).get("user") or {}
    if not auth.is_admin(user):
        return fail("只有管理员可以复审", 403)
    cur = db.get_audit(aid)
    if not cur:
        return fail("该审核记录不存在", 404)
    if cur.get("status") != db.AUDIT_AUDITED:
        return fail(f"该项目{cur.get('status_name') or '不在待复审状态'}，无需再复审",
                    409, audit=cur)
    done = db.confirm_audit(aid, user)
    if not done:
        return fail("该项目已经复审过了", 409, audit=db.get_audit(aid))
    who = db.person_label(user)
    _safe_notify(db.mark_notif_read_for_project,
                 int(user.get("id") or 0), db.NOTIF_AUDIT_DONE,
                 done["ptype"], done["code"])
    return ok({"audit": done, "confirmer": who})


def api_notifications(query, _b, ctx=None):
    """当前用户的消息中心数据：列表 + 未读数 + 待弹横幅。

    ?unread=1 只取未读；?limit=N 限制条数。popups 恒为「未读且 popup=1」。
    受众按角色取：管理员只看管理员消息；普通账户看全员消息；
    有审核权限的普通账户再多看一份「结项待审核」。
    ⚠️ 全服通告还要再按**平台**收窄：只有「不限平台」或明确包含自己岗位的通告才可见，
    所以 roles 之外必须把当前用户的 platform 一起传下去。
    """
    user = (ctx or {}).get("user") or {}
    uid = int(user.get("id") or 0)
    plat = str(user.get("platform") or "")
    roles = db.roles_for(user)
    try:
        limit = int(query.get("limit", ["200"])[0] or 200)
    except (TypeError, ValueError):
        limit = 200
    only_unread = query.get("unread", [""])[0] in ("1", "true", "yes")
    items = db.list_notifications(uid, roles, limit=max(1, min(limit, 500)),
                                  unread_only=only_unread, platform=plat)
    can_audit = bool(user.get("can_audit"))
    return ok({
        "items": items,
        # ★ 角标：审核员「待审核」的提醒恒算未读（只有点「审核完成」才消）
        "unread": db.notif_unread_count(uid, roles, plat, can_audit=can_audit),
        "popups": db.notif_pending_popups(uid, roles, platform=plat),
        "roles": roles,
        "can_audit": bool(user.get("can_audit")),
        # 有审核权限 / 管理员时带上「待我处理」清单，消息中心直接列出来。
        # 审核员只列待他复核的；管理员**只列「待复审」**（review_only）——
        # 结项时他已经收到「已结项，请处理」那条通知，工作台再列一遍待审核就是两条。
        "audits": db.list_open_audits(auth.is_admin(user), limit=50, review_only=True)
                  if (user.get("can_audit") or auth.is_admin(user)) else [],
    })


def api_notifications_read(_q, body, ctx=None):
    """标记已读：{ids:[...]} 指定条目标记；{all:true} 全部标记。"""
    user = (ctx or {}).get("user") or {}
    uid = int(user.get("id") or 0)
    plat = str(user.get("platform") or "")
    roles = db.roles_for(user)
    if body.get("all"):
        db.mark_notifications_read(uid, None, roles, plat)
    else:
        ids = body.get("ids") or []
        if not isinstance(ids, list):
            return fail("操作有误，请刷新页面后重试", 400)
        db.mark_notifications_read(uid, ids, roles, plat)
    return ok({"unread": db.notif_unread_count(
        uid, roles, plat, can_audit=bool(user.get("can_audit")))})


def api_notifications_clear(_q, _b, ctx=None):
    """清空「我」的消息中心。

    通知是按受众标签广播的，「清空」只对当前用户隐藏（写 hidden=1 的已读记录），
    别的账号照常能看到自己的消息；「待我审核」工作台不受影响。
    ★ 待审核项目的「请审核」提醒清不掉 —— 项目没审核完成，红点与那条消息都必须留着。
    """
    user = (ctx or {}).get("user") or {}
    uid = int(user.get("id") or 0)
    plat = str(user.get("platform") or "")
    roles = db.roles_for(user)
    n = db.hide_notifications(uid, roles, plat)
    return ok({"cleared": n, "unread": db.notif_unread_count(
        uid, roles, plat, can_audit=bool(user.get("can_audit")))})


# ------------------------------------------------------------ 全服通告（管理员）
# 例：月末了，管理员发布「请及时填写月末统计」，选定细胞 / 分子两个平台，
# 两个平台的实验员登录后就会收到弹窗横幅，消息中心也留一条未读。
# 平台留空 = 全体成员（含运营 / 设计）；已发布通告可在此页撤回。
BROADCAST_MAX_TITLE = 60
BROADCAST_MAX_BODY = 600


def api_broadcasts(_q, _b, ctx=None):
    """管理员：已发布通告列表 + 各平台人数（发布页显示「细胞 3 人」，便于估算受众）。"""
    user = (ctx or {}).get("user") or {}
    if not auth.is_admin(user):
        return fail("需要管理员权限", 403)
    counts = db.platform_member_counts()
    platforms = [{"key": k, "label": db.SIGNUP_LABEL.get(k, k),
                  "readonly": k in db.READONLY_PLATFORMS,
                  "count": int(counts.get(k) or 0)}
                 for k in db.BROADCAST_PLATFORM_KEYS]
    return ok({"items": db.list_broadcasts(200), "platforms": platforms,
               "total": int(counts.get("__total__") or 0)})


def api_broadcast_create(_q, body, ctx=None):
    """发布全服通告：{title, body, platforms:[平台键...], popup:true}。

    platforms 为空数组 = 全体成员；popup=false 则只进消息中心、不弹横幅。
    """
    user = (ctx or {}).get("user") or {}
    if not auth.is_admin(user):
        return fail("需要管理员权限", 403)
    title = str(body.get("title") or "").strip()
    if not title:
        return fail("请填写通告标题", 400)
    if len(title) > BROADCAST_MAX_TITLE:
        return fail(f"标题最多 {BROADCAST_MAX_TITLE} 个字符", 400)
    text = str(body.get("body") or "").strip()
    if len(text) > BROADCAST_MAX_BODY:
        return fail(f"正文最多 {BROADCAST_MAX_BODY} 个字符", 400)
    platforms = body.get("platforms")
    if platforms is None:
        platforms = []
    if not isinstance(platforms, list):
        return fail("接收平台选择有误", 400)
    bad = [str(p) for p in platforms if str(p) not in db.BROADCAST_PLATFORM_KEYS]
    if bad:
        return fail("接收平台有误：" + "、".join(bad[:4]), 400)
    item = db.add_broadcast(title, text, [str(p) for p in platforms],
                            bool(body.get("popup", True)),
                            created_by=int(user.get("id") or 0))
    return ok(item)


def api_broadcast_reads(_q, _b, bid, ctx=None):
    """管理员：某条通告的已读明细（谁看过 / 谁还没看）。"""
    user = (ctx or {}).get("user") or {}
    if not auth.is_admin(user):
        return fail("需要管理员权限", 403)
    item = db.broadcast_receipts(bid)
    if not item:
        return fail("通告不存在或已被撤回", 404)
    return ok(item)


def api_broadcast_delete(_q, _b, bid, ctx=None):
    """撤回通告：从所有接收者的消息中心消失（连同已读记录一起删掉）。"""
    user = (ctx or {}).get("user") or {}
    if not auth.is_admin(user):
        return fail("需要管理员权限", 403)
    if not db.delete_broadcast(bid):
        return fail("通告不存在或已被撤回", 404)
    return ok({"id": int(bid)})


# ------------------------------------------------------------------ 业务
def api_auth_status(_q, _b):
    """无需登录：告知前端可选的注册岗位。
    ⚠️ 不回传任何账号信息（含内置管理员用户名），避免匿名泄露凭据线索。"""
    return ok({
        "setup_needed": False,
        "posts": [{"key": k, "label": v, "readonly": ro}
                  for k, v, ro in db.SIGNUP_OPTIONS],
    })


def api_auth_register(_q, body):
    """自助注册：一律普通用户（必须选岗位）。"""
    try:
        user = auth.register(
            username=body.get("username"), password=body.get("password"),
            display_name=body.get("display_name"),
            platform=(body.get("platform") or "").strip(),
        )
    except Exception as exc:  # noqa: BLE001
        return fail(str(exc))
    return ok({"user": user})


def api_auth_login(_q, body):
    try:
        user = auth.login(body.get("username"), body.get("password"))
    except Exception as exc:  # noqa: BLE001
        return fail(str(exc), 401)
    return ok({"user": user, "token": auth.create_session(user["id"])})


def api_auth_logout(ctx, _q, _b):
    return ok(True)


def api_auth_me(_q, _b, ctx=None):
    user = (ctx or {}).get("user")
    if not user:
        return fail("未登录", 401)
    return ok({"user": user})


def api_dashboard(_q, _b):
    return ok(db.dashboard())


def api_types(_q, _b):
    return ok([{"key": k, "label": v} for k, v in db.TYPES])


def api_list_projects(query, _b, ctx=None):
    """项目库分页查询。

    ★ 每行带上会计单状态（audit_status / audit_id），前端据此给「待提交审核」的行
      画标记与「提交审核」按钮 —— 打勾人关掉弹窗 / 换了个人来看，都能从这里补提交。
    """
    data = db.list_projects(
        ptype=query.get("ptype", [""])[0],
        search=query.get("search", [""])[0],
        platform=query.get("platform", [""])[0],
        status=query.get("status", [""])[0],
        page=int(query.get("page", [1])[0] or 1),
        page_size=int(query.get("page_size", [50])[0] or 50),
        order=query.get("order", ["asc"])[0] or "asc",
        sort=query.get("sort", ["code"])[0] or "code",
        group=query.get("group", ["type"])[0] or "type",
    )
    user = (ctx or {}).get("user") or {}
    amap = db.audit_map()
    for r in data.get("rows") or []:
        a = amap.get((r.get("ptype") or "", str(r.get("code") or "").upper())) or {}
        r["audit_status"] = a.get("status") or ""
        r["audit_id"] = int(a.get("id") or 0)
        # 「整项已做完」判定统一走 db.project_status 的口径（设计了 ≥1 个平台且全部 ✅），
        # 表头编号后面的「已完成」荧光标签直接用它，别再在前端另写一套规则。
        r["completed"] = db.project_status(r)["completed"]
    data["can_submit_audit"] = _can_submit_audit(user)
    return ok(data)


def api_get_project(_q, _b, pid):
    row = db.get_project(pid)
    if not row:
        return fail("项目不存在", 404)
    return ok(row)


_VALID_TYPES = {k for k, _ in db.TYPES}


def api_create_project(_q, body, ctx=None):
    """手工新增项目。

    ★ 权限不再走 ADMIN_KEY_SET：管理员，以及管理员在「用户管理」里开了
      「添加项目」开关的普通账户都能调用（见 auth.can_add_project）。
      这个开关同时包含编辑与平台状态标记（api_update_project /
      api_set_platform_status 同口径），删除 / 导入 / 导出仍只给管理员。
    """
    user = (ctx or {}).get("user") or {}
    if not auth.can_add_project(user):
        return fail("没有添加项目的权限，请联系管理员开通", 403)
    ptype = str(body.get("ptype") or "").strip()
    if ptype not in _VALID_TYPES:
        return fail("请选择项目类型", 400)
    try:
        pid = db.upsert_project(body)
    except Exception as exc:  # noqa: BLE001
        return fail(str(exc))
    # 新增项目 → 通知普通账户（真实/加急/返修/C端弹横幅，库存只进消息中心；
    # 状态为 "/" 的平台不通知，见 _notify_project_added）
    row = db.get_project(pid)
    ask = None
    if row:
        _safe_notify(_notify_project_added, row["ptype"], row["code"],
                     row.get("name") or "",
                     created_by=int(((ctx or {}).get("user") or {}).get("id") or 0),
                     row=row)
        # 手工新增时就把所有平台填成 ✅ 的：落一张「待提交审核」单，由前端弹窗问要不要提交
        ask = _notify_status_change({}, row, (ctx or {}).get("user") or {})
    return ok({"id": pid}, ask_submit=ask)


def api_update_project(_q, body, pid, ctx=None):
    """编辑项目（整行字段）。

    ★ 权限与「新增」同口径：管理员，或开了「添加项目」权限的普通账户
      （auth.can_add_project）。用户管理里的这个开关就是「项目管理权」——
      新增 + 编辑 + 标记平台状态一起给。删除仍然是管理员专属。
    """
    user = (ctx or {}).get("user") or {}
    if not auth.can_add_project(user):
        return fail("没有编辑项目的权限，请联系管理员开通", 403)
    # 归属类型可以改（项目从库存转加急等），但要挡住非法值
    ptype = str(body.get("ptype") or "").strip()
    if ptype and ptype not in _VALID_TYPES:
        return fail("请选择项目类型", 400)
    before = db.get_project(pid)
    if not before:
        return fail("项目不存在", 404)
    db.update_project(pid, body)
    # 编辑弹窗里也能改平台状态（cell/mol/path/animal）：
    # 全部勾成 ✅ 后同样只落「待提交审核」，由前端弹窗问要不要提交审核通知。
    after = db.get_project(pid)
    ask = _notify_status_change(before, after, (ctx or {}).get("user") or {})
    # 换了类型 / 编号（库存转加急、编号写错重改）：旧组若一条项目都不剩，
    # 它的审核单跟着作废，免得「待审核」里挂着一条已经改走的旧编号。
    if after and (str(before.get("ptype") or "") != str(after.get("ptype") or "")
                  or str(before.get("code") or "").strip().upper()
                  != str(after.get("code") or "").strip().upper()):
        if not db.find_by_codes(before.get("ptype") or "", [before.get("code") or ""]):
            _safe_notify(db.void_audit, before.get("ptype") or "", before.get("code") or "")
    return ok(True, ask_submit=ask)


def api_set_platform_status(_q, body, pid, ctx=None):
    """只改某个项目的**一个平台**状态（实验员日常填报用）。
    服务端强制校验：管理员全平台；开了「添加项目」权限的账户也可标记任意平台
    （管理权包含标记权）；其余普通账户只能改自己岗位的平台；运营/设计只读。
    只允许写 cell/mol/path/animal 四列，杜绝借此改其他字段。

    ★ 把最后一个平台勾成 ✅ 时**不再自动发审核通知**：
      只落一张「待提交审核」的单子，响应里带 ask_submit（含 audit_id / 编号 / 项目名），
      前端据此弹窗问「项目已完成，是否提交审核通知」；点了确定才走
      POST /api/audits/<audit_id>/submit（审核员这时才收到通知）。
    """
    user = (ctx or {}).get("user") or {}
    plat = (body.get("platform") or "").strip()
    value = body.get("value")
    value = "" if value is None else str(value).strip()
    if plat not in ("cell", "mol", "path", "animal"):
        return fail("请选择平台", 400)
    if value not in ("", "/", "✅", "❌"):
        return fail("请选择有效状态", 400)
    if not (auth.can_edit_platform(user, plat) or auth.can_add_project(user)):
        return fail("没有该平台的填报权限", 403)
    before = db.get_project(pid)
    if not before:
        return fail("项目不存在", 404)
    db.update_project(pid, {plat: value})
    # 平台状态变更 → 结项时落「待提交审核」单（普通账户与管理员都走同一条逻辑）
    ask = _notify_status_change(before, db.get_project(pid), user)
    return ok({"platform": plat, "value": value}, ask_submit=ask)


def api_delete_project(_q, _b, pid):
    db.delete_projects([pid])
    return ok(True)


def api_delete_projects(_q, body):
    n = db.delete_projects(body.get("ids") or [])
    return ok({"deleted": n})


def api_clear(_q, body):
    n = db.clear_type(body.get("ptype") or "")
    return ok({"deleted": n})


# ---------------------------------------------------------------- 导入
def api_import_preview(_q, body):
    """上传 xlsx 后先预览识别结果（不写库）。"""
    path = _save_upload(body)
    if isinstance(path, tuple):
        return path
    try:
        parsed = importer.parse_workbook(path)
    except Exception:  # noqa: BLE001
        return fail("文件解析失败，请确认是项目信息表")
    finally:
        _cleanup_upload(path)
    by_type = {k: len(v) for k, v in parsed["data"].items()}
    sample = {}
    for k, rows in parsed["data"].items():
        sample[k] = rows[:6]
    return ok({"sheets": parsed["sheets"], "by_type": by_type, "sample": sample})


def api_import_run(_q, body, ctx=None):
    path = _save_upload(body)
    if isinstance(path, tuple):
        return path
    mode = body.get("mode") or "upsert"
    label = body.get("filename") or os.path.basename(path)
    try:
        result = importer.import_workbook(path, mode=mode, source_label=label)
        # 保留一份原始文件副本，便于日后核对
        if result.get("ok"):
            keep = os.path.join(db.get_data_dir(), "导入源文件",
                                f"项目库_{datetime.now():%Y%m%d_%H%M%S}.xlsx")
            try:
                os.makedirs(os.path.dirname(keep), exist_ok=True)
                shutil.copy2(path, keep)
                result["kept"] = keep
            except Exception:  # noqa: BLE001
                pass
    except Exception:  # noqa: BLE001
        return fail("导入失败，请检查文件格式后重试")
    finally:
        _cleanup_upload(path)
    if not result.get("ok"):
        return fail(result.get("error") or "导入失败")
    _notify_after_import(result, ctx)
    return ok(result)


def api_import_path(_q, body, ctx=None):
    """直接按本机路径导入（无需上传）。"""
    path = (body.get("path") or "").strip().strip('"')
    if not path or not os.path.isfile(path):
        return fail("文件不存在：" + path)
    try:
        result = importer.import_workbook(path, mode=body.get("mode") or "upsert")
    except Exception:  # noqa: BLE001
        return fail("导入失败，请检查文件格式后重试")
    if not result.get("ok"):
        return fail(result.get("error") or "导入失败")
    _notify_after_import(result, ctx)
    return ok(result)


def _save_upload(body):
    content = body.get("content") or ""
    filename = body.get("filename") or "import.xlsx"
    if not content:
        return fail("未收到文件内容")
    # openpyxl 按扩展名判断格式，源文件名没有 .xlsx 时要补上，
    # 否则会报 "does not support  file format" 这种看不懂的错误
    fname = os.path.basename(filename)
    if not fname.lower().endswith((".xlsx", ".xlsm")):
        fname += ".xlsx"
    tmp_dir = tempfile.mkdtemp(prefix="projlib_")
    tmp_path = os.path.join(tmp_dir, fname)
    try:
        with open(tmp_path, "wb") as f:
            f.write(base64.b64decode(content.split(",")[-1]))
    except Exception:  # noqa: BLE001
        shutil.rmtree(tmp_dir, ignore_errors=True)
        return fail("保存上传文件失败，请重试")
    return tmp_path


def _cleanup_upload(path):
    try:
        shutil.rmtree(os.path.dirname(path), ignore_errors=True)
    except Exception:  # noqa: BLE001
        pass


def api_pick_file(_q, _b):
    """弹出系统文件选择框（仅 Windows 桌面模式可用）。"""
    if not IS_WINDOWS:
        return fail("当前为服务端部署，请直接上传文件")
    try:
        import tkinter as tk
        from tkinter import filedialog
        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        path = filedialog.askopenfilename(
            title="选择项目库 Excel 文件",
            filetypes=[("Excel 文件", "*.xlsx *.xlsm"), ("所有文件", "*.*")],
        )
        root.destroy()
        return ok({"path": path or ""})
    except Exception:  # noqa: BLE001
        return fail("打开文件失败，请重试")


# ---------------------------------------------------------------- 查询 / 导出

def api_export_summary(_q, body):
    """按编号导出统计表。

    支持两种入参：
      ptype + codes                —— 单一类型（兼容旧用法）
      items = {ptype: codes_text}  —— 多类型一次导出（真实/加急/库存/返修）
    导出结果统一成「真实 / 压缩包 / 返修」三大栏的统计表。
    """
    items = body.get("items")
    title = (body.get("title") or "").strip()
    rows = []
    missing = []
    if isinstance(items, dict) and items:
        for ptype, codes_text in items.items():
            if ptype not in db.TYPE_NAME:
                continue
            codes = _split_codes(codes_text)
            if not codes:
                continue
            sub = db.find_by_codes(ptype, codes)
            hit = {r["code"] for r in sub}
            rows.extend(sub)
            missing.extend([c for c in codes if c not in hit])
    else:
        ptype = (body.get("ptype") or "").strip()
        if ptype not in db.TYPE_NAME:
            return fail("请选择项目类型")
        codes = _split_codes(body.get("codes") or "")
        if not codes:
            return fail("请输入至少一个项目编号")
        rows = db.find_by_codes(ptype, codes)
        hit = {r["code"] for r in rows}
        missing = [c for c in codes if c not in hit]
    if not rows:
        return fail("没有匹配到任何项目编号：" + "、".join(missing or []))
    path = export_excel.export_summary(rows, missing=missing, title=title)
    return ok({"path": path, "name": os.path.basename(path),
               "count": len(rows), "missing": missing})


def api_export_multi(_q, body):
    """多类型一次导出（合并为一张统计表）。"""
    items = body.get("items") or {}
    title = (body.get("title") or "").strip()
    rows_by_type, missing_by_type = {}, {}
    for ptype, codes_text in items.items():
        if ptype not in db.TYPE_NAME:
            continue
        codes = _split_codes(codes_text)
        if not codes:
            continue
        rows = db.find_by_codes(ptype, codes)
        hit = {r["code"] for r in rows}
        rows_by_type[ptype] = rows
        missing_by_type[ptype] = [c for c in codes if c not in hit]
    if not any(rows_by_type.values()) and not any(missing_by_type.values()):
        return fail("请输入至少一个项目编号")
    path = export_excel.export_lookup_report(rows_by_type, missing_by_type, title=title)
    return ok({"path": path, "name": os.path.basename(path)})


def api_export_all(query, _b):
    path = export_excel.export_all(query.get("ptype", [""])[0])
    return ok({"path": path, "name": os.path.basename(path)})


# ---------------------------------------------------------------- 用户管理
def api_list_users(_q, _b):
    return ok(auth.list_users())


def api_create_user(_q, body):
    """管理员新增账号：role=admin 建管理员，否则建普通用户。"""
    role = (body.get("role") or auth.ROLE_USER).strip()
    try:
        if role == auth.ROLE_ADMIN:
            user = auth.create_admin(
                username=body.get("username"), password=body.get("password"),
                display_name=body.get("display_name"),
            )
        else:
            user = auth.register(
                username=body.get("username"), password=body.get("password"),
                display_name=body.get("display_name"),
                platform=body.get("platform") or "",
            )
            # 新建时就把权限带上：审核功能 / 添加项目（都只对普通用户有意义）
            flags = {}
            if body.get("can_audit"):
                flags["can_audit"] = True
            if body.get("can_add_project"):
                flags["can_add_project"] = True
            if flags:
                auth.update_user(user["id"], **flags)
                user = auth.get_user(user["id"])
        return ok({"user": user})
    except Exception as exc:  # noqa: BLE001
        return fail(str(exc))


def api_update_user(_q, body, uid):
    """管理员修改账号：显示名 / 角色 / 岗位 / 启用状态 / 审核权限 / 添加项目权限。"""
    try:
        if body.get("password"):
            auth.set_user_password(uid, body["password"])
        fields = {}
        if "display_name" in body:
            fields["display_name"] = body.get("display_name")
        if "role" in body:
            fields["role"] = body.get("role")
        if "platform" in body:
            # 支持多平台：传 "cell,mol" 或列表，归一化在 auth 里做
            fields["platform"] = body.get("platform") or ""
        if "active" in body:
            fields["active"] = bool(body["active"])
        if "can_audit" in body:
            fields["can_audit"] = bool(body["can_audit"])
        if "can_add_project" in body:
            fields["can_add_project"] = bool(body["can_add_project"])
        if fields:
            auth.update_user(uid, **fields)
        return ok({"user": auth.get_user(uid)})
    except Exception as exc:  # noqa: BLE001
        return fail(str(exc))


def api_delete_user(_q, _b, uid):
    try:
        auth.delete_user(uid)
        return ok(True)
    except Exception as exc:  # noqa: BLE001
        return fail(str(exc))


# ---------------------------------------------------------------- 月末项目统计
def api_months(_q, _b):
    return ok({"months": db.list_months()})


def api_create_month(_q, body, ctx):
    try:
        m = db.create_month(
            name=body.get("name"), year=body.get("year") or 0,
            month=body.get("month") or 0,
            created_by=(ctx.get("user") or {}).get("id") or 0,
        )
        return ok({"month": m})
    except Exception as exc:  # noqa: BLE001
        return fail(str(exc))


def api_delete_month(_q, _b, mid):
    db.delete_month(mid)
    return ok(True)


def api_update_month(_q, body, mid):
    """改月份名称 / 年份 / 月份。仅管理员（在 ADMIN_KEY_SET 里）。

    月份建错（把 9 月建成 10 月）时直接改回来，已填报的编号一条都不会丢。
    字段不传 = 不改。
    """
    y = body.get("year")
    mo = body.get("month")
    try:
        m = db.update_month(
            mid,
            name=body.get("name"),
            year=None if y in (None, "") else y,
            month=None if mo in (None, "") else mo,
        )
        return ok({"month": m})
    except Exception as exc:  # noqa: BLE001
        return fail(str(exc))


def api_month_detail(_q, _b, mid, ctx=None):
    detail = db.month_detail(mid)
    if not detail:
        return fail("该月份不存在", 404)
    user = (ctx or {}).get("user") or {}
    detail["can_edit_all"] = auth.is_admin(user)
    detail["my_platform"] = user.get("platform") or ""
    detail["platforms"] = [
        {**p, "can_edit": auth.can_edit_platform(user, p["key"])}
        for p in detail["platforms"]
    ]
    return ok(detail)


def api_month_add_entries(_q, body, mid, ctx):
    """填报完成编号。

    两种入参（向后兼容）：
      - 单类型：{"platform","ptype","codes"}（旧调用方 / 脚本仍在用）
      - 多类型：{"platform", "groups":[{"ptype","codes"}, ...]}
        —— 前端「一次填四类」走这条，真实/加急/库存/返修可一并提交。
    """
    user = (ctx or {}).get("user") or {}
    platform = (body.get("platform") or "").strip()
    if not auth.can_edit_platform(user, platform):
        return fail("你没有该平台板块的填写权限", 403)
    month = db.get_month(mid)
    if not month:
        return fail("该月份不存在", 404)
    if month["status"] == "locked":
        return fail("该月份已锁定，无法修改")

    # 归一化多组：groups 优先，否则退化为单类型
    groups = body.get("groups")
    if not isinstance(groups, list) or not groups:
        groups = [{"ptype": body.get("ptype"), "codes": body.get("codes")}]

    norm = []
    for g in groups:
        if not isinstance(g, dict):
            continue
        ptype = (g.get("ptype") or "").strip()
        codes = g.get("codes")
        if isinstance(codes, str):
            codes = _split_codes(codes)
        codes = [str(c).strip() for c in (codes or []) if str(c).strip()]
        if ptype and codes:
            norm.append((ptype, codes))
    if not norm:
        return fail("请至少填写一个编号", 400)

    _bad = _prefix_fail([c for _pt, cs in norm for c in cs])
    if _bad:
        return _bad          # 编号必须带字母前缀（如 A539），否则拒绝保存

    uid = user.get("id") or 0
    total_added, all_skipped, by_type = 0, [], {}
    try:
        for ptype, codes in norm:
            r = db.add_entries(mid, platform, ptype, codes, user_id=uid)
            total_added += r["added"]
            all_skipped.extend(r["skipped"])
            by_type[ptype] = r["added"]
        return ok({"added": total_added, "skipped": all_skipped, "by_type": by_type})
    except Exception as exc:  # noqa: BLE001
        return fail(str(exc))


def api_month_sync_entries(_q, body, mid, ctx):
    """整平台一次编辑填报编号（前端卡片上的「编辑编号」弹窗）。

    收 {"platform", "groups":[{"ptype","codes"|"codes文本"}, ...]}，
    语义是**整体替换**该平台当月的填报：提交里没有的旧编号会被删掉，
    所以前端必须把四类现有编号全部回填（留空 = 该类型下没有编号）。

    权限与添加编号一致：对该平台有填写权限即可（管理员 = 全部平台）。
    特意**不放进 ADMIN_KEY_SET**，否则实验员就改不了自己平台的编号了。
    """
    user = (ctx or {}).get("user") or {}
    platform = (body.get("platform") or "").strip()
    if not auth.can_edit_platform(user, platform):
        return fail("你没有该平台板块的填写权限", 403)
    month = db.get_month(mid)
    if not month:
        return fail("该月份不存在", 404)
    if month["status"] == "locked":
        return fail("该月份已锁定，无法修改")

    groups = body.get("groups")
    if not isinstance(groups, list) or not groups:
        return fail("缺少 groups 参数", 400)
    norm = []
    for g in groups:
        if not isinstance(g, dict):
            continue
        ptype = (g.get("ptype") or "").strip()
        codes = g.get("codes")
        if isinstance(codes, str):
            codes = _split_codes(codes)
        codes = [str(c).strip() for c in (codes or []) if str(c).strip()]
        if ptype:
            norm.append((ptype, codes))
    if not norm:
        return fail("请至少提交一个类型", 400)

    _bad = _prefix_fail([c for _pt, cs in norm for c in cs])
    if _bad:
        return _bad          # 编号必须带字母前缀（如 A539），否则拒绝保存

    try:
        r = db.sync_entries(mid, platform, norm, user_id=user.get("id") or 0)
        r["platform_label"] = db.PLATFORM_LABEL.get(platform, platform)
        return ok(r)
    except Exception as exc:  # noqa: BLE001
        return fail(str(exc))


def api_month_delete_entry(_q, _b, mid, eid, ctx):
    user = (ctx or {}).get("user") or {}
    with db.tx() as conn:
        row = conn.execute("SELECT * FROM month_entries WHERE id=?", (eid,)).fetchone()
    if not row:
        return fail("记录不存在", 404)
    if not auth.can_edit_platform(user, dict(row)["platform"]):
        return fail("你没有该平台板块的操作权限", 403)
    db.delete_entry(eid)
    return ok(True)


def api_month_move_entry(_q, body, mid, eid, ctx):
    """改一条填报记录的编号 / 类型 / 平台（月末统计里拖动编号、弹窗再编辑都用它）。

    只收 {platform?, ptype?, code?}，都可省（省 = 保持原值）。
    权限：对**原平台**和**目标平台**都要有填写权限（管理员全能，实验员只动得了自己的平台）。
    """
    user = (ctx or {}).get("user") or {}
    with db.tx() as conn:
        row = conn.execute("SELECT * FROM month_entries WHERE id=?", (eid,)).fetchone()
    if not row:
        return fail("记录不存在", 404)
    row = dict(row)
    if int(row["month_id"]) != int(mid):
        return fail("记录不属于该月份", 400)
    if not auth.can_edit_platform(user, row["platform"]):
        return fail("你没有该平台板块的操作权限", 403)
    month = db.get_month(mid)
    if not month:
        return fail("该月份不存在", 404)
    if month["status"] == "locked":
        return fail("该月份已锁定，无法修改")

    ptype = (body.get("ptype") or "").strip() or row["ptype"]
    platform = (body.get("platform") or "").strip() or row["platform"]
    raw_code = body.get("code")
    code = str(raw_code).strip() if raw_code is not None else ""
    if raw_code is not None and not code:
        return fail("项目编号不能为空", 400)   # 明确传了空编号 = 非法（不传才是「不改」）
    if raw_code is not None:
        _bad = _prefix_fail([code])
        if _bad:
            return _bad      # 单条改编号也要带字母前缀（拖动只改归类、不带 code，不受影响）
    if platform not in db.PLATFORM_KEYS:
        return fail("请选择平台", 400)
    if ptype not in db.TYPE_NAME:
        return fail("请选择项目类型", 400)
    if not auth.can_edit_platform(user, platform):
        return fail("你没有目标平台板块的操作权限", 403)
    try:
        r = db.update_entry(eid, platform=platform, ptype=ptype, code=code)
        if r.get("conflict"):
            tgt = r.get("target") or {}
            return fail(
                f"{db.TYPE_NAME.get(tgt.get('ptype') or ptype, ptype)} 下已经有 "
                f"{tgt.get('code') or code} 了，未修改", 409)
        r["type_label"] = db.TYPE_NAME.get(ptype, ptype)
        r["platform_label"] = db.PLATFORM_LABEL.get(platform, platform)
        return ok(r)
    except Exception as exc:  # noqa: BLE001
        return fail(str(exc))


def api_month_lock(_q, body, mid):
    try:
        db.set_month_status(mid, "locked" if body.get("locked", True) else "open")
        return ok({"month": db.get_month(mid)})
    except Exception as exc:  # noqa: BLE001
        return fail(str(exc))


def api_month_export(_q, body, mid, ctx=None):
    detail = db.month_detail(mid)
    if not detail:
        return fail("该月份不存在", 404)
    if detail["total"] == 0:
        return fail("该月份还没有任何人填写数据，无法导出")
    try:
        path = export_excel.export_month_stat(detail)
    except Exception as exc:  # noqa: BLE001
        return fail(f"导出失败：{exc}")
    db.touch_month_exported(mid)
    user = (ctx or {}).get("user") or {}
    db.save_export_record(mid, user.get("id") or 0,
                          os.path.basename(path), path)
    detail["month"] = db.get_month(mid)
    return ok({"path": path, "name": os.path.basename(path),
               "total": detail["total"], "month": detail["month"]})


def api_health(_q, _b):
    return ok({"status": "up", "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S")})


# ---------------------------------------------------------------- 系统
def api_get_settings(_q, _b):
    return ok(db.get_settings())


# ------------------------------------------------------------------ 工作日志
# 个人私有：接口对所有登录用户开放，但**数据一律按 ctx.user.id 过滤**，
# 任何人（含管理员）都无法读取、修改、删除别人的日志。
def _uid(ctx) -> int:
    return int(((ctx or {}).get("user") or {}).get("id") or 0)


def api_worklogs_list(query, _b, ctx):
    uid = _uid(ctx)
    month = query.get("month", [""])[0]
    keyword = query.get("q", [""])[0]
    items = db.list_worklogs(uid, month=month, keyword=keyword)
    return ok({
        "items": items,
        "total": len(items),
        "months": db.worklog_months(uid),
        "today": datetime.now().strftime("%Y-%m-%d"),
    })


def api_worklog_create(_q, body, ctx):
    uid = _uid(ctx)
    title = (body.get("title") or "").strip()
    content = (body.get("content") or "").strip()
    if not title and not content:
        return fail("请填写标题或内容", 400)
    lid = db.add_worklog(uid, body.get("date") or "", title, content)
    return ok({"id": lid, "log": db.get_worklog(lid, uid)})


def api_worklog_update(_q, body, lid, ctx):
    uid = _uid(ctx)
    if not db.get_worklog(lid, uid):
        return fail("日志不存在", 404)
    okk = db.update_worklog(lid, uid, body)
    return ok({"updated": okk, "log": db.get_worklog(lid, uid)})

def api_worklog_delete(_q, _b, lid, ctx):
    uid = _uid(ctx)
    if not db.delete_worklog(lid, uid):
        return fail("日志不存在", 404)
    return ok(True)


def api_worklog_summary(query, _b, ctx):
    uid = _uid(ctx)
    now = datetime.now()
    try:
        year = int(query.get("year", [now.year])[0] or now.year)
        month = int(query.get("month", [now.month])[0] or now.month)
    except (TypeError, ValueError):
        return fail("年月参数不正确", 400)
    if not (1 <= month <= 12):
        return fail("月份应在 1~12 之间", 400)
    return ok(db.worklog_summary(uid, year, month))


# ================================================================ 细胞冻存 / 抗体库
# 模型：一个盒子 = 一组 n_rows×n_cols 格位（默认 9×9＝81）；点格子看它的存取流水。
# 两类库共用同一套表（freeze_boxes.kind），写权限**分开判**：
#   细胞冻存 = 管理员 + 细胞岗；抗体库 = 管理员 + 细胞/分子/病理岗。
# 删盒子两类都只有管理员能做。
def _need_lib_write(ctx, kind="cell"):
    """写操作前的权限闸：不允许写就返回错误 payload，可写返回 None。

    口径见 auth.can_edit_lib。注意提示语别写成「只读岗位」：
    分子 / 病理 / 动物 并不是只读岗，只是没有对应库的写权限。
    """
    user = (ctx or {}).get("user") or {}
    if auth.can_edit_lib(user, kind):
        return None
    if kind == "ab":
        return fail("只有管理员和细胞 / 分子 / 病理岗位可以修改抗体库", 403)
    return fail("只有管理员和「细胞」岗位可以修改冻存记录", 403)


def _lib_meta(kind: str) -> dict:
    meta = dict(db.FREEZE_KINDS[kind])
    meta["kind"] = kind
    meta["volume"] = kind == "ab"
    meta["actions"] = [{"key": k, "label": v} for k, v in meta["actions"]]
    meta["colors"] = list(db.FREEZE_BOX_COLORS)
    return meta


def api_freeze_boxes(query, _b):
    """某类库的全部盒子。query: kind=cell|ab（缺省 cell，老前端行为不变）。"""
    try:
        kind = db.freeze_kind(query.get("kind", ["cell"])[0])
    except ValueError as exc:
        return fail(str(exc), 400)
    return ok({
        "kind": kind,
        "meta": _lib_meta(kind),
        "boxes": db.list_freeze_boxes(kind),
        "summary": db.freeze_summary(kind),
        "actions": _lib_meta(kind)["actions"],
        # 来源：细胞=人源/大鼠源…；抗体=宿主种属 Goat/Rabbit/Mouse/Rat/Human
        "sources": [{"key": k, "label": v} for k, v in db.SOURCES_BY_KIND[kind]],
        "react_species": [{"key": k, "label": v} for k, v in db.AB_REACT_SPECIES],
        "applications": [{"key": k, "label": v} for k, v in db.AB_APPLICATIONS],
        # 细胞字典：前端用它把简称映射成中文全称（抗体库没有字典，固定空表）
        "dict": db.list_freeze_dict(kind) if kind == "cell" else [],
    })


def api_freeze_create_box(_q, body, ctx):
    try:
        kind = db.freeze_kind(body.get("kind"))
    except ValueError as exc:
        return fail(str(exc), 400)
    deny = _need_lib_write(ctx, kind)
    if deny:
        return deny
    try:
        box = db.create_freeze_box(body.get("name") or "", body.get("n_rows") or 9,
                                   body.get("n_cols") or 9, body.get("tank") or "",
                                   body.get("note") or "", kind)
    except ValueError as exc:
        return fail(str(exc), 400)
    return ok({"box": box})


def api_freeze_update_box(_q, body, bid, ctx):
    kind = db.freeze_box_kind(bid)
    if not kind:
        return fail("盒子不存在", 404)
    deny = _need_lib_write(ctx, kind)
    if deny:
        return deny
    try:
        changed = db.update_freeze_box(bid, body)
    except ValueError as exc:
        return fail(str(exc), 400)
    if not changed:
        return fail("盒子不存在，或没有需要保存的改动", 404)
    return ok(True)


def api_freeze_delete_box(_q, _b, bid, ctx):
    kind = db.freeze_box_kind(bid)
    if not kind:
        return fail("盒子不存在", 404)
    deny = _need_lib_write(ctx, kind)
    if deny:
        return deny
    if not auth.is_admin((ctx or {}).get("user") or {}):
        return fail("只有管理员能删除盒子", 403)
    if not db.delete_freeze_box(bid):
        return fail("盒子不存在", 404)
    return ok(True)


def api_freeze_box_detail(_q, _b, bid):
    box = db.freeze_box_detail(bid)
    if not box:
        return fail("盒子不存在", 404)
    return ok({"box": box})


def api_freeze_events(query, _b):
    """某一格的存取流水。⚠️ parse_qs 的值是列表，必须取 [0]。"""
    try:
        bid = int(query.get("box", ["0"])[0] or 0)
        slot = int(query.get("slot", ["0"])[0] or 0)
    except (TypeError, ValueError):
        return fail("参数不正确", 400)
    if not bid or not slot:
        return fail("缺少盒子或格位编号", 400)
    return ok({"events": db.freeze_slot_events(bid, slot),
               "box_id": bid, "slot_no": slot})


def api_freeze_add_event(_q, body, ctx):
    try:
        bid = int(body.get("box_id") or 0)
    except (TypeError, ValueError):
        return fail("盒子编号不合法", 400)
    kind = db.freeze_box_kind(bid)
    if kind is None:
        return fail("盒子不存在", 404)
    deny = _need_lib_write(ctx, kind)
    if deny:
        return deny
    try:
        ev = db.add_freeze_event(body, (ctx or {}).get("user") or {})
    except ValueError as exc:
        return fail(str(exc), 400)
    return ok({"event": ev})


def api_freeze_update_event(_q, body, eid, ctx):
    """改一条存取记录。盒子/格位不允许改（挪位置就重新记一条），改完后端会重算格位状态。"""
    kind = db.freeze_event_kind(eid)
    if kind is None:
        return fail("记录不存在", 404)
    deny = _need_lib_write(ctx, kind)
    if deny:
        return deny
    try:
        ev = db.update_freeze_event(eid, body)
    except ValueError as exc:
        return fail(str(exc), 400)
    if ev is None:
        return fail("记录不存在", 404)
    return ok({"event": ev})


def api_freeze_delete_event(_q, _b, eid, ctx):
    kind = db.freeze_event_kind(eid)
    if kind is None:
        return fail("记录不存在", 404)
    deny = _need_lib_write(ctx, kind)
    if deny:
        return deny
    if not db.delete_freeze_event(eid):
        return fail("记录不存在", 404)
    return ok(True)


def api_freeze_search(query, _b):
    """按细胞名 / 抗体名搜在库格位（跨盒子）。只读接口，所有登录用户都能用。"""
    q = query.get("q", [""])[0]
    try:
        kind = db.freeze_kind(query.get("kind", ["cell"])[0])
    except ValueError as exc:
        return fail(str(exc), 400)
    items = db.search_freeze_cells(q, kind=kind)
    return ok({"items": items, "count": len(items), "keyword": q.strip(), "kind": kind})


def api_freeze_batch(_q, body, ctx):
    """批量冻存 / 复苏 / 入库 / 取用：一次给选中的多个格位写同一条记录。"""
    try:
        bid = int(body.get("box_id") or 0)
    except (TypeError, ValueError):
        return fail("盒子编号不合法", 400)
    kind = db.freeze_box_kind(bid)
    if kind is None:
        return fail("盒子不存在", 404)
    deny = _need_lib_write(ctx, kind)
    if deny:
        return deny
    try:
        res = db.add_freeze_events_batch(body, (ctx or {}).get("user") or {})
    except ValueError as exc:
        return fail(str(exc), 400)
    return ok(res)


def api_freeze_slot_props(_q, body, bid, slot, ctx):
    """修改抗体库某一格的抗体信息（写回该格全部流水并重算格位）。仅抗体库。"""
    kind = db.freeze_box_kind(bid)
    if kind is None:
        return fail("盒子不存在", 404)
    if kind != "ab":
        return fail("只有抗体库支持编辑抗体信息", 400)
    deny = _need_lib_write(ctx, kind)
    if deny:
        return deny
    try:
        db.update_ab_slot_props(bid, slot, body)
    except ValueError as exc:
        return fail(str(exc), 400)
    return ok({"box": db.freeze_box_detail(bid)})


# ================================================================ 细胞字典
# 简称（BMSC / A549…）→ 中文全称 + 来源。**只有细胞冻存有字典**（抗体库一个抗体只占一格，
# 不需要改一处同步全库）。读：所有登录用户；写：与细胞冻存库权限一致（管理员 + 细胞岗）。
# 改字典里的来源会同步写回该简称在细胞库里的全部流水（见 db._sync_dict_source）。
def api_freeze_dict(query, _b):
    """细胞字典：已登记词条 + 库里出现过的简称（含未登记的）。"""
    try:
        kind = db.freeze_kind(query.get("kind", ["cell"])[0])
    except ValueError as exc:
        return fail(str(exc), 400)
    if kind != "cell":
        return fail("抗体库不需要字典，只有细胞冻存有细胞字典", 400)
    return ok({
        "kind": kind,
        "items": db.list_freeze_dict(kind),
        "used": db.list_freeze_used_names(kind),
        "sources": [{"key": k, "label": v} for k, v in db.SOURCES_BY_KIND[kind]],
        "meta": _lib_meta(kind),
    })


def api_freeze_dict_create(_q, body, ctx):
    try:
        kind = db.freeze_kind(body.get("kind"))
    except ValueError as exc:
        return fail(str(exc), 400)
    if kind != "cell":
        return fail("抗体库不需要字典，只有细胞冻存有细胞字典", 400)
    deny = _need_lib_write(ctx, kind)
    if deny:
        return deny
    try:
        entry = db.create_freeze_dict(kind, body)
    except ValueError as exc:
        return fail(str(exc), 400)
    return ok({"entry": entry})


def api_freeze_dict_update(_q, body, did, ctx):
    kind = db.freeze_dict_kind(did)
    if kind is None:
        return fail("词条不存在", 404)
    if kind != "cell":
        return fail("抗体库不需要字典，只有细胞冻存有细胞字典", 400)
    deny = _need_lib_write(ctx, kind)
    if deny:
        return deny
    try:
        entry = db.update_freeze_dict(did, body)
    except ValueError as exc:
        return fail(str(exc), 400)
    if entry is None:
        return fail("词条不存在", 404)
    return ok({"entry": entry})


def api_freeze_dict_delete(_q, _b, did, ctx):
    kind = db.freeze_dict_kind(did)
    if kind is None:
        return fail("词条不存在", 404)
    if kind != "cell":
        return fail("抗体库不需要字典，只有细胞冻存有细胞字典", 400)
    deny = _need_lib_write(ctx, kind)
    if deny:
        return deny
    if not db.delete_freeze_dict(did):
        return fail("词条不存在", 404)
    return ok(True)


def api_update_settings(_q, body):
    return ok(db.update_settings(body))

# ================================================================ 动物笼位（2026-12-25）
# 所有登录用户可查看；只有管理员和「动物」岗位可写（auth.can_edit_cage）。
# 笼位数量固定（大鼠 5×5、小鼠 6×7），没有新增 / 删除笼位的接口。
def _need_cage_write(ctx):
    user = (ctx or {}).get("user") or {}
    if auth.can_edit_cage(user):
        return None
    return fail("只有管理员和「动物」岗位可以编辑动物笼位", 403)


def api_cages_list(_q, _b, ctx):
    user = (ctx or {}).get("user") or {}
    cages = db.list_cages()
    return ok({
        "kinds": [dict(db.CAGE_KIND_META[k]) for k, *_r in db.CAGE_KINDS],
        "statuses": [{"key": k, "label": v} for k, v in db.CAGE_STATUS],
        "cages": cages,
        "summary": db._cage_summary(cages),
        "can_edit": auth.can_edit_cage(user),
        "today": db._now()[:10],
    })


def api_cage_logs(_q, _b, cid):
    return ok({"logs": db.list_cage_logs(cid)})


def api_cage_save(_q, body, cid, ctx):
    deny = _need_cage_write(ctx)
    if deny:
        return deny
    try:
        cage = db.save_cage(cid, body or {}, (ctx or {}).get("user"))
    except LookupError as exc:
        return fail(str(exc), 404)
    except ValueError as exc:
        return fail(str(exc), 400)
    return ok({"cage": cage})


def api_cage_change(_q, body, cid, ctx):
    deny = _need_cage_write(ctx)
    if deny:
        return deny
    try:
        cage = db.change_cage(cid, body or {}, (ctx or {}).get("user"))
    except LookupError as exc:
        return fail(str(exc), 404)
    except ValueError as exc:
        return fail(str(exc), 400)
    return ok({"cage": cage})


def api_cage_take(_q, body, cid, ctx):
    deny = _need_cage_write(ctx)
    if deny:
        return deny
    try:
        cage = db.take_cage(cid, body or {}, (ctx or {}).get("user"))
    except LookupError as exc:
        return fail(str(exc), 404)
    except ValueError as exc:
        return fail(str(exc), 400)
    return ok({"cage": cage})




def api_cage_care(_q, body, cid, ctx):
    deny = _need_cage_write(ctx)
    if deny:
        return deny
    try:
        cage = db.care_cage(cid, body or {}, (ctx or {}).get("user"))
    except LookupError as exc:
        return fail(str(exc), 404)
    except ValueError as exc:
        return fail(str(exc), 400)
    return ok({"cage": cage})


def api_cage_log_update(_q, body, lid, ctx):
    deny = _need_cage_write(ctx)
    if deny:
        return deny
    try:
        log = db.update_cage_log(lid, body or {}, (ctx or {}).get("user"))
    except LookupError as exc:
        return fail(str(exc), 404)
    except ValueError as exc:
        return fail(str(exc), 400)
    return ok({"log": log})


def api_cage_log_delete(_q, body, lid, ctx):
    deny = _need_cage_write(ctx)
    if deny:
        return deny
    try:
        db.delete_cage_log(lid)
    except LookupError as exc:
        return fail(str(exc), 404)
    return ok(True)


def api_open(_q, body):
    path = body.get("path") or ""
    if not path or not os.path.exists(path):
        return fail("文件不存在：" + path)
    if not open_path(path, select=bool(body.get("select"))):
        return fail("当前环境无法直接打开文件，请使用下载")
    return ok(True)


def api_open_data_dir(_q, _b):
    if not open_path(db.get_data_dir()):
        return ok({"path": db.get_data_dir(), "no_gui": True})
    return ok({"path": db.get_data_dir()})


def api_download(query, _b):
    """下载导出的文件（容器环境下用户无法直接访问容器内路径）。"""
    path = query.get("path", [""])[0]
    if not path or not os.path.isfile(path):
        return fail("文件不存在")
    # 只允许下载导出目录内的文件，防止越权读取
    try:
        real = os.path.realpath(path)
        exp = os.path.realpath(export_excel._export_dir())
        if not real.startswith(exp):
            return fail("不允许下载该文件")
    except Exception:  # noqa: BLE001
        return fail("路径校验失败")
    with open(path, "rb") as f:
        content = f.read()
    return ("FILE", content, "application/vnd.openxmlformats-officedocument."
            "spreadsheetml.sheet", os.path.basename(path))


def api_system_info(_q, _b):
    info = db.data_info()
    return ok(info)


def api_backup(_q, _b):
    """老的「备份数据库」入口（数据维护卡片用），现在走统一备份流程：
    存到配置好的备份目录、按保留份数清理。"""
    res = backup.run_backup(backup.TAG_MANUAL)
    if not res.get("ok"):
        return fail(res.get("error") or "备份失败")
    return ok({
        "path": os.path.join(res["dir"], res["name"]).replace("\\", "/"),
        "name": res["name"],
        "size": res.get("size", 0),
        "removed": res.get("removed", []),
    })


# ---------------------------------------------------------------- 备份管理
def api_backup_config(_q, _b):
    return ok({
        "config": backup.get_config(),
        "status": backup.get_status(),
        "items": backup.list_backups(),
    })


def api_backup_config_save(_q, body):
    # 先验证目录再落库：否则用户收到「目录不可写」的错误，配置却已经存进去了，
    # 之后每次自动备份都会静默失败 —— 这种「报错但生效一半」最坑人。
    if "dir" in body:
        okd, err = backup.ensure_dir(backup.resolve_dir_value(body.get("dir")))
        if not okd:
            return fail(err)
    cfg = backup.save_config(body)
    okd, err = backup.ensure_dir(cfg["dir_effective"])
    if not okd:
        return fail(err)
    return ok({
        "config": cfg,
        "status": backup.get_status(),
        "items": backup.list_backups(),
    })


def api_backup_run(_q, _b):
    res = backup.run_backup(backup.TAG_MANUAL)
    if not res.get("ok"):
        return fail(res.get("error") or "备份失败")
    return ok({
        "name": res["name"], "dir": res["dir"],
        "size": res.get("size", 0), "removed": res.get("removed", []),
        "config": backup.get_config(),
        "status": backup.get_status(),
        "items": backup.list_backups(),
    })


def api_backup_restore(_q, body):
    res = backup.restore(body.get("name") or "")
    if not res.get("ok"):
        return fail(res.get("error") or "恢复失败")
    return ok({
        "restored": res["restored"],
        "safety_copy": res["safety_copy"],
        "config": backup.get_config(),
        "status": backup.get_status(),
        "items": backup.list_backups(),
    })


def api_backup_delete(query, _b):
    name = query.get("name", [""])[0]
    if not backup.NAME_RE.match(name or ""):
        return fail("备份文件名不合法")
    path = os.path.join(backup.get_config()["dir_effective"], name)
    if not os.path.isfile(path):
        return fail("备份文件不存在", 404)
    try:
        os.remove(path)
    except OSError as exc:
        return fail(f"删除失败：{exc}")
    return ok({
        "deleted": name,
        "config": backup.get_config(),
        "status": backup.get_status(),
        "items": backup.list_backups(),
    })


def api_backup_download(query, _b):
    name = query.get("name", [""])[0]
    if not backup.NAME_RE.match(name or ""):
        return fail("备份文件名不合法")
    path = os.path.join(backup.get_config()["dir_effective"], name)
    if not os.path.isfile(path):
        return fail("备份文件不存在", 404)
    with open(path, "rb") as f:
        content = f.read()
    return ("FILE", content, "application/x-sqlite3", name)


def api_backup_browse(query, _b):
    """服务端目录浏览（容器部署时没法弹系统文件夹选择框）。只返回目录，不读文件。"""
    raw = (query.get("path", [""])[0] or "").strip()
    cfg = backup.get_config()
    path = os.path.abspath(os.path.expanduser(raw or cfg["dir_effective"]))
    if not os.path.isdir(path):
        return fail("目录不存在：" + path)
    dirs = []
    try:
        with os.scandir(path) as it:
            for e in it:
                if e.name.startswith("."):
                    continue
                try:
                    if not e.is_dir(follow_symlinks=False):
                        continue
                except OSError:
                    continue
                dirs.append({"name": e.name, "path": e.path})
    except PermissionError:
        return fail("没有权限读取该目录")
    except OSError:
        return fail("无法读取该目录")
    dirs.sort(key=lambda d: d["name"].lower())
    parent = os.path.dirname(path)
    if parent == path:
        parent = ""
    # 展示层统一正斜杠（容器是 /data/backups，Windows 也显示成 D:/x/y）
    for d in dirs:
        d["path"] = backup.posix_path(d["path"])
    return ok({
        "path": backup.posix_path(path),
        "parent": backup.posix_path(parent),
        "dirs": dirs[:800],
        "writable": os.access(path, os.W_OK),
        # 桌面（Windows exe）模式下前端会多给一个「系统选择框」按钮
        "native": IS_WINDOWS,
        "shortcuts": [
            {"name": "默认备份目录", "path": backup.posix_path(cfg["dir_default"])},
            {"name": "数据目录", "path": backup.posix_path(db.get_data_dir())},
        ],
    })


def api_backup_pick_dir(_q, _b):
    """桌面（Windows exe）模式：弹系统「选择文件夹」。容器里走 browse。"""
    if not IS_WINDOWS:
        return fail("当前为服务端部署，请用「浏览」选择容器内目录")
    try:
        import tkinter as tk
        from tkinter import filedialog
        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        path = filedialog.askdirectory(title="选择数据库备份文件夹", mustexist=False)
        root.destroy()
        return ok({"path": path or ""})
    except Exception:  # noqa: BLE001
        return fail("打开文件夹失败，请重试")


def api_package(_q, _b):
    if not getattr(sys, "frozen", False):
        return fail("当前环境不支持该操作")
    src_db = db.get_db_path()
    if not os.path.exists(src_db):
        return fail("暂无数据，请先导入项目库")
    name = f"项目库统计程序_分发包_{datetime.now():%Y%m%d}.zip"
    path = os.path.join(db.get_app_dir(), name)
    try:
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
            z.write(sys.executable, os.path.basename(sys.executable))
            z.write(src_db, os.path.join("data", "projectlib.db"))
            z.writestr(os.path.join("data", "portable.flag"), "portable")
    except Exception as exc:  # noqa: BLE001
        return fail(f"打包失败：{exc}")
    return ok({"path": path, "name": name})


# ============================================================================
# WPS 插件对接（/api/sync/*）：用 API Key 鉴权，不依赖登录态 / Cookie
#   · 插件窗格是 file:// 来源，浏览器会发 Origin: null，所以 CORS 只能用 *
#   · 只开放三件事：连通性检查、表单字典、批量新增；不给改 / 删权限
#   · 密钥存在 settings.sync_api_key，由 tools/sync_key.py 手动生成
# ============================================================================
SYNC_PREFIX = "/api/sync/"
# 密钥管理是给「设置」页用的，走正常登录鉴权，不能被 _run_sync 拦住
SYNC_ADMIN_PREFIX = "/api/sync/key"
_SYNC_PLATFORM_STATUS = {"", "/", "✅", "❌"}


def _sync_key() -> str:
    return str(db.get_settings().get("sync_api_key") or "").strip()


def _sync_platform(v) -> str:
    s = str(v or "").strip()
    return s if s in _SYNC_PLATFORM_STATUS else ""


def sync_ping_payload() -> dict:
    info = db.data_info()
    return {"ok": True, "app": "projlib",
            "project_count": int(info.get("total") or 0),
            "server_time": datetime.now().strftime("%Y-%m-%d %H:%M:%S")}


def sync_meta_payload() -> dict:
    return {"ok": True,
            "types": [{"key": k, "label": v} for k, v in db.TYPES],
            "platforms": [{"key": k, "label": v} for k, v in db.PLATFORMS],
            "status_options": ["", "/", "✅", "❌"],
            "code_hint": "项目编号必须以字母开头，例如 A539"}


def sync_create_projects(body: dict) -> dict:
    """插件批量新增项目。

    ★ 必须自己判重：db.upsert_project() 在「不带 seq 且该组已存在」时会新增一行
      （seq+1），直接循环调用会让同一编号在库里翻倍。
      这里按 (ptype, code) 先批量查一遍，已存在的标 duplicate 且不入库、不改价。
    ★ 2026-12-03：插件同步进来的项目**也算「新增项目」**，跑完同样进入库通知 ——
      复用 _notify_import_created（按类型汇总成一条），受众口径与页面新增、Excel
      导入完全一致：库存只进消息中心；平台状态为 "/" 的不通知该平台。
    """
    items = body.get("items")
    if not isinstance(items, list) or not items:
        return {"ok": False, "error": "没有要提交的项目", "_status": 400}
    if len(items) > 20:
        return {"ok": False, "error": "一次最多提交 20 条", "_status": 400}

    # 批量判重（编号忽略大小写，与库里口径一致）
    by_type: dict = {}
    for it in items:
        if isinstance(it, dict):
            by_type.setdefault(str(it.get("ptype") or "").strip(), []).append(
                str(it.get("code") or "").strip())
    existing: dict = {}
    for ptype, codes in by_type.items():
        if ptype not in _VALID_TYPES:
            continue
        for row in db.find_by_codes(ptype, [c for c in codes if c]):
            existing[(ptype, str(row["code"]).upper())] = row

    results = []
    created = duplicate = invalid = 0
    created_items = []          # 本次真正入库的（供入库通知，字段口径同 db.upsert_projects_bulk）
    for idx, it in enumerate(items):
        if not isinstance(it, dict):
            results.append({"index": idx, "status": "invalid", "error": "数据格式错误"})
            invalid += 1
            continue
        ptype = str(it.get("ptype") or "").strip()
        code = str(it.get("code") or "").strip().upper()
        if ptype not in _VALID_TYPES:
            results.append({"index": idx, "status": "invalid", "error": "请选择项目类型"})
            invalid += 1
            continue
        if not code:
            results.append({"index": idx, "status": "invalid", "error": "项目编号不能为空"})
            invalid += 1
            continue
        if not re.match(r"^[A-Za-z]", code):
            results.append({"index": idx, "status": "invalid",
                            "error": "项目编号必须以字母开头，例如 A539"})
            invalid += 1
            continue
        if (ptype, code) in existing:
            results.append({"index": idx, "status": "duplicate",
                            "id": int(existing[(ptype, code)]["id"]),
                            "error": "编号 %s 已在库中，已跳过" % code})
            duplicate += 1
            continue
        try:
            price = float(it.get("price") or 0)
        except (TypeError, ValueError):
            price = 0.0
        payload = {
            "ptype": ptype, "code": code,
            "name": str(it.get("name") or "").strip(),
            "price": price,
            "extra": str(it.get("extra") or "").strip(),
            "note": str(it.get("note") or "").strip(),
            "sales": str(it.get("sales") or "").strip(),
            "cell": _sync_platform(it.get("cell")),
            "mol": _sync_platform(it.get("mol")),
            "path": _sync_platform(it.get("path")),
            "animal": _sync_platform(it.get("animal")),
        }
        try:
            pid = db.upsert_project(payload)
        except Exception as exc:  # noqa: BLE001
            results.append({"index": idx, "status": "invalid", "error": str(exc)})
            invalid += 1
            continue
        existing[(ptype, code)] = {"id": pid, "code": code}
        results.append({"index": idx, "status": "created", "id": int(pid)})
        created += 1
        created_items.append({
            "ptype": ptype, "code": code, "name": payload["name"],
            "cell": payload["cell"], "mol": payload["mol"],
            "path": payload["path"], "animal": payload["animal"],
        })

    # 入库通知：与页面新增 / Excel 导入同一套规则（库存只进消息中心，"/" 平台不通知）
    _safe_notify(_notify_import_created, created_items, 0)

    return {"ok": True, "results": results,
            "created": created, "duplicate": duplicate, "invalid": invalid}


# ---- 同步密钥管理（登录 + 管理员，走正常鉴权，不进 _run_sync）----------------
def _new_sync_key() -> str:
    return "qsk_" + secrets.token_hex(16)


def api_sync_key_get(_q, _b):
    key = _sync_key()
    return ok({"key": key, "exists": bool(key)})


def api_sync_key_rotate(_q, _b):
    """生成 / 重新生成同步密钥。旧密钥立刻失效，插件需要重新填。"""
    key = _new_sync_key()
    db.update_settings({"sync_api_key": key})
    print("[sync] 同步密钥已重新生成", file=sys.stderr, flush=True)
    return ok({"key": key, "exists": True})


ROUTES = [
    # ---- 认证
    ("GET", re.compile(r"^/api/auth/status$"), api_auth_status),
    ("POST", re.compile(r"^/api/auth/register$"), api_auth_register),
    ("POST", re.compile(r"^/api/auth/login$"), api_auth_login),
    ("POST", re.compile(r"^/api/auth/logout$"), api_logout),
    ("GET", re.compile(r"^/api/auth/me$"), api_auth_me),
    # ---- 用户管理（仅管理员）
    ("GET", re.compile(r"^/api/users$"), api_list_users),
    ("POST", re.compile(r"^/api/users$"), api_create_user),
    ("PUT", re.compile(r"^/api/users/(\d+)$"), api_update_user),
    ("DELETE", re.compile(r"^/api/users/(\d+)$"), api_delete_user),
    # ---- 基础数据
    ("GET", re.compile(r"^/api/dashboard$"), api_dashboard),
    ("GET", re.compile(r"^/api/types$"), api_types),
    ("GET", re.compile(r"^/api/projects$"), api_list_projects),
    ("POST", re.compile(r"^/api/projects/delete$"), api_delete_projects),
    ("POST", re.compile(r"^/api/projects$"), api_create_project),
    ("PUT", re.compile(r"^/api/projects/(\d+)$"), api_update_project),
    ("PUT", re.compile(r"^/api/projects/(\d+)/status$"), api_set_platform_status),
    ("GET", re.compile(r"^/api/projects/(\d+)$"), api_get_project),
    ("DELETE", re.compile(r"^/api/projects/(\d+)$"), api_delete_project),
    ("POST", re.compile(r"^/api/projects/clear$"), api_clear),
    ("POST", re.compile(r"^/api/import/preview$"), api_import_preview),
    ("POST", re.compile(r"^/api/import/run$"), api_import_run),
    ("POST", re.compile(r"^/api/import/path$"), api_import_path),
    ("POST", re.compile(r"^/api/system/pick-file$"), api_pick_file),
    ("POST", re.compile(r"^/api/export/summary$"), api_export_summary),
    ("POST", re.compile(r"^/api/export/multi$"), api_export_multi),
    ("GET", re.compile(r"^/api/export/all$"), api_export_all),
    # ---- 月末项目统计
    ("GET", re.compile(r"^/api/months$"), api_months),
    ("POST", re.compile(r"^/api/months$"), api_create_month),
    ("GET", re.compile(r"^/api/months/(\d+)$"), api_month_detail),
    ("PUT", re.compile(r"^/api/months/(\d+)$"), api_update_month),
    ("DELETE", re.compile(r"^/api/months/(\d+)$"), api_delete_month),
    ("POST", re.compile(r"^/api/months/(\d+)/entries$"), api_month_add_entries),
    ("PUT", re.compile(r"^/api/months/(\d+)/entries$"), api_month_sync_entries),
    ("PUT", re.compile(r"^/api/months/(\d+)/entries/(\d+)$"), api_month_move_entry),
    ("DELETE", re.compile(r"^/api/months/(\d+)/entries/(\d+)$"), api_month_delete_entry),
    ("POST", re.compile(r"^/api/months/(\d+)/lock$"), api_month_lock),
    ("POST", re.compile(r"^/api/months/(\d+)/export$"), api_month_export),
    ("GET", re.compile(r"^/api/settings$"), api_get_settings),
    ("PUT", re.compile(r"^/api/settings$"), api_update_settings),
    # ---- WPS 插件同步密钥（仅管理员）
    ("GET", re.compile(r"^/api/sync/key$"), api_sync_key_get),
    ("POST", re.compile(r"^/api/sync/key/rotate$"), api_sync_key_rotate),
    # ---- 工作日志（所有登录用户可用；数据按个人隔离）
    ("GET", re.compile(r"^/api/worklogs$"), api_worklogs_list),
    ("POST", re.compile(r"^/api/worklogs$"), api_worklog_create),
    ("GET", re.compile(r"^/api/worklogs/summary$"), api_worklog_summary),
    ("PUT", re.compile(r"^/api/worklogs/(\d+)$"), api_worklog_update),
    ("DELETE", re.compile(r"^/api/worklogs/(\d+)$"), api_worklog_delete),
    # ---- 细胞冻存（所有登录用户可看；只读岗位不可写；删盒仅管理员）
    ("GET", re.compile(r"^/api/freeze/boxes$"), api_freeze_boxes),
    ("POST", re.compile(r"^/api/freeze/boxes$"), api_freeze_create_box),
    ("GET", re.compile(r"^/api/freeze/boxes/(\d+)$"), api_freeze_box_detail),
    ("PUT", re.compile(r"^/api/freeze/boxes/(\d+)$"), api_freeze_update_box),
    ("DELETE", re.compile(r"^/api/freeze/boxes/(\d+)$"), api_freeze_delete_box),
    ("GET", re.compile(r"^/api/freeze/events$"), api_freeze_events),
    ("POST", re.compile(r"^/api/freeze/events$"), api_freeze_add_event),
    ("POST", re.compile(r"^/api/freeze/events/batch$"), api_freeze_batch),
    ("PUT", re.compile(r"^/api/freeze/events/(\d+)$"), api_freeze_update_event),
    ("DELETE", re.compile(r"^/api/freeze/events/(\d+)$"), api_freeze_delete_event),
    ("PUT", re.compile(r"^/api/freeze/boxes/(\d+)/slots/(\d+)/props$"), api_freeze_slot_props),
    ("GET", re.compile(r"^/api/freeze/search$"), api_freeze_search),
    # ---- 细胞 / 抗体字典（简称 → 中文全称 + 来源）
    # ---- 动物笼位（2026-12-25）：所有登录用户可看，管理员 + 动物岗位可写
    ("GET", re.compile(r"^/api/cages$"), api_cages_list),
    ("GET", re.compile(r"^/api/cages/(\d+)/logs$"), api_cage_logs),
    ("PUT", re.compile(r"^/api/cages/(\d+)$"), api_cage_save),
    ("POST", re.compile(r"^/api/cages/(\d+)/change$"), api_cage_change),
    ("POST", re.compile(r"^/api/cages/(\d+)/take$"), api_cage_take),
    ("POST", re.compile(r"^/api/cages/(\d+)/care$"), api_cage_care),
    ("PUT", re.compile(r"^/api/cage-logs/(\d+)$"), api_cage_log_update),
    ("DELETE", re.compile(r"^/api/cage-logs/(\d+)$"), api_cage_log_delete),
    ("GET", re.compile(r"^/api/freeze/dict$"), api_freeze_dict),
    ("POST", re.compile(r"^/api/freeze/dict$"), api_freeze_dict_create),
    ("PUT", re.compile(r"^/api/freeze/dict/(\d+)$"), api_freeze_dict_update),
    ("DELETE", re.compile(r"^/api/freeze/dict/(\d+)$"), api_freeze_dict_delete),
    # ---- 消息中心（所有登录用户可用；按角色广播 + 各人各自的已读状态）
    ("GET", re.compile(r"^/api/notifications$"), api_notifications),
    ("POST", re.compile(r"^/api/notifications/read$"), api_notifications_read),
    ("POST", re.compile(r"^/api/notifications/clear$"), api_notifications_clear),
    # ---- 结项审核（三段式：提交审核 → 审核员复核 → 管理员复审）
    ("GET", re.compile(r"^/api/audits$"), api_audits),
    ("POST", re.compile(r"^/api/audits/(\d+)/submit$"), api_submit_audit),
    ("POST", re.compile(r"^/api/audits/(\d+)/skip$"), api_skip_audit),
    ("POST", re.compile(r"^/api/audits/(\d+)/done$"), api_audit_done),
    ("POST", re.compile(r"^/api/audits/(\d+)/confirm$"), api_audit_confirm),
    # ---- 全服通告（仅管理员：发布 / 查看已发布 / 撤回）
    ("GET", re.compile(r"^/api/broadcasts$"), api_broadcasts),
    ("POST", re.compile(r"^/api/broadcasts$"), api_broadcast_create),
    ("GET", re.compile(r"^/api/broadcasts/(\d+)/reads$"), api_broadcast_reads),
    ("DELETE", re.compile(r"^/api/broadcasts/(\d+)$"), api_broadcast_delete),
    ("POST", re.compile(r"^/api/system/open$"), api_open),
    ("GET", re.compile(r"^/api/system/data-dir$"), api_open_data_dir),
    ("GET", re.compile(r"^/api/system/download$"), api_download),
    ("GET", re.compile(r"^/api/download$"), api_download),
    ("GET", re.compile(r"^/api/system/info$"), api_system_info),
    ("POST", re.compile(r"^/api/system/backup$"), api_backup),
    # ---- 数据库备份（配置 / 手动 / 恢复 / 删除 / 下载 / 目录浏览）
    ("GET", re.compile(r"^/api/backup$"), api_backup_config),
    ("PUT", re.compile(r"^/api/backup$"), api_backup_config_save),
    ("POST", re.compile(r"^/api/backup/run$"), api_backup_run),
    ("POST", re.compile(r"^/api/backup/restore$"), api_backup_restore),
    ("POST", re.compile(r"^/api/backup/pick-dir$"), api_backup_pick_dir),
    ("DELETE", re.compile(r"^/api/backup/file$"), api_backup_delete),
    ("GET", re.compile(r"^/api/backup/download$"), api_backup_download),
    ("GET", re.compile(r"^/api/backup/browse$"), api_backup_browse),
    ("POST", re.compile(r"^/api/system/package$"), api_package),
    ("GET", re.compile(r"^/api/health$"), api_health),
]


# 处理函数需要拿到「当前登录用户」的接口（作为关键字参数 ctx 传入）
CTX_AWARE = {api_auth_me, api_create_month, api_month_detail,
             api_month_add_entries, api_month_sync_entries, api_month_move_entry,
             api_month_delete_entry,
             api_month_export,
             api_set_platform_status,
             api_create_project, api_update_project, api_import_run, api_import_path,
             api_notifications, api_notifications_read, api_notifications_clear,
             api_list_projects,
             api_audits, api_submit_audit, api_skip_audit, api_audit_done, api_audit_confirm,
             api_broadcasts, api_broadcast_create, api_broadcast_reads,
             api_broadcast_delete,
             api_worklogs_list, api_worklog_create, api_worklog_update,
             api_worklog_delete, api_worklog_summary,
             api_freeze_create_box, api_freeze_update_box, api_freeze_delete_box,
             api_freeze_add_event, api_freeze_update_event, api_freeze_delete_event,
             api_freeze_batch,
             api_freeze_slot_props,
             api_freeze_dict_create, api_freeze_dict_update, api_freeze_dict_delete,
             api_cages_list, api_cage_save, api_cage_change, api_cage_take, api_cage_care,
             api_cage_log_update, api_cage_log_delete}

# 启动自检：凡在 CTX_AWARE 里的处理函数，必须把 ctx 声明为关键字参数（不能占前三个位置）
# 否则 _call 会因「位置参数 + 关键字参数」冲突抛 TypeError。
def _check_ctx_signatures():
    import inspect
    for fn in CTX_AWARE:
        params = list(inspect.signature(fn).parameters.values())
        if not params or params[-1].name != "ctx":
            raise RuntimeError(
                f"{fn.__name__} 声明在 CTX_AWARE 中，但最后一个参数不是 ctx："
                f"{[p.name for p in params]}")

_check_ctx_signatures()

def _route_key(method: str, path: str) -> str:
    """把具体路径归一化成路由模板（数字段替换为 *）。"""
    parts = [p for p in path.split("/") if p]
    return "/" + "/".join("*" if p.isdigit() else p for p in parts)


def dispatch(method: str, path: str, query: dict, body: dict | None,
             session_token: str = ""):
    """返回 (payload, status) 或 None（404）。"""
    for verb, pattern, func in ROUTES:
        m = pattern.match(path)
        if not (m and verb == method):
            continue
        args = [int(x) if str(x).isdigit() else x for x in m.groups()]

        key = _route_key(method, path)
        # 1) 公开接口
        if key in PUBLIC_KEY_SET:
            ctx = {"user": auth.resolve_session(session_token)}
            return _call(func, query, body, args, ctx)
        # 2) 需要登录
        user = auth.resolve_session(session_token)
        if not user:
            return {"ok": False, "error": "请先登录"}, 401
        # 3) 管理员专属
        if (key, method) in ADMIN_KEY_SET and not auth.is_admin(user):
            return {"ok": False, "error": "需要管理员权限"}, 403
        ctx = {"user": user}
        return _call(func, query, body, args, ctx)
    return None


def _call(func, query, body, args, ctx):
    """统一调用处理函数：需要 ctx 的注入关键字参数。"""
    if func in CTX_AWARE:
        return func(query, body or {}, *args, ctx=ctx)
    return func(query, body or {}, *args) if args else func(query, body or {})


# 路由模板集合（用于鉴权判断，按 (模板, 方法) 精确匹配）
PUBLIC_KEY_SET = {"/api/auth/status", "/api/auth/register",
                  "/api/auth/login", "/api/health"}
ADMIN_KEY_SET = {
    ("/api/users", "GET"), ("/api/users", "POST"),
    ("/api/users/*", "PUT"), ("/api/users/*", "DELETE"),
    # ★ POST /api/projects（新增）、PUT /api/projects/<id>（编辑）都不在管理员集合里：
    #   普通账户只要被管理员开了「添加项目」权限也能用（含平台状态标记），
    #   鉴权在 api_create_project / api_update_project 内部按 auth.can_add_project 判断。
    #   删除 / 批量删除 / 清空 / 导入 / 导出仍是管理员专属。
    ("/api/projects/*", "DELETE"),
    ("/api/projects/delete", "POST"), ("/api/projects/clear", "POST"),
    ("/api/import/preview", "POST"), ("/api/import/run", "POST"),
    ("/api/import/path", "POST"),
    ("/api/system/pick-file", "POST"),
    ("/api/export/all", "GET"), ("/api/export/multi", "POST"),
    ("/api/system/backup", "POST"), ("/api/system/package", "POST"),
    ("/api/months", "POST"),            # 创建月份仅管理员
    ("/api/months/*", "PUT"),           # 改月份名称 / 年月（建错时修正）
    ("/api/months/*", "DELETE"),
    ("/api/months/*/lock", "POST"),
    ("/api/months/*/export", "POST"),
    # 设置 / 系统维护：与侧边栏一致，仅管理员可见可用
    ("/api/settings", "GET"), ("/api/settings", "PUT"),
    # WPS 插件同步密钥：查看 / 重置只给管理员（插件本身用 X-Api-Key，不走这里）
    ("/api/sync/key", "GET"), ("/api/sync/key/rotate", "POST"),
    ("/api/system/info", "GET"),
    ("/api/system/open", "POST"), ("/api/system/data-dir", "GET"),
    # 数据库备份：配置、手动备份、恢复、删除、下载、目录浏览，全部只给管理员
    ("/api/backup", "GET"), ("/api/backup", "PUT"),
    ("/api/backup/run", "POST"), ("/api/backup/restore", "POST"),
    ("/api/backup/pick-dir", "POST"),
    ("/api/backup/file", "DELETE"), ("/api/backup/download", "GET"),
    ("/api/backup/browse", "GET"),
    # 全服通告：发布 / 查看已发布 / 撤回，都只给管理员
    ("/api/broadcasts", "GET"), ("/api/broadcasts", "POST"),
    ("/api/broadcasts/*/reads", "GET"),
    ("/api/broadcasts/*", "DELETE"),
}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def _send(self, status: int, body: bytes, content_type: str):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache")
        for k, v in self._cors_headers():
            self.send_header(k, v)
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _cors_headers(self):
        """只对插件对接接口开放跨域。窗格是 file:// 来源（Origin: null），所以用 *；
        鉴权靠 X-Api-Key，不依赖 Cookie，因此不开 Allow-Credentials。"""
        if not str(self.path).startswith(SYNC_PREFIX):
            return []
        return [
            ("Access-Control-Allow-Origin", "*"),
            ("Access-Control-Allow-Headers", "Content-Type, X-Api-Key"),
            ("Access-Control-Allow-Methods", "GET, POST, OPTIONS"),
            ("Access-Control-Max-Age", "600"),
            ("Vary", "Origin"),
        ]

    def _json(self, status: int, payload):
        self._send(status, json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                   "application/json; charset=utf-8")

    def _read_body(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        if not length:
            return {}
        raw = self.rfile.read(length)
        try:
            return json.loads(raw.decode("utf-8"))
        except Exception:
            return {}

    def _session_token(self) -> str:
        raw = self.headers.get("Cookie") or ""
        for part in raw.split(";"):
            part = part.strip()
            if part.startswith(auth.SESSION_COOKIE + "="):
                return part[len(auth.SESSION_COOKIE) + 1:].strip()
        # 兼容 header 方式（便于脚本调用）
        return self.headers.get("X-Session-Token") or ""

    def _cookie_header(self, token: str, clear: bool = False) -> str:
        if clear:
            return (f"{auth.SESSION_COOKIE}=; Path=/; Max-Age=0; HttpOnly; SameSite=Lax")
        max_age = auth.SESSION_DAYS * 86400
        return (f"{auth.SESSION_COOKIE}={token}; Path=/; Max-Age={max_age}; "
                f"HttpOnly; SameSite=Lax")

    def _json_cookie(self, status: int, payload, token: str = "", clear: bool = False):
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-cache")
        if token or clear:
            self.send_header("Set-Cookie", self._cookie_header(token, clear))
        self.end_headers()
        try:
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _run_sync(self, method: str, path: str):
        """WPS 插件专用入口：只认 X-Api-Key，不参与登录/权限体系。"""
        body = self._read_body() if method in ("POST", "PUT") else {}
        want = _sync_key()
        if not want:
            return self._json(503, {"ok": False,
                                    "error": "服务端尚未生成同步密钥，请先运行 tools/sync_key.py"})
        got = str(self.headers.get("X-Api-Key") or "").strip()
        if not got or got != want:
            return self._json(401, {"ok": False, "error": "同步密钥无效"})
        if method == "GET" and path == SYNC_PREFIX + "ping":
            return self._json(200, sync_ping_payload())
        if method == "GET" and path == SYNC_PREFIX + "meta":
            return self._json(200, sync_meta_payload())
        if method == "POST" and path == SYNC_PREFIX + "projects":
            payload = sync_create_projects(body)
            status = int(payload.pop("_status", 200))
            return self._json(status, payload)
        return self._json(404, {"ok": False, "error": "接口不存在"})

    def _run(self, method: str):
        parsed = urlparse(self.path)
        path = unquote(parsed.path)
        if path.startswith(SYNC_PREFIX) and not path.startswith(SYNC_ADMIN_PREFIX):
            return self._run_sync(method, path)
        body = self._read_body() if method != "GET" else {}
        try:
            result = dispatch(method, path, parse_qs(parsed.query), body,
                              session_token=self._session_token())
        except Exception as exc:  # noqa: BLE001
            print(f"[500] {method} {path}：{exc}", file=sys.stderr, flush=True)
            return self._json(500, {"ok": False, "error": "服务器内部错误，请稍后重试"})
        if result is None:
            return self._json(404, {"ok": False, "error": "接口不存在"})
        # 文件下载：handler 直接返回 ("FILE", content, ctype, fname)
        if isinstance(result, tuple) and result and result[0] == "FILE":
            _, content, ctype, fname = result
            from urllib.parse import quote
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(content)))
            self.send_header(
                "Content-Disposition",
                f"attachment; filename*=UTF-8''{quote(fname)}")
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            try:
                self.wfile.write(content)
            except (BrokenPipeError, ConnectionResetError):
                pass
            return
        payload, code = result if isinstance(result, tuple) else (result, 200)
        # 登录 / 初始化：把 token 写进 Cookie，并从 body 里摘掉
        token = ""
        clear = False
        if isinstance(payload, dict) and payload.get("data") and isinstance(payload["data"], dict):
            if "token" in payload["data"]:
                token = payload["data"].pop("token") or ""
        if path.endswith("/api/auth/logout"):
            clear = True
        if token or clear:
            return self._json_cookie(code, payload, token=token, clear=clear)
        return self._json(code, payload)

    def do_OPTIONS(self):
        """WPS 插件发 JSON + 自定义头会先来一次预检。"""
        if str(self.path).startswith(SYNC_PREFIX):
            self.send_response(204)
            for k, v in self._cors_headers():
                self.send_header(k, v)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self._json(405, {"ok": False, "error": "不支持的方法"})

    def do_GET(self):
        parsed = urlparse(self.path)
        path = unquote(parsed.path)
        if path.startswith("/api/"):
            return self._run("GET")
        return self._static(path)

    def do_POST(self):
        return self._run("POST")

    def do_PUT(self):
        return self._run("PUT")

    def do_DELETE(self):
        return self._run("DELETE")

    def _static(self, path: str):
        if path in ("/", ""):
            path = "/index.html"
        rel = path.lstrip("/").replace("/", os.sep)
        full = resource_path(os.path.join("web", rel))
        if not os.path.isfile(full):
            full = resource_path(os.path.join("web", "index.html"))
        ext = os.path.splitext(full)[1].lower()
        with open(full, "rb") as f:
            content = f.read()
        self._send(200, content, MIME.get(ext, "application/octet-stream"))


def start_server(port: int | None = None, host: str = "127.0.0.1") -> tuple[ThreadingHTTPServer, int]:
    db.init_db()
    auth.ensure_builtin_admin()      # 首次启动创建内置管理员（见 auth.BUILTIN_ADMIN_*）
    backup.start_scheduler()         # 定期备份调度线程（到期才真正干活）
    # 注意：镜像不再内置任何项目库数据，新实例项目库为空，由管理员自行导入。
    port = port or find_free_port()
    httpd = ThreadingHTTPServer((host, port), Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    return httpd, port


if __name__ == "__main__":
    # 服务端模式（容器 / 验证脚本）：监听 0.0.0.0，端口取 PROJLIB_PORT。
    _port = int(os.environ.get("PROJLIB_PORT") or 8775)
    _host = os.environ.get("PROJLIB_HOST") or "0.0.0.0"
    _httpd, _port = start_server(_port, host=_host)
    print(f"PROJLIB_SERVING http://{_host}:{_port}", flush=True)
    try:
        while True:
            threading.Event().wait(3600)
    except KeyboardInterrupt:
        _httpd.shutdown()
