/* 畸形字节流台 · 对抗报告（裁定词列表） */
(function () {
  const api = "/api/reports";
  const title = "对抗报告";

  function verdictCell(k, v, row) {
    if (k !== "verdict") return null;
    const st = MF.verdictState(v, row && row.status);
    if (st === "失败") return '<span class="chip lock">🔒 ' + MF.esc(v) + " · 失败锁</span>";
    if (st === "通过") return '<span class="chip go">' + MF.esc(v) + " · 可推进</span>";
    return '<span class="chip">' + MF.esc(v) + "</span>";
  }

  async function refresh() {
    const rows = await MF.get(api);
    MF.renderTable(document.getElementById("data-table"), rows.items || [],
      ["id", "status", "rpt_no", "verdict", "score"], { cell: verdictCell });
    const sum = await MF.get(api + "/summary");
    document.getElementById("summary-box").textContent = JSON.stringify(sum, null, 2);
  }

  async function refreshGate() {
    const data = await MF.get(api + "/gate");
    MF.renderGateBoard(document.getElementById("verdict-board"),
      { keys: data.items, totals: data.totals, formal_zero_increase: data.formal_zero_increase,
        mismatches: data.mismatches, reconcile_ok: data.reconcile_ok },
      { showStamp: false });
    const line = document.getElementById("verdict-zero-line");
    if (line) {
      const z = data.formal_zero_increase || {};
      line.textContent = "裁定词互斥口径：失败徽与可放行徽禁并写；失败键在放行附页与归档回看同拒。" +
        "正式零增指示：失败闭包正式 +" + (z.failed_closure_formal_count ?? 0) +
        "；对账" + (data.reconcile_ok ? "一致" : "不一致") + "。";
    }
  }

  function bind() {
    MF.wireChrome();
    document.getElementById("btn-refresh").onclick = () => {
      refresh().catch((e) => MF.flash(e, true));
      refreshGate().catch((e) => MF.flash(e, true));
    };
    const btnGateRefresh = document.getElementById("btn-verdict-gate-refresh");
    if (btnGateRefresh) btnGateRefresh.onclick = () => refreshGate().catch((e) => MF.flash(e, true));
    document.getElementById("action-form").onsubmit = async (e) => {
      e.preventDefault();
      try {
        const fd = new FormData(e.target);
        const body = {};
        fd.forEach((v, k) => { body[k] = v; });
        await MF.post(api, body);
        MF.flash(title + "已写入（裁定词即闸态依据）", false);
        e.target.reset();
        await refresh();
        await refreshGate();
      } catch (ex) { MF.flash(ex, true); }
    };
    document.getElementById("btn-cross").onclick = async () => {
      try {
        const ref = document.getElementById("cross-ref").value.trim();
        const out = await MF.get("/api/gate/snapshot?ref=" + encodeURIComponent(ref));
        document.getElementById("cross-out").textContent = JSON.stringify(out, null, 2);
        MF.renderReadiness(document.getElementById("readiness-box"), out.readiness);
      } catch (ex) { MF.flash(ex, true); }
    };
  }
  function start() {
    bind();
    setTimeout(async () => {
      try {
        await MF.boot(title);
        await refresh();
        await refreshGate();
      } catch (e) { MF.flash(e, true); }
    }, 50);
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start);
  else start();
})();
