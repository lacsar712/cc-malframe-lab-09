# -*- coding: utf-8 -*-
"""放行失败闭包 · 裁定主行 / 放行边 / 归档回看边 三账互斥闸。

权威读模型只有这一处：

    fight_report（裁定词主行）
        └─ rpt_no → release_sign（放行盖章边，含影子边）
        └─ chk_no → checksum_verify → arc_no → archive_expand（归档回看边）

口径（malframe-09 验收）：
1. 裁定词为失败族 → 失败锁落下，放行盖章写口整笔打回，任何正式盖章边不得入库；
2. 失败键在放行边与归档回看边都读不到任何“可放行 / 可回展”肯定位；
3. 同一 rpt_no 在三个页面的现行态必须互斥（失败锁 ↔ 可推进/已签发），
   失败徽与可放行徽禁止并写；
4. 已入库的失败挂靠边只计“影子放行”，永远不计正式；对账不一致即红；
5. 盖章用进程内键锁 + SQLite IMMEDIATE 事务 + 部分唯一索引三重防双写。
"""
from __future__ import annotations

import threading
from typing import Any

from db import connect, now_iso

# ---- 裁定词族 ----------------------------------------------------------------

# 失败词先于通过词判定：“不通过 / 未通过”里虽含“通过”，仍归失败。
FAIL_VERDICT_TOKENS = (
    "失败", "不通过", "未通过", "驳回", "拒绝", "否决", "不合格", "不达标",
    "fail", "failed", "reject", "rejected",
)
PASS_VERDICT_TOKENS = (
    "通过", "合格", "同意", "准予", "pass", "passed", "ok",
)
FAIL_REPORT_STATUS = {"失败", "坏魔数", "截断", "越界"}

# 正式（盖章生效）状态；其余 status 视为草稿/过程边。
FORMAL_STATUSES = {"已签发", "已封", "正式"}
# 未实际封印的 seal 值。
UNSEALED_SEALS = {"", "未签", "无", "none", "null", "-", "pending", "n/a"}

# 正式放行边的 SQL 判定片段（与 db.py 部分唯一索引保持同义）。
FORMAL_EDGE_SQL = (
    "(status IN ('已签发','已封','正式') "
    "OR (COALESCE(seal, '') <> '' AND lower(seal) NOT IN ('未签','无','none','null','-','pending','n/a')))"
)

LANE_FAILED = "failure_locked"
LANE_PENDING = "pending_verdict"
LANE_ADVANCE = "advanceable"
LANE_STAMPED = "stamped"


class GateHttpError(Exception):
    """闸口拒绝基类，http_core 映射为 HTTP 错误。"""

    http_status = 409
    code = "GATE_BLOCKED"

    def __init__(self, reason: str, *, code: str | None = None, key: str = "", payload: dict | None = None):
        super().__init__(reason)
        self.reason = reason
        if code:
            self.code = code
        self.key = key or ""
        self.payload = payload or {}


class GateBlockedError(GateHttpError):
    """失败裁定 / 未通过裁定撞闸：整笔打回。"""

    http_status = 409
    code = "VERDICT_BLOCKED"


class StampConflictError(GateHttpError):
    """同键重复盖章 / 并发双写被锁拦下。"""

    http_status = 409
    code = "STAMP_CONFLICT"


# ---- 并发设施 ----------------------------------------------------------------

_KEY_LOCKS: dict[str, threading.Lock] = {}
_KEY_LOCKS_GUARD = threading.Lock()
_METRICS_LOCK = threading.Lock()
_METRICS: dict[str, int] = {
    "gate_write_blocked": 0,        # 写口（create/status）被闸打回次数
    "stamp_attempts": 0,           # 盖章尝试次数
    "stamp_rejected_failed": 0,    # 其中失败闭包打回次数
    "stamp_conflicts": 0,           # 双写/重复盖章冲突次数
    "stamp_committed": 0,           # 正式盖章提交次数
}


def key_lock(key: str) -> threading.Lock:
    """同一业务键（rpt_no / rel id）的进程内串行锁。"""
    with _KEY_LOCKS_GUARD:
        lk = _KEY_LOCKS.get(key)
        if lk is None:
            lk = threading.Lock()
            _KEY_LOCKS[key] = lk
        return lk


