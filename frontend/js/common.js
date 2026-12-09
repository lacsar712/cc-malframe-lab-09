window.MF = {
  tokenKey: "malframe_token",
  me: null,
  getToken() { try { return sessionStorage.getItem(this.tokenKey) || ""; } catch (_) { return ""; } },
  setToken(token) {
    try {
      if (token) sessionStorage.setItem(this.tokenKey, token);
      else sessionStorage.removeItem(this.tokenKey);
    } catch (_) {}
  },
  headers(extra) {
    const h = Object.assign({}, extra || {});
    const token = this.getToken();
    if (token) h["X-Malframe-Token"] = token;
    return h;
  },
  esc(v) {
    return String(v == null ? "" : v)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;").replace(/'/g, "&#39;");
  },
  isWriter() { return !this.me || this.me.role === "dispatcher"; },
  wireChrome() {
    const btn = document.getElementById("btn-logout");
    if (btn && !btn.dataset.bound) {
      btn.dataset.bound = "1";
      btn.onclick = async () => {
        try { await this.post("/api/logout", {}); } catch (_) {}
        this.setToken("");
        location.href = "/login";
      };
    }
    document.querySelectorAll("nav.mf-bottom a").forEach((a) => {
      if (location.pathname.endsWith(a.getAttribute("href"))) a.classList.add("active");
    });
  },
  chipForStatus(st) {
    const s = String(st || "");
    if (["失败", "截断", "坏魔数", "越界"].some((x) => s.includes(x))) return '<span class="chip warn">' + this.esc(s) + "</span>";
    if (["正式", "已签发", "已完成"].some((x) => s.includes(x))) return '<span class="chip ok">' + this.esc(s) + "</span>";
    return '<span class="chip">' + this.esc(s) + "</span>";
  },
  // 与后端 services/release_gate.py 同一套裁定词三态口径（仅用于展示兜底）。
  verdictState(verdict, status) {
    const v = String(verdict || "").toLowerCase();
    const failTokens = ["失败", "不通过", "未通过", "驳回", "拒绝", "否决", "不合格", "不达标", "fail", "reject"];
    if (failTokens.some((t) => v.includes(t)) || ["失败", "坏魔数", "截断", "越界"].includes(String(status || "").trim())) return "失败";
    const passTokens = ["通过", "合格", "同意", "准予", "pass", "ok"];
    if (passTokens.some((t) => v.includes(t)) || ["已完成", "正式", "已签发"].includes(String(status || "").trim())) return "通过";
    return "待裁定";
  },
  async boot(title) {
    this.wireChrome();
    let me = null;
    try { me = await this.get("/api/me"); } catch (_) { me = null; }
    if (!me || !me.user) { location.href = "/login"; return; }
    this.me = me.user;
    const banner = document.getElementById("session-banner");
    if (banner) banner.textContent = me.user.username + " · " + me.user.role + (title ? " · " + title : "");
    if (me.user.role !== "dispatcher") {
      document.querySelectorAll("[data-write-only]").forEach((el) => {
        el.style.opacity = .5;
        el.querySelectorAll("input,button,select,textarea").forEach(i => i.disabled = true);
      });
    }
    this.renderChainHint();
  },
  renderChainHint() {
    const box = document.getElementById("triage-hint");
    if (!box) return;
    this.get("/api/gate/triage").then((data) => {
      if (!data.items || !data.items.length) {
        box.innerHTML = '<span class="chip ok">当前无阻断提示</span>';
        return;
      }
      box.innerHTML = "<p class=\"muted\">共 " + data.count + " 条</p><ul>" +
        data.items.slice(0, 12).map(i => "<li>" + this.chipForStatus(i.kind) + " " + this.esc(i.ref) + " · " + this.esc(i.text) + "</li>").join("") +
        "</ul>";
    }).catch((e) => { box.textContent = e.message || String(e); });
  },
  renderReadiness(el, readiness) {
    if (!el || !readiness) return;
    el.innerHTML = "<p>" + this.esc(readiness.summary_zh || "") + "</p>" + (readiness.checks || []).map(c =>
      '<div class="chip ' + (c.ok ? "ok" : "warn") + '">' + this.esc(c.title) + ": " + (c.ok ? "可继续" : "阻断") + '</div> <span class="muted">' + this.esc(c.detail) + "</span><br/>"
    ).join("");
  },
  async get(url) {
    const r = await fetch(url, { credentials: "same-origin", headers: this.headers() });
    if (r.status === 401) { this.setToken(""); location.href = "/login"; throw new Error("未登录"); }
    return r.json();
  },
  async post(url, body) {
    const r = await fetch(url, {
      method: "POST", credentials: "same-origin",
      headers: this.headers({ "Content-Type": "application/json" }),
      body: JSON.stringify(body || {})
    });
    const data = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(data.error || data.reason || data.reject_reason || ("HTTP " + r.status));
    return data;
  },
  async api(method, url, body) {
    if (method === "GET") return this.get(url);
    const data = await this.post(url, body);
    if (data.token) this.setToken(data.token);
    return data;
  },
  renderTable(el, rows, prefer, opts) {
    if (!el) return;
    if (!rows || !rows.length) { el.innerHTML = "<p class=\"muted\">暂无数据</p>"; return; }
    const keys = prefer && prefer.length ? [...new Set([...prefer, ...Object.keys(rows[0])])] : Object.keys(rows[0]);
    el.innerHTML = "<table><thead><tr>" + keys.map(k => "<th>" + this.esc(k) + "</th>").join("") + "</tr></thead><tbody>" +
      rows.map(r => "<tr>" + keys.map(k => {
        const custom = opts && typeof opts.cell === "function" ? opts.cell(k, r[k], r) : null;
        if (custom != null) return "<td>" + custom + "</td>";
        if (k === "status") return "<td>" + MF.chipForStatus(r[k]) + "</td>";
        return "<td>" + (r[k] == null ? "" : this.esc(r[k])) + "</td>";
      }).join("") + "</tr>").join("") + "</tbody></table>";
  },
  flash(msg, err) {
    const bar = document.getElementById("flash-bar");
    if (!bar) { alert(msg && msg.message ? msg.message : msg); return; }
    bar.classList.remove("hidden");
    bar.classList.toggle("err", !!err);
    bar.textContent = String(msg && msg.message ? msg.message : msg);
  },

  // ---- malframe-09：失败闭包互斥闸板（裁定词列表 / 放行盖章附页共用） ----
  zeroBadgeHtml(rec) {
    const z = (rec && rec.formal_zero_increase) || {};
    const ok = z.ok !== false;
    const n = z.failed_closure_formal_count ?? 0;
    return '<span class="zero-badge ' + (ok ? "zero-ok" : "zero-bad") + '" id="gate-zero-badge">' +
      "正式零增 · 失败闭包正式 +" + this.esc(n) + (ok ? "（对账通过）" : "（账实不符）") + "</span>";
  },
  gateSummaryHtml(rec) {
    const t = (rec && rec.totals) || {};
    const bad = (rec && rec.mismatches && rec.mismatches.length) || 0;
    return '<div class="gate-summary">' + this.zeroBadgeHtml(rec) +
      '<span class="chip lock">失败锁 ' + (t.failed_keys ?? 0) + "</span>" +
      '<span class="chip go">可推进 ' + (t.advanceable_keys ?? 0) + "</span>" +
      '<span class="chip ok">已签发 ' + (t.stamped_keys ?? 0) + "</span>" +
      '<span class="chip">影子放行 ' + (t.shadow_release_edges ?? 0) + "</span>" +
      '<span class="chip ' + (bad ? "warn" : "") + '">账实不符 ' + bad + "</span>" +
      "</div>";
  },
  // opts: { showStamp: bool, sealInputId: string }
  renderGateBoard(el, rec, opts) {
    if (!el) return;
    opts = opts || {};
    const showStamp = opts.showStamp !== false;
    const writer = this.isWriter();
    const keys = (rec && rec.keys) || [];
    if (!keys.length) { el.innerHTML = this.gateSummaryHtml(rec) + '<p class="muted">暂无裁定键。</p>'; return; }
    const rows = keys.map((k) => {
      const failed = !!k.failed;
      const stamped = k.lane === "stamped" || k.formal_release_count > 0;
      const edges = k.release_edges || [];
      const formalEdge = edges.find((e) => e.formal) || null;
      const draftEdge = edges.find((e) => !e.formal) || edges[0] || null;
      // —— 互斥口径：失败行只允许红锁态，绝不并写任何可放行/可回展绿徽 ——
      let stateCell, archiveCell, actionCell;
      if (failed) {
        stateCell = '<span class="chip lock">🔒 失败锁</span><span class="gate-state-note">裁定词「' + this.esc(k.verdict) + '」</span>';
        archiveCell = '<span class="chip warn">不可回展</span><span class="gate-state-note">归档回看同拒</span>';
        actionCell = '<div class="gate-reason">放行拒因：' + this.esc(k.reject_reason || k.lock_reason || "裁定失败，整笔打回") + "</div>" +
          (showStamp
            ? '<button type="button" class="stamp-btn" disabled title="失败锁落下，盖章入口整笔打回">失败锁 · 禁止盖章</button>'
            : '<span class="chip lock">盖章入口整笔打回</span>');
      } else if (stamped) {
        stateCell = '<span class="chip ok">已签发</span><span class="gate-state-note">现行已盖章</span>';
        archiveCell = (k.replayable ? '<span class="chip ok">可回展</span>' : '<span class="chip">链路缺失</span>');
        actionCell = '<div class="gate-edge">' + this.esc(formalEdge ? (formalEdge.rel_no + " / " + formalEdge.seal) : "正式边已存在") + "</div>" +
          (showStamp ? '<button type="button" class="stamp-btn" disabled title="同键已正式盖章，不得重复点盖">已盖章 · 现行</button>' : '<span class="chip ok">放行现行</span>');
      } else {
        stateCell = '<span class="chip go">可推进</span><span class="gate-state-note">裁定词「' + this.esc(k.verdict) + "」通过</span>";
        archiveCell = (k.replayable ? '<span class="chip ok">可回展</span>' : '<span class="chip">链路缺失</span>');
        const relId = draftEdge ? draftEdge.rel_id : "";
        const edgeTxt = edges.length
          ? this.esc((draftEdge ? draftEdge.rel_no : "") + "（草稿边，待盖章）")
          : "尚无放行边（盖章时建边）";
        actionCell = '<div class="gate-edge">' + edgeTxt + "</div>" +
          (showStamp
            ? '<button type="button" class="stamp-btn" data-rpt="' + this.esc(k.rpt_no) + '" data-rel-id="' + this.esc(relId || "") + '"' +
              (writer ? "" : " disabled") + '>盖章放行</button>'
            : '<span class="chip go">可放行</span>');
      }
      const edgeSummary = edges.length
        ? edges.map((e) => (e.formal ? '<span class="chip ok">' + this.esc(e.rel_no) + "·正式</span>"
                                        : '<span class="chip">' + this.esc(e.rel_no) + "·影子</span>")).join(" ")
        : '<span class="muted">无挂靠边</span>';
      const mismatch = (k.mismatches || []).length
        ? '<div class="gate-mismatch">⚠ ' + this.esc(k.mismatches.map((m) => m.text).join("；")) + "</div>"
        : "";
      return '<tr class="gate-row ' + (failed ? "gate-locked" : stamped ? "gate-stamped" : "gate-go") + '">' +
        "<td class=\"gate-key\">" + this.esc(k.rpt_no) + "</td>" +
        "<td>" + this.esc(k.verdict || "") + '</td>' +
        "<td>" + stateCell + "</td>" +
        "<td>" + edgeSummary + "</td>" +
        "<td>" + archiveCell + "</td>" +
        '<td class="gate-action">' + actionCell + mismatch + "</td>" +
        "</tr>";
    }).join("");
    el.innerHTML = this.gateSummaryHtml(rec) +
      '<div class="gate-table-wrap"><table class="gate-table"><thead><tr>' +
      "<th>裁定键(rpt_no)</th><th>裁定词</th><th>放行边现行态（互斥）</th><th>放行挂靠边</th>" +
      "<th>归档回看进度（互斥）</th><th>放行拒因 / 盖章席</th>" +
      "</tr></thead><tbody>" + rows + "</tbody></table></div>";
  },
  // 归档回看对账板（以归档行为锚）。
  renderReviewBoard(el, data) {
    if (!el) return;
    const rec = data && data.reconcile ? data.reconcile : null;
    const items = (data && data.items) || [];
    const summary = data && data.summary ? data.summary : {};
    const rows = items.map((i) => {
      const locked = !!i.failure_lock || i.review_state === "失败锁定";
      let stateCell;
      if (locked) {
        stateCell = '<span class="chip lock">🔒 失败锁</span> <span class="chip warn">不可回展</span>' +
          '<span class="gate-state-note">对账拒绝 · 不得刷成可回展假绿</span>';
      } else if (i.review_state === "可回展") {
        stateCell = '<span class="chip ok">可回展</span>';
      } else if (i.review_state === "待裁定") {
        stateCell = '<span class="chip">待裁定</span>';
      } else {
        stateCell = '<span class="chip">链路缺失</span>';
      }
      const gateBadge = locked
        ? '<span class="chip warn">失败徽 / 可回展禁并写</span>'
        : (i.verdict_state === "通过" ? '<span class="chip go">裁定通过 · 可推进</span>'
          : '<span class="chip">' + this.esc(i.verdict_state || "无裁定") + "</span>");
      const reason = locked && i.reject_reason
        ? '<div class="gate-reason">放行拒因：' + this.esc(i.reject_reason) + "</div>"
        : (i.formal_release_count ? '<div class="gate-edge">正式放行边 ' + i.formal_release_count + " 条（账实一致）</div>" : "");
      return '<tr class="gate-row ' + (locked ? "gate-locked" : i.replayable ? "gate-go" : "") + '">' +
        "<td>" + this.esc(i.arc_no || "") + '<div class="muted">' + this.esc(i.job_no || "") + "</div></td>" +
        "<td>" + this.esc(i.rpt_no || "—") + '<div class="muted">chk=' + this.esc(i.chk_no || "—") + "</div></td>" +
        "<td>" + this.esc(i.verdict || "—") + "</td>" +
        "<td>" + stateCell + "</td>" +
        "<td>" + gateBadge + "</td>" +
        '<td class="gate-action">' + reason + "</td>" +
        "</tr>";
    }).join("");
    const zero = rec ? this.zeroBadgeHtml(rec) : '<span class="zero-badge">正式零增 · 加载中</span>';
    el.innerHTML = '<div class="gate-summary">' + zero +
      '<span class="chip lock">失败锁定 ' + (summary.locked ?? 0) + "</span>" +
      '<span class="chip ok">可回展 ' + (summary.replayable ?? 0) + "</span>" +
      '<span class="chip">链路缺失 ' + (summary.missing_chain ?? 0) + "</span>" +
      '<span class="chip ' + ((data && data.reconcile_ok === false) ? "warn" : "") + '">三账对账 ' +
        (data && data.reconcile_ok === false ? "不一致" : "一致") + "</span></div>" +
      '<div class="gate-table-wrap"><table class="gate-table"><thead><tr>' +
      "<th>归档单</th><th>裁定/校验链</th><th>裁定词</th><th>归档回看进度</th><th>同键放行现行</th><th>对账说明</th>" +
      "</tr></thead><tbody>" + (rows || '<tr><td colspan="6" class="muted">暂无归档记录</td></tr>') +
      "</tbody></table></div>";
  }
};
MF.wireChrome();
