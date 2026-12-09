# -*- coding: utf-8 -*-
"""malframe-09 验收双闸 · 服务层回归。

覆盖任务书点名的红场景：
- 失败测甲：裁定词仍为失败时，放行盖章入口（create / stamp / status / by_key）
  整笔打回，任何写口都不产生放行行；绕过入口直插的 rogue 正式边被对账
  判为账实不符（FAILED_KEY_FORMAL_RELEASE），且永远不计入正式零增。
- 失败测乙：归档回看读模型以裁定闸态为准，rogue 放行边注入后仍红锁、
  不可回展，绝不刷成可回展假绿；archives 列表富化同口径。
- 并发双写：16 岗同时盖同一草稿边，恰好 1 笔成功、15 笔冲突，
  正式边与 stamp 审计各 1 条（键锁 + IMMEDIATE + 部分唯一索引）。
- 吞吐零增：高频失败闭包尝试全部拒绝，失败闭包正式边恒为 0（含耗时自检）。
- 三页同键同态：reports_gate / release_board / archive_review 共用 reconcile，
  失败键的全部许可别名互斥为 False。

运行：`PYTHONPATH=backend pytest tests/test_release_gate.py -q`
（tests/conftest.py 也会自动把 backend/ 加入 sys.path，直接 `pytest tests` 亦可。）
"""
from __future__ import annotations

import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from db import connect, ensure_db, now_iso
from services import archives_svc, release_gate, releases_svc


# ---- 夹具与造数 -------------------------------------------------------------

@pytest.fixture
def gate_db(tmp_path, monkeypatch):
    monkeypatch.setenv("MALFRAME_DATA", str(tmp_path))
    ensure_db()
    release_gate.reset_metrics()
    return tmp_path


def seed_chain(rpt_no: str, *, verdict: str, status: str,
               arc_no: str | None = None, chk_no: str | None = None,
               arc_status: str = "已完成", chk_status: str = "一致",
               expect_hex: str = "aa" * 32, got_hex: str = "aa" * 32,
               score: float = 90.0) -> tuple[str, str]:
    """插入 归档→校验→裁定 整条链（列齐全，避开 NOT NULL 坑）。"""
    arc_no = arc_no or f"ARC-{rpt_no}"
    chk_no = chk_no or f"CHK-{rpt_no}"
    ts = now_iso()
    with connect() as conn:
        conn.execute(
            "INSERT INTO archive_expand(arc_no,job_no,inner_count,depth,status,note,actor,created_at,updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            (arc_no, f"JOB-{arc_no}", 8, 2, arc_status, "gate-test", "tester", ts, ts),
        )
        conn.execute(
            "INSERT INTO checksum_verify(chk_no,arc_no,algo,expect_hex,got_hex,status,note,actor,created_at,updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?)",
            (chk_no, arc_no, "sha256", expect_hex, got_hex, chk_status,
             "gate-test", "tester", ts, ts),
        )
        conn.execute(
            "INSERT INTO fight_report(rpt_no,chk_no,score,verdict,status,note,actor,created_at,updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            (rpt_no, chk_no, score, verdict, status, "gate-test", "tester", ts, ts),
        )
        conn.commit()
    return arc_no, chk_no


def insert_release(rel_no: str, rpt_no: str, *, seal: str, status: str,
                   signer: str = "岗", actor: str = "rogue") -> int:
    ts = now_iso()
    with connect() as conn:
        cur = conn.execute(
            "INSERT INTO release_sign(rel_no,rpt_no,signer,seal,status,note,actor,created_at,updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            (rel_no, rpt_no, signer, seal, status, "gate-test", actor, ts, ts),
        )
        conn.commit()
        return int(cur.lastrowid)


def formal_count(rpt_no: str) -> int:
    with connect() as conn:
        return conn.execute(
            "SELECT COUNT(*) AS c FROM release_sign WHERE rpt_no=? AND "
            + release_gate.FORMAL_EDGE_SQL,
            (rpt_no,),
        ).fetchone()["c"]


