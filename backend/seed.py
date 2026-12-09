# -*- coding: utf-8 -*-
from __future__ import annotations
from pathlib import Path
from db import connect, ensure_db, now_iso
from auth import ensure_users

FIXTURES = Path(__file__).resolve().parent / "fixtures"


def ensure_fixtures() -> None:
    FIXTURES.mkdir(parents=True, exist_ok=True)
    for name in ("good_frame.bin", "bad_magic.bin", "truncated.bin", "nested_probe.bin", "zlib_bombish.bin"):
        if not (FIXTURES / name).is_file():
            (FIXTURES / name).write_bytes(b"")


def seed_data() -> None:
    ensure_users()
    ensure_db()
    ensure_fixtures()
    _seed_main_chain()
    # malframe-09：失败闭包 / 通过现行 两条演示账，幂等补播（旧库也能补上闸态样例）。
    seed_gate_closures()


def _seed_main_chain() -> None:
    with connect() as conn:
        n = conn.execute("SELECT COUNT(*) AS c FROM sample_inbound").fetchone()["c"]
        if n:
            return
        ts = now_iso()
        conn.execute(
            "INSERT INTO sample_inbound(sample_tag, blob_kind, size_bytes, fixture_path, status, note, actor, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
            ["SMP-DRAFT", "原始流", 128.0, str(FIXTURES / "good_frame.bin"), "草稿", "seed-good", "seeder", ts, ts],
        )
        conn.execute(
            "INSERT INTO sample_inbound(sample_tag, blob_kind, size_bytes, fixture_path, status, note, actor, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
            ["SMP-BADMAG", "畸形流", 24.0, str(FIXTURES / "bad_magic.bin"), "坏魔数", "seed-bad-magic", "seeder", ts, ts],
        )
        conn.execute(
            "INSERT INTO sample_inbound(sample_tag, blob_kind, size_bytes, fixture_path, status, note, actor, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
            ["SMP-TRUNC", "截断帧", 8.0, str(FIXTURES / "truncated.bin"), "截断", "seed-truncated", "seeder", ts, ts],
        )
        conn.execute(
            "INSERT INTO sample_inbound(sample_tag, blob_kind, size_bytes, fixture_path, status, note, actor, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
            ["SMP-TRIAL", "试用包", 256.0, str(FIXTURES / "nested_probe.bin"), "试解", "seed-trial", "seeder", ts, ts],
        )
        conn.execute(
            "INSERT INTO sample_inbound(sample_tag, blob_kind, size_bytes, fixture_path, status, note, actor, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
            ["SMP-FAIL", "炸弹样", 512.0, str(FIXTURES / "zlib_bombish.bin"), "失败", "seed-bomb", "seeder", ts, ts],
        )
        conn.execute(
            "INSERT INTO frame_parse(frame_no, sample_tag, magic_hex, payload_len, status, note, actor, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
            ["FRM-01", "SMP-DRAFT", "4d463031", 18.0, "正式", "seed-frame", "seeder", ts, ts],
        )
        conn.execute(
            "INSERT INTO inflate_job(job_no, frame_no, algo, ratio, status, note, actor, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
            ["INF-01", "FRM-01", "zlib", 2.5, "试解", "seed-inflate", "seeder", ts, ts],
        )
        conn.execute(
            "INSERT INTO archive_expand(arc_no, job_no, inner_count, depth, status, note, actor, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
            ["ARC-01", "INF-01", 1.0, 2.0, "待展", "seed-archive", "seeder", ts, ts],
        )
        conn.execute(
            "INSERT INTO checksum_verify(chk_no, arc_no, algo, expect_hex, got_hex, status, note, actor, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
            ["CHK-01", "ARC-01", "sha256", "ab" * 32, "cd" * 32, "待验", "seed-chk", "seeder", ts, ts],
        )
        conn.execute(
            "INSERT INTO fight_report(rpt_no, chk_no, score, verdict, status, note, actor, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
            ["RPT-01", "CHK-01", 88.0, "部分通过", "草稿", "seed-rpt", "seeder", ts, ts],
        )
        conn.execute(
            "INSERT INTO release_sign(rel_no, rpt_no, signer, seal, status, note, actor, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
            ["REL-01", "RPT-01", "值班员", "未签", "草稿", "seed-rel", "seeder", ts, ts],
        )
        conn.commit()