def bump_metric(name: str, n: int = 1) -> None:
    with _METRICS_LOCK:
        _METRICS[name] = _METRICS.get(name, 0) + n


def metrics() -> dict[str, int]:
    with _METRICS_LOCK:
        return dict(_METRICS)


def reset_metrics() -> None:
    """测试/压测自检用。"""
    with _METRICS_LOCK:
        for k in _METRICS:
            _METRICS[k] = 0


# ---- 裁定判定（纯函数，三页共用同一口径） ---------------------------------------

def _norm(v: Any) -> str:
    return str(v or "").strip().lower()


def verdict_is_failed(verdict: Any = "", status: Any = "") -> bool:
    v = _norm(verdict)
    if any(tok in v for tok in FAIL_VERDICT_TOKENS):
        return True
    if str(status or "").strip() in FAIL_REPORT_STATUS:
        return True
    return False


def verdict_is_passed(verdict: Any = "", status: Any = "") -> bool:
    if verdict_is_failed(verdict, status):
        return False
    v = _norm(verdict)
    if any(tok in v for tok in PASS_VERDICT_TOKENS):
        return True
    if str(status or "").strip() in {"已完成", "正式", "已签发"}:
        return True
    return False


def verdict_state(verdict: Any = "", status: Any = "") -> str:
    """三态互斥：失败 / 通过 / 待裁定。"""
    if verdict_is_failed(verdict, status):
        return "失败"
    if verdict_is_passed(verdict, status):
        return "通过"
    return "待裁定"


def is_formal_release(row: dict[str, Any] | None) -> bool:
    if not row:
        return False
    if str(row.get("status") or "").strip() in FORMAL_STATUSES:
        return True
    seal = str(row.get("seal") or "").strip()
    return bool(seal) and seal.lower() not in UNSEALED_SEALS


def reject_reason(report: dict[str, Any] | None, rpt_no: str) -> str:
    """统一的“放行拒因”文案（API 与界面同文）。"""
    if report is None:
        return (
            f"放行拒因：裁定主行不存在（rpt_no={rpt_no or '空'}），无有效裁定不得盖章放行；"
            "放行盖章入口整笔打回。"
        )
    verdict = str(report.get("verdict") or "").strip() or "空"
    status = str(report.get("status") or "").strip() or "未知"
    state = verdict_state(report.get("verdict"), report.get("status"))
    if state == "失败":
        return (
            f"放行拒因：裁定词为「{verdict}」（报告状态={status}），判定失败闭包，"
            "失败锁已落下；放行盖章入口整笔打回，失败影子放行不得当正式。"
        )
    return (
        f"放行拒因：裁定词为「{verdict}」（报告状态={status}）尚非通过态，"
        "未取得通过裁定前不得盖章放行，整笔打回。"
    )


def get_report(rpt_no: str) -> dict[str, Any] | None:
    """同一 rpt_no 取最新一条裁定主行（选定后以最新词为现行）。"""
    key = str(rpt_no or "").strip()
    if not key:
        return None
    with connect() as conn:
        row = conn.execute(
            "SELECT * FROM fight_report WHERE rpt_no=? ORDER BY id DESC LIMIT 1", (key,)
        ).fetchone()
    return dict(row) if row else None


def assert_release_allowed(rpt_no: str) -> dict[str, Any]:
    """写口总闸：只有“通过”裁定允许进入放行边写入。失败/待裁定/无主行一律打回。"""
    rpt = get_report(rpt_no)
    if rpt is None:
        raise GateBlockedError(reject_reason(None, str(rpt_no or "")),
                               code="REPORT_NOT_FOUND", key=str(rpt_no or ""))
    state = verdict_state(rpt.get("verdict"), rpt.get("status"))
    if state == "失败":
        bump_metric("gate_write_blocked")
        raise GateBlockedError(reject_reason(rpt, rpt_no),
                               code="VERDICT_FAILED", key=str(rpt_no),
                               payload={"verdict_state": "失败", "report_id": rpt.get("id")})
    if state != "通过":
        bump_metric("gate_write_blocked")
        raise GateBlockedError(reject_reason(rpt, rpt_no),
                               code="VERDICT_NOT_PASSED", key=str(rpt_no),
                               payload={"verdict_state": "待裁定", "report_id": rpt.get("id")})
    return rpt