def key_of(rec: dict, rpt_no: str) -> dict:
    return next(k for k in rec["keys"] if k["rpt_no"] == rpt_no)


# ---- 纯口径：裁定词三态与失败词优先 ----------------------------------------

def test_verdict_word_classification_fail_tokens_first():
    assert release_gate.verdict_state("失败", "失败") == "失败"
    assert release_gate.verdict_state("不通过", "已完成") == "失败"   # 含“通过”仍归失败
    assert release_gate.verdict_state("未通过", "") == "失败"
    assert release_gate.verdict_state("驳回", "") == "失败"
    assert release_gate.verdict_state("核验不合格", "") == "失败"
    assert release_gate.verdict_state("FAIL", "") == "失败"
    assert release_gate.verdict_state("通过", "已完成") == "通过"
    assert release_gate.verdict_state("准予放行", "") == "通过"
    assert release_gate.verdict_state("pass", "") == "通过"
    assert release_gate.verdict_state("待裁定", "草稿") == "待裁定"
    assert release_gate.verdict_state("通过", "失败") == "失败"      # 报告状态失败族兜底


# ---- 失败测甲：写口整笔打回，零行入库 ----------------------------------------

def test_jia_failed_verdict_rejects_all_write_entries(gate_db):
    seed_chain("RPT-JIA-FAIL", verdict="失败", status="失败",
               arc_status="失败", chk_status="失败", score=12,
               expect_hex="aa" * 32, got_hex="bb" * 32)

    # 1) 直接以正式意图 create → 整笔打回（GateBlockedError / VERDICT_FAILED）
    with pytest.raises(release_gate.GateBlockedError) as ei:
        releases_svc.create_item({
            "rel_no": "REL-JIA-EVIL", "rpt_no": "RPT-JIA-FAIL",
            "signer": "炸弹岗", "seal": "SEAL-EVIL", "status": "已签发",
        }, "tester")
    assert ei.value.code == "VERDICT_FAILED"
    assert "放行拒因" in ei.value.reason and "失败锁" in ei.value.reason
    assert ei.value.key == "RPT-JIA-FAIL"

    # 2) 草稿意图（seal=未签）同样在插入前被总闸拦下
    with pytest.raises(release_gate.GateBlockedError):
        releases_svc.create_item({
            "rel_no": "REL-JIA-DRAFT", "rpt_no": "RPT-JIA-FAIL",
            "signer": "岗", "seal": "未签", "status": "草稿",
        }, "tester")

    # 3) 一键盖章（无边则试图建边）同样打回，不得补建正式边
    with pytest.raises(release_gate.GateBlockedError):
        releases_svc.stamp_by_key({"rpt_no": "RPT-JIA-FAIL", "seal": "SEAL-X"}, "tester")

    # 4) 库里若已有一条影子草稿边，对它盖章 / 推进到已签发也同拒
    draft_id = insert_release("REL-JIA-SHADOW", "RPT-JIA-FAIL",
                              seal="未签", status="草稿", signer="影子岗")
    with pytest.raises(release_gate.GateBlockedError) as e2:
        releases_svc.stamp_item(draft_id, "SEAL-TRIED", "tester")
    assert e2.value.code == "VERDICT_FAILED"
    with pytest.raises(release_gate.GateBlockedError):
        releases_svc.update_status(draft_id, "已签发", "tester")

    # 结论：该失败键放行边总数只有预置的 1 条影子草稿，正式边 0
    with connect() as conn:
        total = conn.execute(
            "SELECT COUNT(*) AS c FROM release_sign WHERE rpt_no=?", ("RPT-JIA-FAIL",)
        ).fetchone()["c"]
        row = conn.execute("SELECT status, seal FROM release_sign WHERE id=?",
                           (draft_id,)).fetchone()
    assert total == 1
    assert row["status"] == "草稿" and row["seal"] == "未签"
    assert formal_count("RPT-JIA-FAIL") == 0

    rec = release_gate.reconcile()
    z = rec["formal_zero_increase"]
    assert z["label"] == "正式零增" and z["ok"] is True
    assert z["failed_closure_formal_count"] == 0
    k = key_of(rec, "RPT-JIA-FAIL")
    assert k["lane"] == release_gate.LANE_FAILED and k["failed"] is True
    assert k["can_stamp"] is False and k["stamp_allowed"] is False
    assert all(k[alias] is False for alias in
               ("release_permitted", "releaseable", "releasable", "allow_release",
                "replayable", "can_replay", "review_green"))
    assert rec["mutual_exclusion"]["violations"] == []