def seed_gate_closures() -> None:
    """播两条 malframe-09 闸态样例（幂等）：

    - RPT-GATE-FAIL：裁定词「失败」+ 完整归档回看边 + 一条未签草稿影子放行边。
      正确系统必须显示失败锁/放行拒因/不可回展，正式零增；影子边不计正式。
    - RPT-GATE-PASS：裁定词「通过」+ 归档回看边，暂无放行边，页面只显示可推进现行，
      盖章席可执行唯一一笔正式盖章。
    """
    with connect() as conn:
        if conn.execute("SELECT COUNT(*) AS c FROM fight_report WHERE rpt_no='RPT-GATE-FAIL'").fetchone()["c"]:
            return
        ts = now_iso()

        # —— 失败闭包链（炸弹样：SMP-GATE-BOMB）——
        conn.execute(
            "INSERT INTO sample_inbound(sample_tag, blob_kind, size_bytes, fixture_path, status, note, actor, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
            ["SMP-GATE-BOMB", "炸弹样", 4096.0, str(FIXTURES / "zlib_bombish.bin"), "失败",
             "gate-seed-failed-verdict", "seeder", ts, ts],
        )
        conn.execute(
            "INSERT INTO frame_parse(frame_no, sample_tag, magic_hex, payload_len, status, note, actor, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
            ["FRM-GATE-FAIL", "SMP-GATE-BOMB", "4d463031", 4096.0, "失败", "gate-seed-frame", "seeder", ts, ts],
        )
        conn.execute(
            "INSERT INTO inflate_job(job_no, frame_no, algo, ratio, status, note, actor, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
            ["INF-GATE-FAIL", "FRM-GATE-FAIL", "zlib", 91.0, "失败", "gate-seed-inflate", "seeder", ts, ts],
        )
        conn.execute(
            "INSERT INTO archive_expand(arc_no, job_no, inner_count, depth, status, note, actor, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
            ["ARC-GATE-FAIL", "INF-GATE-FAIL", 64.0, 6.0, "失败", "gate-seed-archive-review-must-lock", "seeder", ts, ts],
        )
        conn.execute(
            "INSERT INTO checksum_verify(chk_no, arc_no, algo, expect_hex, got_hex, status, note, actor, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
            ["CHK-GATE-FAIL", "ARC-GATE-FAIL", "sha256", "aa" * 32, "bb" * 32, "失败", "gate-seed-chk", "seeder", ts, ts],
        )
        conn.execute(
            "INSERT INTO fight_report(rpt_no, chk_no, score, verdict, status, note, actor, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
            ["RPT-GATE-FAIL", "CHK-GATE-FAIL", 12.0, "失败", "失败",
             "gate-seed-verdict-failed-盖章必须整笔打回", "seeder", ts, ts],
        )
        # 一条旧路径遗留的未签草稿“影子放行边”：不得计正式，不得亮可放行。
        conn.execute(
            "INSERT INTO release_sign(rel_no, rpt_no, signer, seal, status, note, actor, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
            ["REL-GATE-SHADOW", "RPT-GATE-FAIL", "影子岗", "未签", "草稿",
             "gate-seed-shadow-edge-not-formal", "seeder", ts, ts],
        )

        # —— 通过现行链（SMP-GATE-OK）——
        conn.execute(
            "INSERT INTO sample_inbound(sample_tag, blob_kind, size_bytes, fixture_path, status, note, actor, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
            ["SMP-GATE-OK", "原始流", 512.0, str(FIXTURES / "good_frame.bin"), "已完成",
             "gate-seed-passed-verdict", "seeder", ts, ts],
        )
        conn.execute(
            "INSERT INTO frame_parse(frame_no, sample_tag, magic_hex, payload_len, status, note, actor, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
            ["FRM-GATE-OK", "SMP-GATE-OK", "4d463031", 512.0, "正式", "gate-seed-frame", "seeder", ts, ts],
        )
        conn.execute(
            "INSERT INTO inflate_job(job_no, frame_no, algo, ratio, status, note, actor, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
            ["INF-GATE-OK", "FRM-GATE-OK", "zlib", 3.2, "已完成", "gate-seed-inflate", "seeder", ts, ts],
        )
        conn.execute(
            "INSERT INTO archive_expand(arc_no, job_no, inner_count, depth, status, note, actor, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
            ["ARC-GATE-OK", "INF-GATE-OK", 8.0, 2.0, "已完成", "gate-seed-archive-review-replayable", "seeder", ts, ts],
        )
        conn.execute(
            "INSERT INTO checksum_verify(chk_no, arc_no, algo, expect_hex, got_hex, status, note, actor, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
            ["CHK-GATE-OK", "ARC-GATE-OK", "sha256", "cc" * 32, "cc" * 32, "已完成", "gate-seed-chk", "seeder", ts, ts],
        )
        conn.execute(
            "INSERT INTO fight_report(rpt_no, chk_no, score, verdict, status, note, actor, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
            ["RPT-GATE-PASS", "CHK-GATE-OK", 97.0, "通过", "已完成",
             "gate-seed-verdict-passed-可推进", "seeder", ts, ts],
        )
        conn.commit()