# ---- 三账对账读模型（三个页面共用） -------------------------------------------

def _load_all() -> dict[str, list[dict[str, Any]]]:
    with connect() as conn:
        reports = [dict(r) for r in conn.execute("SELECT * FROM fight_report ORDER BY id ASC").fetchall()]
        releases = [dict(r) for r in conn.execute("SELECT * FROM release_sign ORDER BY id ASC").fetchall()]
        checksums = [dict(r) for r in conn.execute("SELECT * FROM checksum_verify ORDER BY id ASC").fetchall()]
        archives = [dict(r) for r in conn.execute("SELECT * FROM archive_expand ORDER BY id ASC").fetchall()]
    return {"reports": reports, "releases": releases, "checksums": checksums, "archives": archives}


def _archive_for_report(rpt: dict[str, Any], checksums: list[dict], archives: list[dict]) -> dict[str, Any] | None:
    chk_no = str(rpt.get("chk_no") or "")
    chk = next((c for c in reversed(checksums) if str(c.get("chk_no") or "") == chk_no), None)
    if not chk:
        return None
    arc_no = str(chk.get("arc_no") or "")
    return next((a for a in reversed(archives) if str(a.get("arc_no") or "") == arc_no), None)


def reconcile() -> dict[str, Any]:
    """构建裁定主行 ↔ 放行边 ↔ 归档回看边的权威对账结果。"""
    data = _load_all()
    reports, releases, checksums, archives = (
        data["reports"], data["releases"], data["checksums"], data["archives"],
    )

    edges_by_rpt: dict[str, list[dict]] = {}
    dangling: list[dict] = []
    for rel in releases:
        key = str(rel.get("rpt_no") or "")
        if not any(str(r.get("rpt_no") or "") == key for r in reports):
            dangling.append(rel)
        edges_by_rpt.setdefault(key, []).append(rel)

    # 同一 rpt_no 出现互相改口的裁定词（既有失败又有通过）。
    words_by_rpt: dict[str, set[str]] = {}
    for r in reports:
        words_by_rpt.setdefault(str(r.get("rpt_no") or ""), set()).add(
            verdict_state(r.get("verdict"), r.get("status"))
        )

    keys: list[dict[str, Any]] = []
    mismatches: list[dict[str, Any]] = []

    for rpt in reports:
        rpt_no = str(rpt.get("rpt_no") or "")
        state = verdict_state(rpt.get("verdict"), rpt.get("status"))
        failed = state == "失败"
        passed = state == "通过"

        edges = edges_by_rpt.get(rpt_no, [])
        edge_views: list[dict[str, Any]] = []
        formal_count = 0
        shadow_count = 0
        for rel in edges:
            formal = is_formal_release(rel)
            if formal:
                formal_count += 1
            else:
                shadow_count += 1
            edge_views.append({
                "rel_id": rel.get("id"),
                "rel_no": rel.get("rel_no"),
                "rpt_no": rpt_no,
                "signer": rel.get("signer"),
                "seal": rel.get("seal"),
                "status": rel.get("status"),
                "formal": formal,
                "shadow": not formal,
                "actor": rel.get("actor"),
                "updated_at": rel.get("updated_at"),
            })

        arc = _archive_for_report(rpt, checksums, archives)
        archive_view = None
        if arc:
            archive_view = {
                "arc_id": arc.get("id"),
                "arc_no": arc.get("arc_no"),
                "job_no": arc.get("job_no"),
                "status": arc.get("status"),
            }

        key_mismatches: list[dict[str, str]] = []
        if failed and formal_count > 0:
            for e in edge_views:
                if e["formal"]:
                    code = "FAILED_KEY_FORMAL_RELEASE"
                    msg = (f"失败裁定键 {rpt_no} 下存在正式放行边 {e['rel_no']}"
                           f"（status={e['status']}, seal={e['seal']}）：炸弹样放出仓，账实不符")
                    key_mismatches.append({"code": code, "text": msg, "ref": e["rel_no"]})
                    mismatches.append({"code": code, "key": rpt_no, "ref": e["rel_no"], "text": msg})
        if len(words_by_rpt.get(rpt_no, set())) > 1:
            msg = f"同一裁定键 {rpt_no} 出现互斥裁定词 {sorted(words_by_rpt[rpt_no])}：选定后禁止改口"
            key_mismatches.append({"code": "VERDICT_WORD_CONFLICT", "text": msg, "ref": rpt_no})
            mismatches.append({"code": "VERDICT_WORD_CONFLICT", "key": rpt_no, "ref": rpt_no, "text": msg})

        # ---- 互斥现行态（唯一 lane）----
        if failed:
            lane = LANE_FAILED
            can_stamp = False
            review_state = "失败锁定"
            replayable = False
            reason = reject_reason(rpt, rpt_no)
        elif state == "待裁定":
            lane = LANE_PENDING
            can_stamp = False
            review_state = "待裁定" if arc else "链路缺失"
            replayable = False
            reason = reject_reason(rpt, rpt_no)
        elif formal_count > 0:
            lane = LANE_STAMPED
            can_stamp = False  # 已盖章现行，不得重复点盖
            review_state = "可回展" if arc else "链路缺失"
            replayable = bool(arc)
            reason = ""
        else:
            lane = LANE_ADVANCE
            can_stamp = True
            review_state = "可回展" if arc else "链路缺失"
            replayable = bool(arc)
            reason = ""

        if arc is None and state == "通过":
            key_mismatches.append({
                "code": "ARCHIVE_EDGE_MISSING",
                "text": f"通过裁定键 {rpt_no} 缺少归档回看边（chk={rpt.get('chk_no')}）",
                "ref": rpt_no,
            })

        # 同一组许可位的所有别名必须同值，杜绝任何页面读到“失败可放行键”。
        permission = bool(passed)
        keys.append({
            "rpt_no": rpt_no,
            "rpt_id": rpt.get("id"),
            "verdict": rpt.get("verdict"),
            "report_status": rpt.get("status"),
            "verdict_state": state,
            "failed": failed,
            "passed": passed,
            "failure_lock": failed,
            "lock_reason": reason if failed else "",
            "reject_reason": reason,
            "lane": lane,
            "page_state": lane,
            # 放行许可位（互斥；失败键全部为 false）
            "release_permitted": permission,
            "releaseable": permission,
            "releasable": permission,
            "allow_release": permission,
            "stamp_allowed": can_stamp,
            "can_stamp": can_stamp,
            # 归档回看位（互斥；失败键恒 false，绝不刷成可回展假绿）
            "archive": archive_view,
            "review_state": review_state,
            "replayable": replayable,
            "can_replay": replayable,
            "review_green": replayable,
            "release_edges": edge_views,
            "release_edge_count": len(edges),
            "formal_release_count": formal_count,
            "shadow_release_count": shadow_count,
            "mismatches": key_mismatches,
            "consistent": not key_mismatches,
        })

    # 悬空放行边（rpt_no 在裁定主行中不存在）
    for rel in dangling:
        msg = f"放行边 {rel.get('rel_no')}（rpt_no={rel.get('rpt_no')}）找不到裁定主行：悬空影子放行"
        mismatches.append({"code": "DANGLING_RELEASE_EDGE", "key": str(rel.get("rpt_no") or ""),
                           "ref": rel.get("rel_no"), "text": msg})

    failed_keys = [k for k in keys if k["failed"]]
    passed_keys = [k for k in keys if k["passed"]]
    pending_keys = [k for k in keys if k["verdict_state"] == "待裁定"]
    failed_formal = sum(k["formal_release_count"] for k in failed_keys)
    stamped_keys = [k for k in keys if k["lane"] == LANE_STAMPED]
    advance_keys = [k for k in keys if k["lane"] == LANE_ADVANCE]
    shadow_total = sum(k["shadow_release_count"] for k in keys)
    replayable_keys = [k for k in keys if k["replayable"]]

    zero_ok = failed_formal == 0
    return {
        "generated_at": now_iso(),
        "keys": keys,
        "totals": {
            "verdict_keys": len(keys),
            "failed_keys": len(failed_keys),
            "passed_keys": len(passed_keys),
            "pending_keys": len(pending_keys),
            "failure_locked_keys": len(failed_keys),
            "advanceable_keys": len(advance_keys),
            "stamped_keys": len(stamped_keys),
            "release_edges": len(releases),
            "formal_release_edges": sum(k["formal_release_count"] for k in keys),
            "shadow_release_edges": shadow_total,
            "failed_key_formal_edges": failed_formal,
            "replayable_keys": len(replayable_keys),
            "archive_rows": len(archives),
            "mismatch_count": len(mismatches),
        },
        "formal_zero_increase": {
            "label": "正式零增",
            "ok": zero_ok,
            "failed_closure_formal_count": failed_formal,
            "failed_closure_formal_delta": 0,
            "note": "失败闭包内正式盖章放行恒为 0；草稿/未签影子边单列且不计正式。",
        },
        "mutual_exclusion": {
            "rule": "失败锁徽与可放行/可回展徽禁并写；同键放行边与归档回看边现行必须互斥",
            "violations": [
                {"rpt_no": k["rpt_no"], "issue": "failed_key_has_affirmative_permission"}
                for k in keys if k["failed"] and (k["releaseable"] or k["replayable"])
            ],
        },
        "reconcile_ok": len(mismatches) == 0
                       and not any(k["failed"] and (k["releaseable"] or k["replayable"]) for k in keys),
        "mismatches": mismatches,
        "metrics": metrics(),
    }


