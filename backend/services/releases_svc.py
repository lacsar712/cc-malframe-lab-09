# -*- coding: utf-8 -*-
"""畸形字节流对抗编解码台 · 放行签发（盖章席）。

失败闭包闸：任何放行写入都先过 services.release_gate 总闸；
正式盖章走“键锁 + IMMEDIATE 事务 + 部分唯一索引”，并发双点只允许一笔正式。
"""
from __future__ import annotations
import sqlite3
import time
from typing import Any
from db import audit, connect, now_iso
from services.policy import validate_status
from services import release_gate


def list_items(limit: int = 200) -> list[dict[str, Any]]:
    with connect() as conn:
        rows = conn.execute("SELECT * FROM release_sign ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    items = [dict(r) for r in rows]
    gate = release_gate.verdict_index()
    return [release_gate.annotate_release_row(r, gate) for r in items]


def get_item(item_id: int) -> dict[str, Any] | None:
    with connect() as conn:
        r = conn.execute("SELECT * FROM release_sign WHERE id=?", (item_id,)).fetchone()
    return dict(r) if r else None


FORMAL_TARGET_STATUSES = {"已签发", "已封", "正式"}


def _coerce_signer(data: dict[str, Any]) -> None:
    if "signer" in data and data["signer"] != "fixture_path":
        try:
            if data["signer"] not in ("", None):
                data["signer"] = float(data["signer"])
        except (TypeError, ValueError):
            pass


def create_item(payload: dict[str, Any], actor: str) -> dict[str, Any]:
    data = dict(payload or {})
    data.setdefault("status", "草稿")
    data.setdefault("note", "")
    for key in ['rel_no', 'rpt_no', 'signer', 'seal']:
        if data.get(key) in (None, ""):
            raise ValueError(f"{key}不能为空")
    _coerce_signer(data)
    rpt_no = str(data["rpt_no"]).strip()
    # 失败闭包总闸：失败/待裁定/无主行 → 整笔打回，不产生任何放行行。
    release_gate.assert_release_allowed(rpt_no)

    data["created_at"] = now_iso()
    data["updated_at"] = now_iso()
    data["actor"] = actor or "system"
    cols = ['rel_no', 'rpt_no', 'signer', 'seal', 'status', 'note', 'actor', 'created_at', 'updated_at']
    values = [data.get(c) for c in cols]
    ph = ", ".join("?" for _ in cols)
    formal_intent = release_gate.is_formal_release({
        "status": data.get("status"), "seal": data.get("seal"),
    })

    if formal_intent:
        # 直接以正式态写入同样走键锁 + IMMEDIATE，防两岗并发双写。
        return _create_formal_locked(data, cols, values, rpt_no, actor)

    with connect() as conn:
        cur = conn.execute(
            "INSERT INTO release_sign (" + ", ".join(cols) + ") VALUES (" + ph + ")",
            values,
        )
        conn.commit()
        item_id = int(cur.lastrowid)
    audit("release_sign", item_id, "create", "放行签发写入（草稿边，未盖章）", actor)
    item = get_item(item_id)
    if not item:
        raise ValueError("写入后读取失败")
    return item


def _create_formal_locked(data: dict[str, Any], cols: list[str], values: list[Any],
                          rpt_no: str, actor: str) -> dict[str, Any]:
    ph = ", ".join("?" for _ in cols)
    lock = release_gate.key_lock("rpt:" + rpt_no)
    with lock:
        conn = connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            rpt = conn.execute(
                "SELECT * FROM fight_report WHERE rpt_no=? ORDER BY id DESC LIMIT 1", (rpt_no,)
            ).fetchone()
            if rpt is None or release_gate.verdict_is_failed(rpt["verdict"], rpt["status"]):
                conn.rollback()
                raise release_gate.GateBlockedError(
                    release_gate.reject_reason(dict(rpt) if rpt else None, rpt_no),
                    code="VERDICT_FAILED" if rpt is not None else "REPORT_NOT_FOUND",
                    key=rpt_no,
                )
            dup = conn.execute(
                "SELECT id, rel_no, status, seal FROM release_sign WHERE rpt_no=? AND "
                + release_gate.FORMAL_EDGE_SQL + " ORDER BY id DESC LIMIT 1",
                (rpt_no,),
            ).fetchone()
            if dup is not None:
                conn.rollback()
                release_gate.bump_metric("stamp_conflicts")
                raise release_gate.StampConflictError(
                    f"放行拒因：裁定键 {rpt_no} 已有正式盖章边 {dup['rel_no']}"
                    f"（status={dup['status']}），同键不得双写盖章，本次整笔打回。",
                    code="DUPLICATE_FORMAL_RELEASE", key=rpt_no,
                    payload={"existing": dict(dup)},
                )
            try:
                cur = conn.execute(
                    "INSERT INTO release_sign (" + ", ".join(cols) + ") VALUES (" + ph + ")",
                    values,
                )
            except sqlite3.IntegrityError as exc:
                conn.rollback()
                release_gate.bump_metric("stamp_conflicts")
                raise release_gate.StampConflictError(
                    f"放行拒因：裁定键 {rpt_no} 的正式盖章被唯一闸拦下（{exc}），不得双写。",
                    code="DUPLICATE_FORMAL_RELEASE", key=rpt_no,
                ) from exc
            conn.commit()
            item_id = int(cur.lastrowid)
        except Exception:
            try:
                conn.rollback()
            except Exception:
                pass
            raise
        finally:
            conn.close()
    audit("release_sign", item_id, "stamp",
          f"并发安全盖章写入 rel={data.get('rel_no')} rpt={rpt_no} seal={data.get('seal')}", actor)
    release_gate.bump_metric("stamp_committed")
    item = get_item(item_id)
    if not item:
        raise ValueError("写入后读取失败")
    return item


def stamp_item(item_id: int, seal: str, actor: str, note: str = "") -> dict[str, Any]:
    """盖章席唯一正式动作：失败裁定整笔打回；同键重复盖章冲突；并发只成一笔。"""
    release_gate.bump_metric("stamp_attempts")
    seal = str(seal or "").strip()
    if not seal:
        raise ValueError("封印码不能为空")
    old = get_item(item_id)
    if not old:
        raise ValueError("记录不存在")
    rpt_no = str(old.get("rpt_no") or "").strip()

    # 快闸：失败/待裁定在取锁与开事务之前拒绝，保证高频压测的拒绝吞吐。
    rpt = release_gate.assert_release_allowed(rpt_no)
    if release_gate.is_formal_release(old):
        release_gate.bump_metric("stamp_conflicts")
        raise release_gate.StampConflictError(
            f"放行拒因：放行单 {old.get('rel_no')} 已盖章（status={old.get('status')}, "
            f"seal={old.get('seal')}），盖章席不得重复点盖。",
            code="ALREADY_STAMPED", key=rpt_no, payload={"item": old},
        )

    lock = release_gate.key_lock("rel:" + str(item_id))
    with lock:
        conn = connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            cur_row = conn.execute("SELECT * FROM release_sign WHERE id=?", (item_id,)).fetchone()
            if cur_row is None:
                conn.rollback()
                raise ValueError("记录不存在")
            rel = dict(cur_row)
            rpt_row = conn.execute(
                "SELECT * FROM fight_report WHERE rpt_no=? ORDER BY id DESC LIMIT 1", (rpt_no,)
            ).fetchone()
            if rpt_row is None:
                conn.rollback()
                raise release_gate.GateBlockedError(
                    release_gate.reject_reason(None, rpt_no),
                    code="REPORT_NOT_FOUND", key=rpt_no,
                )
            rpt_d = dict(rpt_row)
            state = release_gate.verdict_state(rpt_d.get("verdict"), rpt_d.get("status"))
            if state == "失败":
                conn.rollback()
                release_gate.bump_metric("stamp_rejected_failed")
                raise release_gate.GateBlockedError(
                    release_gate.reject_reason(rpt_d, rpt_no),
                    code="VERDICT_FAILED", key=rpt_no,
                    payload={"report_id": rpt_d.get("id")},
                )
            if state != "通过":
                conn.rollback()
                release_gate.bump_metric("gate_write_blocked")
                raise release_gate.GateBlockedError(
                    release_gate.reject_reason(rpt_d, rpt_no),
                    code="VERDICT_NOT_PASSED", key=rpt_no,
                )
            if release_gate.is_formal_release(rel):
                conn.rollback()
                release_gate.bump_metric("stamp_conflicts")
                raise release_gate.StampConflictError(
                    f"放行拒因：放行单 {rel.get('rel_no')} 已被另一岗盖章，并发双写已锁拦。",
                    code="ALREADY_STAMPED", key=rpt_no, payload={"item": rel},
                )
            dup = conn.execute(
                "SELECT id, rel_no, status, seal FROM release_sign WHERE rpt_no=? AND id<>? AND "
                + release_gate.FORMAL_EDGE_SQL + " ORDER BY id DESC LIMIT 1",
                (rpt_no, item_id),
            ).fetchone()
            if dup is not None:
                conn.rollback()
                release_gate.bump_metric("stamp_conflicts")
                raise release_gate.StampConflictError(
                    f"放行拒因：同裁定键 {rpt_no} 已有正式盖章边 {dup['rel_no']}，双写已拦。",
                    code="DUPLICATE_FORMAL_RELEASE", key=rpt_no, payload={"existing": dict(dup)},
                )
            ts = now_iso()
            merged_note = note or str(rel.get("note") or "")
            try:
                conn.execute(
                    "UPDATE release_sign SET seal=?, status='已签发', note=?, updated_at=? WHERE id=?",
                    (seal, merged_note, ts, item_id),
                )
                conn.commit()
            except sqlite3.IntegrityError as exc:
                conn.rollback()
                release_gate.bump_metric("stamp_conflicts")
                raise release_gate.StampConflictError(
                    f"放行拒因：正式盖章唯一闸拦截并发双写（{exc}）。",
                    code="DUPLICATE_FORMAL_RELEASE", key=rpt_no,
                ) from exc
        except Exception:
            try:
                conn.rollback()
            except Exception:
                pass
            raise
        finally:
            conn.close()

    audit("release_sign", item_id, "stamp",
          f"盖章放行 rpt={rpt_no} seal={seal} verdict={rpt.get('verdict')}", actor)
    release_gate.bump_metric("stamp_committed")
    item = get_item(item_id)
    if not item:
        raise ValueError("写入后读取失败")
    return item


def resolve_stamp_target(*, item_id: int | None = None, rpt_no: str = "",
                         rel_no: str = "") -> dict[str, Any]:
    """盖章席按 id / rpt_no / rel_no 找目标放行边；优先未盖章草稿边。"""
    if item_id is not None:
        item = get_item(int(item_id))
        if not item:
            raise ValueError("记录不存在")
        return item
    with connect() as conn:
        if rpt_no:
            row = conn.execute(
                "SELECT * FROM release_sign WHERE rpt_no=? ORDER BY "
                "CASE WHEN " + release_gate.FORMAL_EDGE_SQL + " THEN 1 ELSE 0 END, id DESC LIMIT 1",
                (str(rpt_no).strip(),),
            ).fetchone()
        elif rel_no:
            row = conn.execute(
                "SELECT * FROM release_sign WHERE rel_no=? ORDER BY id DESC LIMIT 1",
                (str(rel_no).strip(),),
            ).fetchone()
        else:
            raise ValueError("必须提供 id / rpt_no / rel_no")
    if row is None:
        raise ValueError("找不到对应放行单")
    return dict(row)


def stamp_by_key(payload: dict[str, Any], actor: str) -> dict[str, Any]:
    """盖章席一键动作：有边盖边，无边则为通过裁定补一条正式放行边（原子）。"""
    rpt_no = str((payload or {}).get("rpt_no") or "").strip()
    rel_no = str((payload or {}).get("rel_no") or "").strip()
    seal = str((payload or {}).get("seal") or "").strip() or f"SEAL-{rpt_no or rel_no}-{now_iso()[-8:]}"
    note = str((payload or {}).get("note") or "")
    item_id = payload.get("id")
    if item_id not in (None, ""):
        return stamp_item(int(item_id), seal, actor, note)
    if not rpt_no and rel_no:
        target = resolve_stamp_target(rel_no=rel_no)
        return stamp_item(int(target["id"]), seal, actor, note)
    if not rpt_no:
        raise ValueError("必须提供 rpt_no（或 id / rel_no）")
    release_gate.assert_release_allowed(rpt_no)
    existing = None
    with connect() as conn:
        row = conn.execute(
            "SELECT * FROM release_sign WHERE rpt_no=? ORDER BY id DESC LIMIT 1", (rpt_no,)
        ).fetchone()
        if row is not None:
            existing = dict(row)
    if existing is not None:
        return stamp_item(int(existing["id"]), seal, actor, note)
    # 无边：直接走受控正式建边（键锁 + 唯一闸）。
    rel_no_new = rel_no or f"REL-{rpt_no}-{int(time.time() * 1000) % 10**10:010d}"
    body = {
        "rel_no": rel_no_new,
        "rpt_no": rpt_no,
        "signer": str((payload or {}).get("signer") or actor or "盖章席"),
        "seal": seal,
        "status": "已签发",
        "note": note or "盖章席一键放行",
    }
    return create_item(body, actor)


def update_status(item_id: int, status: str, actor: str) -> dict[str, Any]:
    if not status:
        raise ValueError("状态不能为空")
    validate_status("release_sign", status)
    old = get_item(item_id)
    if not old:
        raise ValueError("记录不存在")
    # 向正式盖章态推进 = 盖章动作，走同一把闸与原子锁。
    if status in FORMAL_TARGET_STATUSES:
        seal = str(old.get("seal") or "").strip()
        if not seal or seal.lower() in release_gate.UNSEALED_SEALS:
            seal = f"SEAL-{old.get('rel_no')}"
        return stamp_item(item_id, seal, actor,
                          note=f"状态推进 {old.get('status')} -> {status}")
    # 普通状态流转也要过失败闭包闸：失败裁定键的放行边同拒。
    release_gate.assert_release_allowed(str(old.get("rpt_no") or ""))
    with connect() as conn:
        conn.execute(
            "UPDATE release_sign SET status=?, updated_at=? WHERE id=?",
            (status, now_iso(), item_id),
        )
        conn.commit()
    audit("release_sign", item_id, "status", str(old.get("status")) + " -> " + status, actor)
    item = get_item(item_id)
    if not item:
        raise ValueError("记录不存在")
    return item


def summarize() -> dict[str, Any]:
    rows = list_items(500)
    by: dict[str, int] = {}
    for r in rows:
        st = str(r.get("status") or "未知")
        by[st] = by.get(st, 0) + 1
    return {"title": "放行签发", "total": len(rows), "by_status": by}


def page_bundle() -> dict[str, Any]:
    return {
        "service": "releases_svc",
        "title": "放行签发",
        "table": "release_sign",
        "summary": summarize(),
        "note": "放行签发写口服务本工序；下游联读走 mal_gate。",
        "key_field": "rel_no",
    }

def rels_check_01() -> str:
    """值班核对 1：放行签发与编解码链对照。"""
    s = summarize()
    return "放行签发|核对1|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def rels_check_02() -> str:
    """值班核对 2：放行签发与编解码链对照。"""
    s = summarize()
    return "放行签发|核对2|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def rels_check_03() -> str:
    """值班核对 3：放行签发与编解码链对照。"""
    s = summarize()
    return "放行签发|核对3|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def rels_check_04() -> str:
    """值班核对 4：放行签发与编解码链对照。"""
    s = summarize()
    return "放行签发|核对4|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def rels_check_05() -> str:
    """值班核对 5：放行签发与编解码链对照。"""
    s = summarize()
    return "放行签发|核对5|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def rels_check_06() -> str:
    """值班核对 6：放行签发与编解码链对照。"""
    s = summarize()
    return "放行签发|核对6|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def rels_check_07() -> str:
    """值班核对 7：放行签发与编解码链对照。"""
    s = summarize()
    return "放行签发|核对7|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def rels_check_08() -> str:
    """值班核对 8：放行签发与编解码链对照。"""
    s = summarize()
    return "放行签发|核对8|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def rels_check_09() -> str:
    """值班核对 9：放行签发与编解码链对照。"""
    s = summarize()
    return "放行签发|核对9|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def rels_check_10() -> str:
    """值班核对 10：放行签发与编解码链对照。"""
    s = summarize()
    return "放行签发|核对10|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def rels_check_11() -> str:
    """值班核对 11：放行签发与编解码链对照。"""
    s = summarize()
    return "放行签发|核对11|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def rels_check_12() -> str:
    """值班核对 12：放行签发与编解码链对照。"""
    s = summarize()
    return "放行签发|核对12|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def rels_check_13() -> str:
    """值班核对 13：放行签发与编解码链对照。"""
    s = summarize()
    return "放行签发|核对13|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def rels_check_14() -> str:
    """值班核对 14：放行签发与编解码链对照。"""
    s = summarize()
    return "放行签发|核对14|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def rels_check_15() -> str:
    """值班核对 15：放行签发与编解码链对照。"""
    s = summarize()
    return "放行签发|核对15|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def rels_check_16() -> str:
    """值班核对 16：放行签发与编解码链对照。"""
    s = summarize()
    return "放行签发|核对16|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def rels_check_17() -> str:
    """值班核对 17：放行签发与编解码链对照。"""
    s = summarize()
    return "放行签发|核对17|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def rels_check_18() -> str:
    """值班核对 18：放行签发与编解码链对照。"""
    s = summarize()
    return "放行签发|核对18|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def rels_check_19() -> str:
    """值班核对 19：放行签发与编解码链对照。"""
    s = summarize()
    return "放行签发|核对19|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def rels_check_20() -> str:
    """值班核对 20：放行签发与编解码链对照。"""
    s = summarize()
    return "放行签发|核对20|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def rels_check_21() -> str:
    """值班核对 21：放行签发与编解码链对照。"""
    s = summarize()
    return "放行签发|核对21|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def rels_check_22() -> str:
    """值班核对 22：放行签发与编解码链对照。"""
    s = summarize()
    return "放行签发|核对22|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def rels_check_23() -> str:
    """值班核对 23：放行签发与编解码链对照。"""
    s = summarize()
    return "放行签发|核对23|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def rels_check_24() -> str:
    """值班核对 24：放行签发与编解码链对照。"""
    s = summarize()
    return "放行签发|核对24|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def rels_check_25() -> str:
    """值班核对 25：放行签发与编解码链对照。"""
    s = summarize()
    return "放行签发|核对25|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))


def rels_bundle() -> list[str]:
    return [fn() for fn in [rels_check_01, rels_check_02, rels_check_03, rels_check_04, rels_check_05, rels_check_06, rels_check_07, rels_check_08, rels_check_09, rels_check_10, rels_check_11, rels_check_12, rels_check_13, rels_check_14, rels_check_15, rels_check_16, rels_check_17, rels_check_18, rels_check_19, rels_check_20, rels_check_21, rels_check_22, rels_check_23, rels_check_24, rels_check_25]]

