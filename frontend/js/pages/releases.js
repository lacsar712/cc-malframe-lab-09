/* 畸形字节流台 · 放行签发（盖章席） */
(function () {
  const api = "/api/releases";
  const title = "放行签发";

  async function refresh() {
    const rows = await MF.get(api);
    MF.renderTable(document.getElementById("data-table"), rows.items || [], ["id", "status", "rel_no", "rpt_no"]);
    const sum = await MF.get(api + "/summary");
    document.getElementById("summary-box").textContent = JSON.stringify(sum, null, 2);
  }

  async function refreshGate() {
    const rec = await MF.get(api + "/gate");
    const board = document.getElementById("gate-board");
    MF.renderGateBoard(board, rec, { showStamp: true });
    const zero = document.getElementById("gate-zero-line");
    if (zero) {
      const z = rec.formal_zero_increase || {};
      zero.textContent = "正式零增指示：失败闭包正式盖章 +" + (z.failed_closure_formal_count ?? 0) +
        "；对账" + (rec.reconcile_ok ? "一致" : "不一致") +
        "；失败锁键 " + ((rec.totals && rec.totals.failed_keys) ?? 0) + " 个。";
    }
    bindStampButtons();
  }

  function currentSeal() {
    const input = document.getElementById("stamp-seal-input");
    return (input && input.value.trim()) || "SEAL-MF-01";
  }

  function bindStampButtons() {
    const board = document.getElementById("gate-board");
    if (!board || board.dataset.stampBound === "1") return;
    board.dataset.stampBound = "1";
    board.addEventListener("click", async (ev) => {
      const btn = ev.target.closest ? ev.target.closest("button.stamp-btn[data-rpt]") : null;
      if (!btn || btn.disabled) return;
      const rptNo = btn.getAttribute("data-rpt");
      const relId = btn.getAttribute("data-rel-id");
      btn.disabled = true;
      try {
        if (relId) {
          await MF.post(api + "/" + encodeURIComponent(relId) + "/stamp", { seal: currentSeal() });
        } else {
          await MF.post(api + "/stamp", { rpt_no: rptNo, seal: currentSeal() });
        }
        MF.flash("盖章放行完成：" + rptNo + "（正式零增口径按键对账）", false);
        await refreshGate();
        await refresh();
      } catch (ex) {
        MF.flash(ex, true);
        btn.disabled = false;
      }
    });
  }

  function bind() {
    MF.wireChrome();
    document.getElementById("btn-refresh").onclick = () => {
      refresh().catch((e) => MF.flash(e, true));
      refreshGate().catch((e) => MF.flash(e, true));
    };
    document.getElementById("action-form").onsubmit = async (e) => {
      e.preventDefault();
      try {
        const fd = new FormData(e.target);
        const body = {};
        fd.forEach((v, k) => { body[k] = v; });
        await MF.post(api, body);
        MF.flash(title + "已写入（失败裁定将被整笔打回）", false);
        e.target.reset();
        await refresh();
        await refreshGate();
      } catch (ex) { MF.flash(ex, true); await refreshGate().catch(() => {}); }
    };
    document.getElementById("btn-cross").onclick = async () => {
      try {
        const ref = document.getElementById("cross-ref").value.trim();
        const out = await MF.get("/api/gate/snapshot?ref=" + encodeURIComponent(ref));
        document.getElementById("cross-out").textContent = JSON.stringify(out, null, 2);
        MF.renderReadiness(document.getElementById("readiness-box"), out.readiness);
      } catch (ex) { MF.flash(ex, true); }
    };
    const btnGateRefresh = document.getElementById("btn-gate-refresh");
    if (btnGateRefresh) btnGateRefresh.onclick = () => refreshGate().catch((e) => MF.flash(e, true));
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