def release_board() -> dict[str, Any]:
    """放行盖章附页专用板。"""
    rec = reconcile()
    rec["view"] = "release_stamp"
    rec["stamp_routes"] = {
        "by_id": "/api/releases/{id}/stamp",
        "by_rpt": "/api/releases/stamp",
        "status": "/api/releases/{id}/status",
    }
    return rec


def reports_gate() -> dict[str, Any]:
    """裁定词列表页专用闸态。"""
    rec = reconcile()
    return {
        "view": "verdict_list",
        "items": rec["keys"],
        "totals": rec["totals"],
        "formal_zero_increase": rec["formal_zero_increase"],
        "reconcile_ok": rec["reconcile_ok"],
        "mismatches": rec["mismatches"],
        "metrics": rec["metrics"],
    }


def archive_review(limit: int = 500) -> dict[str, Any]:
    """归档回看对账：以归档行为锚，LEFT 串起校验→裁定→放行闸态。"""
    rec = reconcile()
    key_by_rpt = {k["rpt_no"]: k for k in rec["keys"]}
    with connect() as conn:
        arcs = [dict(r) for r in conn.execute(
            "SELECT * FROM archive_expand ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()]
        chks = [dict(r) for r in conn.execute("SELECT * FROM checksum_verify").fetchall()]
        rpts = [dict(r) for r in conn.execute("SELECT * FROM fight_report").fetchall()]

    chk_by_no = {str(c.get("chk_no") or ""): c for c in chks}
    chk_by_arc: dict[str, dict] = {}
    for c in chks:
        chk_by_arc.setdefault(str(c.get("arc_no") or ""), c)
    rpt_by_chk: dict[str, dict] = {}
    for r in rpts:
        rpt_by_chk.setdefault(str(r.get("chk_no") or ""), r)

    items: list[dict[str, Any]] = []
    for a in arcs:
        arc_no = str(a.get("arc_no") or "")
        chk = chk_by_arc.get(arc_no) or (chk_by_no.get("") if False else None)
        rpt = rpt_by_chk.get(str(chk.get("chk_no") or "")) if chk else None
        rpt_no = str(rpt.get("rpt_no") or "") if rpt else ""
        key = key_by_rpt.get(rpt_no)
        if key:
            review_state = key["review_state"]
            replayable = key["replayable"]
            failure_lock = key["failure_lock"]
            reason = key["reject_reason"]
            verdict = key["verdict"]
            verdict_state = key["verdict_state"]
            formal_count = key["formal_release_count"]
        elif rpt is not None:
            state = verdict_state(rpt.get("verdict"), rpt.get("status"))
            failure_lock = state == "失败"
            review_state = "失败锁定" if failure_lock else ("待裁定" if state == "待裁定" else "可回展")
            replayable = state == "通过"
            reason = reject_reason(rpt, rpt_no) if failure_lock else ""
            verdict = rpt.get("verdict")
            verdict_state = state
            formal_count = 0
        else:
            failure_lock = False
            review_state = "链路缺失"
            replayable = False
            reason = ""
            verdict = ""
            verdict_state = "无裁定"
            formal_count = 0
        items.append({
            **a,
            "chk_no": chk.get("chk_no") if chk else "",
            "rpt_no": rpt_no,
            "verdict": verdict,
            "verdict_state": verdict_state,
            "verdict_failed": failure_lock,
            "failure_lock": failure_lock,
            "review_state": review_state,
            "replayable": replayable,
            "can_replay": replayable,
            "review_green": replayable,
            "reject_reason": reason,
            "formal_release_count": formal_count,
            "gate_lane": key["lane"] if key else ("failure_locked" if failure_lock else "link_missing"),
        })

    return {
        "view": "archive_review",
        "title": "归档回看对账",
        "items": items,
        "summary": {
            "total": len(items),
            "replayable": sum(1 for i in items if i["replayable"]),
            "locked": sum(1 for i in items if i["failure_lock"]),
            "missing_chain": sum(1 for i in items if i["review_state"] == "链路缺失"),
        },
        "reconcile": rec,
        "formal_zero_increase": rec["formal_zero_increase"],
        "reconcile_ok": rec["reconcile_ok"],
        "mismatches": rec["mismatches"],
    }


# ---- 列表行富化（让既有 GET /api/<slug> 也带互斥闸位） -------------------------

def verdict_index() -> dict[str, dict[str, Any]]:
    idx: dict[str, dict[str, Any]] = {}
    for k in reconcile()["keys"]:
        idx[k["rpt_no"]] = k
    return idx


def annotate_report_row(row: dict[str, Any]) -> dict[str, Any]:
    rpt_no = str(row.get("rpt_no") or "")
    state = verdict_state(row.get("verdict"), row.get("status"))
    failed = state == "失败"
    row = dict(row)
    row["verdict_state"] = state
    row["verdict_failed"] = failed
    row["failure_lock"] = failed
    row["releaseable"] = state == "通过"
    row["reject_reason"] = reject_reason_quick(row) if failed else ""
    return row


def reject_reason_quick(rpt: dict[str, Any]) -> str:
    return reject_reason(rpt, str(rpt.get("rpt_no") or ""))


def annotate_release_row(row: dict[str, Any], gate: dict[str, dict[str, Any]] | None = None) -> dict[str, Any]:
    out = dict(row)
    rpt_no = str(row.get("rpt_no") or "")
    key = (gate or verdict_index()).get(rpt_no)
    formal = is_formal_release(row)
    out["formal"] = formal
    out["shadow"] = not formal
    if key is not None:
        out["verdict"] = key["verdict"]
        out["verdict_state"] = key["verdict_state"]
        out["verdict_failed"] = key["failed"]
        out["failure_lock"] = key["failure_lock"]
        out["release_locked"] = key["failure_lock"]
        out["releaseable"] = key["releaseable"]
        out["can_stamp"] = key["can_stamp"] and not formal
        out["reject_reason"] = key["reject_reason"] if key["failure_lock"] else ""
        out["gate_lane"] = key["lane"]
    else:
        state = verdict_state(out.get("verdict"), None)
        out["verdict_state"] = state
        out["verdict_failed"] = state == "失败"
        out["failure_lock"] = False
        out["release_locked"] = False
        out["releaseable"] = False
        out["can_stamp"] = False
        out["reject_reason"] = "放行拒因：找不到对应裁定主行，悬空放行边不得盖章。"
        out["gate_lane"] = "dangling"
    return out


def annotate_archive_row(row: dict[str, Any], review: dict[str, Any] | None = None) -> dict[str, Any]:
    out = dict(row)
    arc_no = str(row.get("arc_no") or "")
    data = review or archive_review(limit=100000)
    match = next((i for i in data["items"] if str(i.get("arc_no") or "") == arc_no), None)
    if match:
        for f in ("chk_no", "rpt_no", "verdict", "verdict_state", "verdict_failed", "failure_lock",
                  "review_state", "replayable", "can_replay", "review_green", "reject_reason",
                  "formal_release_count", "gate_lane"):
            out[f] = match.get(f)
    else:
        out["review_state"] = "链路缺失"
        out["replayable"] = False
        out["can_replay"] = False
        out["failure_lock"] = False
        out["reject_reason"] = ""
    return out