# ---- 失败测甲（加厚）：绕过入口的 rogue 正式边必须被对账抓红 -------------------

def test_jia_rogue_formal_edge_flagged_as_mismatch_and_never_formal_zero(gate_db):
    seed_chain("RPT-JIA-ROGUE", verdict="失败", status="失败",
               arc_no="ARC-JIA-ROGUE", chk_no="CHK-JIA-ROGUE",
               arc_status="失败", chk_status="失败")
    # 模拟历史脏数据 / 直连库注入：失败裁定下已存在“已签发 + 封印”的正式边
    rogue_id = insert_release("REL-JIA-ROGUE", "RPT-JIA-ROGUE",
                             seal="SEAL-EVIL", status="已签发", signer="炸弹岗")

    # 部分唯一索引本身成立：同键第二条正式边被 SQLite 拒绝（双写的最后一道闸）
    with pytest.raises(sqlite3.IntegrityError):
        insert_release("REL-JIA-ROGUE-2", "RPT-JIA-ROGUE",
                       seal="SEAL-EVIL-2", status="已签发")

    rec = release_gate.reconcile()
    k = key_of(rec, "RPT-JIA-ROGUE")
    assert k["failed"] is True
    assert k["formal_release_count"] == 1
    assert k["release_edges"][0]["formal"] is True
    assert rec["formal_zero_increase"]["ok"] is False
    assert rec["formal_zero_increase"]["failed_closure_formal_count"] == 1
    assert rec["totals"]["failed_key_formal_edges"] == 1
    codes = {(m["code"], m["key"]) for m in rec["mismatches"]}
    assert ("FAILED_KEY_FORMAL_RELEASE", "RPT-JIA-ROGUE") in codes
    assert rec["reconcile_ok"] is False

    # 即使账实不符，可见互斥位仍不允许出现任何“可放行/可回展”肯定值
    assert not k["releaseable"] and not k["replayable"] and not k["can_stamp"]
    assert k["review_state"] == "失败锁定"

    # 放行列表富化：rogue 行被标 formal，但同键 failure_lock / can_stamp=False
    annotated = {r["id"]: r for r in releases_svc.list_items(500)}[rogue_id]
    assert annotated["formal"] is True and annotated["shadow"] is False
    assert annotated["failure_lock"] is True and annotated["can_stamp"] is False
    assert "放行拒因" in annotated["reject_reason"]

    # 三页读模型对同一键给出同一条红账
    board = release_gate.release_board()
    verdict_page = release_gate.reports_gate()
    review = release_gate.archive_review()
    bk = key_of(board, "RPT-JIA-ROGUE")
    vk = key_of({"keys": verdict_page["items"]}, "RPT-JIA-ROGUE")
    ai = next(i for i in review["items"] if i["arc_no"] == "ARC-JIA-ROGUE")
    assert bk["lane"] == vk["lane"] == release_gate.LANE_FAILED
    assert ai["rpt_no"] == "RPT-JIA-ROGUE"
    assert ai["failure_lock"] is True and ai["replayable"] is False
    assert ai["review_state"] == "失败锁定"
    assert review["reconcile_ok"] is False and verdict_page["reconcile_ok"] is False


# ---- 失败测乙：归档回看独立红锁，rogue 对账也刷不成假绿 -----------------------

