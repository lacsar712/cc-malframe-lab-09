/* 畸形字节流台 · 归档展开（归档回看对账） */
(function () {
  const api = "/api/archives";
  const title = "归档展开";

  async function refresh() {
    const rows = await MF.get(api);
    MF.renderTable(document.getElementById("data-table"), rows.items || [], ["id", "status", "arc_no", "review_state"]);
    const sum = await MF.get(api + "/summary");
    document.getElementById("summary-box").textContent = JSON.stringify(sum, null, 2);
  }

  async function refreshReview() {
    const data = await MF.get(api + "/review");
    MF.renderReviewBoard(document.getElementById("review-board"), data);
    const line = document.getElementById("review-zero-line");
    if (line) {
      const z = data.formal_zero_increase || {};
      line.textContent = "归档回看对账以裁定词为唯一依据：失败键落「失败锁」，不得刷成「可回展」假绿；" +
        "同键与放行附页现行互斥。正式零增指示：失败闭包正式 +" + (z.failed_closure_formal_count ?? 0) +
        "；三账对账" + (data.reconcile_ok ? "一致" : "不一致") + "。";
    }
  }

  function bind() {
    MF.wireChrome();
    document.getElementById("btn-refresh").onclick = () => {
      refresh().catch((e) => MF.flash(e, true));
      refreshReview().catch((e) => MF.flash(e, true));
    };
    const btnReviewRefresh = document.getElementById("btn-review-refresh");
    if (btnReviewRefresh) btnReviewRefresh.onclick = () => refreshReview().catch((e) => MF.flash(e, true));
    document.getElementById("action-form").onsubmit = async (e) => {
      e.preventDefault();
      try {
        const fd = new FormData(e.target);
        const body = {};
        fd.forEach((v, k) => { body[k] = v; });
        await MF.post(api, body);
        MF.flash(title + "已写入", false);
        e.target.reset();
        await refresh();
        await refreshReview();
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

    const bp = document.getElementById("btn-probe");
    if (bp) bp.onclick = async () => {
      try {
        const hex = document.getElementById("probe-hex").value.trim();
        const out = await MF.post("/api/codec/expand_archive", { hex });
        document.getElementById("probe-out").textContent = JSON.stringify(out, null, 2);
      } catch (ex) { MF.flash(ex, true); }
    };
  }
  function start() {
    bind();
    setTimeout(async () => {
      try { await MF.boot(title); await refresh(); await refreshReview(); }
      catch (e) { MF.flash(e, true); }
    }, 50);
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start);
  else start();
})();