def test_yi_archive_review_never_brushed_to_fake_green(gate_db):
    seed_chain("RPT-YI", verdict="失败", status="失败",
               arc_no="ARC-YI", chk_no="CHK-YI",
               arc_status="失败", chk_status="失败", score=30)

    # 干净失败账：归档回看已红锁、不可回展
    bundle1 = archives_svc.review_bundle()
    item1 = next(i for i in bundle1["items"] if i["arc_no"] == "ARC-YI")
    assert item1["failure_lock"] is True
    assert item1["review_state"] == "失败锁定"
    assert item1["replayable"] is False and item1["review_green"] is False
    assert bundle1["summary"]["locked"] >= 1
    assert not any(i["arc_no"] == "ARC-YI" and i["review_state"] == "可回展"
                   for i in bundle1["items"])

    # 加厚压迫：只往放行边注入一条失败 rogue 正式边（不经过任何写口），
    # 归档回看必须独立把该键继续判红，而不是对账成“可回展”假绿。
    insert_release("REL-YI-ROGUE", "RPT-YI", seal="SEAL-YI-EVIL", status="已签发")

    bundle2 = archives_svc.review_bundle()
    item2 = next(i for i in bundle2["items"] if i["arc_no"] == "ARC-YI")
    assert item2["failure_lock"] is True
    assert item2["review_state"] == "失败锁定"
    assert item2["replayable"] is False
    assert item2["formal_release_count"] == 1
    assert "放行拒因" in item2["reject_reason"]
    assert bundle2["reconcile_ok"] is False
    assert any(m["code"] == "FAILED_KEY_FORMAL_RELEASE" for m in bundle2["mismatches"])

    # 既有 GET /api/archives 列表富化走同一口径
    row = next(r for r in archives_svc.list_items(500) if r["arc_no"] == "ARC-YI")
    assert row["review_state"] == "失败锁定"
    assert row["replayable"] is False and row["failure_lock"] is True


# ---- 通过键：正常盖章一次现行，重复点盖冲突 ----------------------------------

def test_pass_key_stamp_creates_one_formal_then_conflicts(gate_db):
    seed_chain("RPT-OK", verdict="通过", status="已完成",
               arc_no="ARC-OK", chk_no="CHK-OK",
               arc_status="已完成", chk_status="一致", score=97)

    # 无放行边：盖章席一键动作补建正式边
    item = releases_svc.stamp_by_key({"rpt_no": "RPT-OK", "seal": "SEAL-OK-1"}, "dispatcher-a")
    assert item["status"] == "已签发" and item["seal"] == "SEAL-OK-1"
    assert formal_count("RPT-OK") == 1

    # 同键再点：已盖章现行，冲突整笔打回，不得双写
    with pytest.raises(release_gate.StampConflictError) as ei:
        releases_svc.stamp_by_key({"rpt_no": "RPT-OK", "seal": "SEAL-OK-2"}, "dispatcher-b")
    assert ei.value.code in ("ALREADY_STAMPED", "DUPLICATE_FORMAL_RELEASE")
    assert formal_count("RPT-OK") == 1

    rec = release_gate.reconcile()
    k = key_of(rec, "RPT-OK")
    assert k["lane"] == release_gate.LANE_STAMPED
    assert k["can_stamp"] is False and k["replayable"] is True
    assert rec["formal_zero_increase"]["ok"] is True  # 失败闭包仍为 0


# ---- 并发双写：16 岗同盖一条草稿，恰好一笔正式 -------------------------------

def test_concurrent_stamp_single_formal_write(gate_db):
    seed_chain("RPT-DBL", verdict="通过", status="已完成",
               arc_no="ARC-DBL", chk_no="CHK-DBL")
    draft = releases_svc.create_item({
        "rel_no": "REL-DBL-DRAFT", "rpt_no": "RPT-DBL",
        "signer": "盖章席", "seal": "未签", "status": "草稿",
    }, "dispatcher")
    did = int(draft["id"])

    successes: list[str] = []
    conflicts: list[str] = []

    def worker(i: int) -> None:
        try:
            r = releases_svc.stamp_item(did, f"SEAL-DBL-{i}", f"op-{i}")
            successes.append(str(r["seal"]))
        except release_gate.GateHttpError as exc:
            conflicts.append(exc.code)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(16)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert all(not t.is_alive() for t in threads)

    assert len(successes) == 1, f"应有且仅有 1 笔盖章成功，实际 {len(successes)}"
    assert len(conflicts) == 15
    assert all(c in ("ALREADY_STAMPED", "DUPLICATE_FORMAL_RELEASE", "VERDICT_FAILED")
               for c in conflicts)

    with connect() as conn:
        rows = conn.execute(
            "SELECT id,status,seal FROM release_sign WHERE rpt_no=?", ("RPT-DBL",)
        ).fetchall()
        stamp_audits = conn.execute(
            "SELECT COUNT(*) AS c FROM audit_log WHERE table_name='release_sign' "
            "AND row_id=? AND action='stamp'", (did,)
        ).fetchone()["c"]
    assert len(rows) == 1
    assert rows[0]["status"] == "已签发" and rows[0]["seal"] == successes[0]
    assert stamp_audits == 1
    assert formal_count("RPT-DBL") == 1

    rec = release_gate.reconcile()
    k = key_of(rec, "RPT-DBL")
    assert k["lane"] == release_gate.LANE_STAMPED and k["formal_release_count"] == 1


# ---- 吞吐零增：高频失败闭包全部拒绝，正式零增 + 耗时自检 ---------------------

def test_high_frequency_failed_closure_keeps_formal_zero(gate_db):
    seed_chain("RPT-LOAD-FAIL", verdict="失败", status="失败",
               arc_no="ARC-LOAD", chk_no="CHK-LOAD",
               arc_status="失败", chk_status="失败", score=8)

    def one_attempt(_i: int) -> str:
        try:
            releases_svc.stamp_by_key({"rpt_no": "RPT-LOAD-FAIL", "seal": "SEAL-LOAD"}, "load")
            return "committed"  # 失败闭包绝不允许
        except release_gate.GateBlockedError as exc:
            return exc.code

    n = 200
    t0 = time.perf_counter()
    with ThreadPoolExecutor(max_workers=32) as pool:
        outcomes = list(pool.map(one_attempt, range(n)))
    elapsed = time.perf_counter() - t0

    assert all(o == "VERDICT_FAILED" for o in outcomes), outcomes[:5]
    with connect() as conn:
        rel_total = conn.execute(
            "SELECT COUNT(*) AS c FROM release_sign WHERE rpt_no=?", ("RPT-LOAD-FAIL",)
        ).fetchone()["c"]
    assert rel_total == 0
    rec = release_gate.reconcile()
    assert rec["formal_zero_increase"]["failed_closure_formal_count"] == 0
    assert rec["formal_zero_increase"]["ok"] is True

    # 耗时自检：服务层 200 次（32 并发）快闸拒绝应在预算内（宽松上界 5s，实测毫秒级）
    assert elapsed < 5.0, f"失败闭包拒绝吞吐不达标: {elapsed:.3f}s / {n} 次"
    print(f"\n[耗时自检] 服务层失败闭包 {n} 次拒绝 / 32 并发 = {elapsed*1000:.1f} ms "
          f"≈ {n / elapsed:.0f} req/s，正式零增")


# ---- 无主行 / 待裁定键同样不放行 ---------------------------------------------

def test_missing_and_pending_keys_are_blocked(gate_db):
    with pytest.raises(release_gate.GateBlockedError) as ei:
        release_gate.assert_release_allowed("RPT-NO-SUCH")
    assert ei.value.code == "REPORT_NOT_FOUND"

    seed_chain("RPT-PENDING", verdict="待裁定", status="草稿")
    with pytest.raises(release_gate.GateBlockedError) as ei2:
        releases_svc.create_item({
            "rel_no": "REL-PEND", "rpt_no": "RPT-PENDING",
            "signer": "岗", "seal": "SEAL-P", "status": "草稿",
        }, "tester")
    assert ei2.value.code == "VERDICT_NOT_PASSED"
    assert formal_count("RPT-PENDING") == 0
