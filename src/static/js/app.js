/* ==========================================================================
   员工信息管理系统 · 前端交互逻辑
   纯原生 ES6+，无外部依赖；所有业务数据均来自真实 Flask JSON API
   ========================================================================== */
(() => {
  "use strict";

  // ---------------- 全局状态 ----------------
  const state = {
    view: "employees",
    departments: [],
    filters: {
      page: 1,
      size: 20,
      dept_id: "",
      hire_from: "",
      hire_to: "",
      desc: "0",
      include_deleted: false,
    },
    listData: { items: [], total: 0, page: 1, size: 20 },
    statsMode: "materialized",
    detailEmpNo: null,
    detailEmployee: null,
    modalMode: "create", // "create" | "edit"
    editingEmpNo: null,
    editingVersion: null,
    editingOriginal: null,
    confirmAction: null,
    asyncPollTimer: null,
    pollTicket: 0,
    listTicket: 0,
    editTicket: 0,
    editSubmitting: false,
    originalProjects: new WeakMap(),
  };

  const ACTION_LABELS = {
    create: "新增员工",
    update: "更新档案",
    transfer: "部门调岗",
    salary_change: "薪资调整",
    resign: "办理离职",
    reinstate: "办理复职",
    delete: "软删除",
    restore: "恢复记录",
  };

  const VIEW_META = {
    employees: {
      title: "员工档案管理",
      source: "读源：MongoDB 宽表 · 写源：MySQL 权威库",
    },
    stats: {
      title: "部门薪资统计",
      source: "读源：MongoDB 聚合与物化视图（不依赖 MySQL 在线）",
    },
    sync: {
      title: "同步与对账监控",
      source: "只读核对 MySQL 权威库、Outbox 队列与 MongoDB 派生库",
    },
  };

  // ---------------- DOM 工具 ----------------
  const $ = (id) => document.getElementById(id);

  function escapeHtml(value) {
    return String(value ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function formatMoney(val) {
    if (val === null || val === undefined || val === "") return "—";
    const num = Number(val);
    if (!Number.isFinite(num)) return escapeHtml(val);
    return "¥" + num.toLocaleString("zh-CN", {
      minimumFractionDigits: 2,
      maximumFractionDigits: 2,
    });
  }

  function formatDateTime(val) {
    if (!val) return "—";
    const d = new Date(val);
    if (Number.isNaN(d.getTime())) return String(val);
    const pad = (n) => String(n).padStart(2, "0");
    return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
  }

  function todayIso() {
    const d = new Date();
    const pad = (n) => String(n).padStart(2, "0");
    return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
  }

  function showToast(message, type = "info") {
    const container = $("toastContainer");
    const el = document.createElement("div");
    el.className = `toast ${type}`;
    el.textContent = message;
    container.appendChild(el);
    setTimeout(() => {
      el.remove();
    }, 3600);
  }

  // ---------------- 统一 API 请求 ----------------
  async function apiRequest(url, options = {}) {
    const opts = {
      method: options.method || "GET",
      headers: { Accept: "application/json", ...(options.headers || {}) },
    };
    if (options.body !== undefined) {
      opts.headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(options.body);
    }

    let resp;
    try {
      resp = await fetch(url, opts);
    } catch (err) {
      const netErr = new Error("网络请求失败，请检查后端服务是否正常运行");
      netErr.status = 0;
      throw netErr;
    }

    let data = null;
    try {
      data = await resp.json();
    } catch {
      data = null;
    }

    if (!resp.ok) {
      const err = new Error((data && data.message) || `请求失败（HTTP ${resp.status}）`);
      err.status = resp.status;
      err.payload = data;
      throw err;
    }
    return data;
  }

  // ---------------- 视图切换 ----------------
  function switchView(viewName) {
    if (!VIEW_META[viewName]) return;
    state.view = viewName;

    document.querySelectorAll(".nav-item").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.view === viewName);
    });
    document.querySelectorAll(".view-section").forEach((sec) => {
      sec.classList.toggle("active", sec.id === `view-${viewName}`);
    });

    $("pageTitle").textContent = VIEW_META[viewName].title;
    $("pageSourcePill").textContent = VIEW_META[viewName].source;

    if (viewName === "employees") {
      loadEmployees();
      loadOverviewStats();
    } else if (viewName === "stats") {
      loadDepartmentStats();
    } else if (viewName === "sync") {
      loadReconcileAndLogs();
    }
  }

  // ---------------- Outbox 状态与异步追平 ----------------
  async function refreshOutboxStatus() {
    try {
      const data = await apiRequest("/api/outbox/status");
      const { pending, done, failed } = data;
      $("sbPending").textContent = pending;
      $("sbDone").textContent = done;
      $("sbFailed").textContent = failed;

      let dotClass = "ok";
      let title = "双库同步正常";
      if (failed > 0) {
        dotClass = "err";
        title = `存在 ${failed} 条失败事件`;
      } else if (pending > 0) {
        dotClass = "warn";
        title = `正在异步投影（${pending}）`;
      }

      $("sidebarSyncDot").className = `status-dot ${dotClass}`;
      $("topbarSyncDot").className = `status-dot ${dotClass}`;
      $("sidebarSyncTitle").textContent = title;
      $("topbarOutboxText").textContent = `Outbox：待投递 ${pending} · 已完成 ${done} · 失败 ${failed}`;

      $("kpiOutboxSummary").textContent = failed > 0
        ? `失败 ${failed}`
        : pending > 0
          ? `同步中 ${pending}`
          : `已追平 (${done})`;
      $("kpiOutboxSub").textContent = failed > 0
        ? "需人工排查并受控重放"
        : pending > 0
          ? "Worker 正在消费 Outbox 事件"
          : `PENDING 0 · FAILED 0`;

      return data;
    } catch {
      $("sidebarSyncDot").className = "status-dot err";
      $("topbarSyncDot").className = "status-dot err";
      $("sidebarSyncTitle").textContent = "Outbox 状态不可达";
      $("topbarOutboxText").textContent = "Outbox 状态获取失败";
      return null;
    }
  }

  function startAsyncProjectionWatch(hintText) {
    if (state.asyncPollTimer) {
      clearTimeout(state.asyncPollTimer);
      state.asyncPollTimer = null;
    }
    $("asyncBannerText").textContent = hintText || "变更已写入 MySQL 权威库并生成 Outbox 事件，正在等待 Worker 异步投影至 MongoDB…";
    $("asyncBanner").classList.remove("hidden");

    const ticket = ++state.pollTicket;
    let attempts = 0;
    const poll = async () => {
      attempts += 1;
      const status = await refreshOutboxStatus();
      if (ticket !== state.pollTicket) return;
      if (status && status.failed > 0) {
        $("asyncBannerText").textContent = "权威库已提交，但队列含失败事件，不能确认本次投影完成。请查看同步与对账。";
        await refreshActiveViewAfterWrite();
        return;
      }
      if (status && status.pending === 0 && status.failed === 0) {
        $("asyncBanner").classList.add("hidden");
        await refreshActiveViewAfterWrite();
        return;
      }
      if (attempts >= 12) {
        $("asyncBannerText").textContent = "权威库已提交，尚未确认投影完成。请检查 Worker 和同步状态后刷新。";
        await refreshActiveViewAfterWrite();
        return;
      }
      state.asyncPollTimer = setTimeout(poll, 250);
    };
    state.asyncPollTimer = setTimeout(poll, 220);
  }

  async function refreshActiveViewAfterWrite() {
    await Promise.all([
      loadEmployees(),
      loadOverviewStats(),
      state.view === "stats" ? loadDepartmentStats() : Promise.resolve(),
      state.view === "sync" ? loadReconcileAndLogs() : Promise.resolve(),
    ]);
    if (state.detailEmpNo && !$("detailDrawer").classList.contains("hidden")) {
      loadEmployeeDetail(state.detailEmpNo, { silentOn404: true });
    }
  }

  // ---------------- 部门主数据 ----------------
  async function loadDepartments() {
    try {
      const list = await apiRequest("/api/departments");
      state.departments = Array.isArray(list) ? list : [];
      $("kpiDeptCount").textContent = state.departments.length;

      const filterSelect = $("filterDept");
      const currentFilter = filterSelect.value;
      filterSelect.innerHTML = `<option value="">全部部门</option>` + state.departments
        .map((d) => `<option value="${escapeHtml(d.dept_id)}">${escapeHtml(d.dept_id)} · ${escapeHtml(d.name)}</option>`)
        .join("");
      filterSelect.value = currentFilter;

      const formSelect = $("fDept");
      formSelect.innerHTML = state.departments
        .map((d) => `<option value="${escapeHtml(d.dept_id)}">${escapeHtml(d.dept_id)} · ${escapeHtml(d.name)}（负责人：${escapeHtml(d.manager || "未设")}）</option>`)
        .join("");
    } catch (err) {
      showToast(`加载部门列表失败：${err.message}`, "error");
    }
  }

  async function loadOverviewStats() {
    try {
      const res = await apiRequest("/api/departments/stats");
      const totalActive = (res.items || []).reduce((acc, item) => acc + (Number(item.count) || 0), 0);
      $("kpiActiveTotal").textContent = totalActive;
    } catch {
      $("kpiActiveTotal").textContent = "—";
    }
  }

  // ---------------- 员工列表（F1） ----------------
  async function loadEmployees() {
    const ticket = ++state.listTicket;
    const tbody = $("employeeTbody");
    const errBox = $("filterError");
    errBox.classList.add("hidden");

    tbody.innerHTML = `<tr><td colspan="8" class="table-placeholder">正在从 MongoDB 宽表加载数据…</td></tr>`;

    const params = new URLSearchParams();
    params.set("page", String(state.filters.page));
    params.set("size", String(state.filters.size));
    params.set("sort", "emp_no");
    params.set("desc", state.filters.desc);
    if (state.filters.dept_id) params.set("dept_id", state.filters.dept_id);
    if (state.filters.hire_from) params.set("hire_from", state.filters.hire_from);
    if (state.filters.hire_to) params.set("hire_to", state.filters.hire_to);
    if (state.filters.include_deleted) params.set("include_deleted", "1");

    try {
      const data = await apiRequest(`/api/employees?${params.toString()}`);
      if (ticket !== state.listTicket) return;
      state.listData = data;
      $("kpiMatched").textContent = data.total;
      renderEmployeeTable(data);
      renderPagination(data);
    } catch (err) {
      if (ticket !== state.listTicket) return;
      errBox.textContent = `筛选查询失败：${err.message}`;
      errBox.classList.remove("hidden");
      tbody.innerHTML = `<tr><td colspan="8" class="table-placeholder">
        <div>无法加载员工列表：${escapeHtml(err.message)}</div>
        <div style="margin-top:10px;"><button type="button" class="btn btn-secondary btn-sm" id="btnRetryList">重试</button></div>
      </td></tr>`;
      const retryBtn = $("btnRetryList");
      if (retryBtn) retryBtn.addEventListener("click", loadEmployees);
    }
  }

  function renderStatusBadge(item) {
    if (item.deleted === 1) {
      const orig = item.status === "resigned" ? "原离职" : "原在职";
      return `<span class="badge badge-deleted">已软删除</span><span class="badge-sub">${orig}</span>`;
    }
    if (item.status === "resigned") {
      return `<span class="badge badge-resigned">离职</span>`;
    }
    return `<span class="badge badge-active">在职</span>`;
  }

  function renderEmployeeTable(data) {
    const tbody = $("employeeTbody");
    const items = data.items || [];
    const totalPages = Math.max(1, Math.ceil((data.total || 0) / (data.size || 20)));
    $("tableMeta").textContent = `共 ${data.total} 条匹配记录 · 当前第 ${data.page} / ${totalPages} 页（每页 ${data.size} 条）`;

    if (items.length === 0) {
      const hasFilter = Boolean(state.filters.dept_id || state.filters.hire_from || state.filters.hire_to);
      tbody.innerHTML = `<tr><td colspan="8" class="table-placeholder">
        <div style="font-weight:600;color:#334155;">${hasFilter ? "当前筛选条件下没有匹配的员工记录" : "暂无员工数据"}</div>
        <div style="margin-top:6px;font-size:12px;">${hasFilter ? "可尝试放宽部门或入职日期条件，或点击“重置”。" : "点击右上角“新增员工”录入第一条员工档案。"}</div>
      </td></tr>`;
      return;
    }

    tbody.innerHTML = items.map((item) => {
      const deleted = item.deleted === 1;
      const empNo = escapeHtml(item.emp_no);
      const name = escapeHtml(item.name);
      const deptText = `${escapeHtml(item.dept_name || item.dept_id)} <span class="badge-sub mono">${escapeHtml(item.dept_id)}</span>`;
      const empCell = deleted
        ? `<span class="emp-link disabled mono" title="已软删除记录不可查看常规详情">${empNo}</span>`
        : `<button type="button" class="emp-link" data-action="detail" data-emp="${empNo}">${empNo}</button>`;

      const actionsHtml = deleted
        ? `<button type="button" class="link-action success" data-action="restore" data-emp="${empNo}" data-ver="${escapeHtml(item.version)}" data-name="${name}">恢复记录</button>`
        : `
          <button type="button" class="link-action" data-action="detail" data-emp="${empNo}">详情</button>
          <button type="button" class="link-action" data-action="edit" data-emp="${empNo}">编辑</button>
          ${item.status === "active"
            ? `<button type="button" class="link-action warn" data-action="resign" data-emp="${empNo}" data-ver="${escapeHtml(item.version)}" data-name="${name}">离职</button>`
            : `<button type="button" class="link-action success" data-action="reinstate" data-emp="${empNo}" data-ver="${escapeHtml(item.version)}" data-name="${name}">复职</button>`
          }
          <button type="button" class="link-action danger" data-action="delete" data-emp="${empNo}" data-ver="${escapeHtml(item.version)}" data-name="${name}">软删除</button>
        `;

      return `
        <tr class="${deleted ? "row-deleted" : ""}">
          <td>${empCell}</td>
          <td><strong>${name}</strong></td>
          <td>${deptText}</td>
          <td class="num mono">${formatMoney(item.salary)}</td>
          <td class="mono">${escapeHtml(item.hire_date)}</td>
          <td>${renderStatusBadge(item)}</td>
          <td><span class="ver-pill mono">v${escapeHtml(item.version)}</span></td>
          <td><div class="row-actions">${actionsHtml}</div></td>
        </tr>
      `;
    }).join("");
  }

  function renderPagination(data) {
    const total = data.total || 0;
    const page = data.page || 1;
    const size = data.size || 20;
    const totalPages = Math.max(1, Math.ceil(total / size));

    $("paginationInfo").textContent = `共 ${total} 条 · 第 ${page} / ${totalPages} 页`;

    const controls = $("paginationControls");
    const buttons = [];

    buttons.push(`<button type="button" class="page-btn" data-page="1" ${page <= 1 ? "disabled" : ""}>首页</button>`);
    buttons.push(`<button type="button" class="page-btn" data-page="${page - 1}" ${page <= 1 ? "disabled" : ""}>上一页</button>`);

    const start = Math.max(1, page - 2);
    const end = Math.min(totalPages, start + 4);
    for (let p = start; p <= end; p += 1) {
      buttons.push(`<button type="button" class="page-btn ${p === page ? "active" : ""}" data-page="${p}">${p}</button>`);
    }

    buttons.push(`<button type="button" class="page-btn" data-page="${page + 1}" ${page >= totalPages ? "disabled" : ""}>下一页</button>`);
    buttons.push(`<button type="button" class="page-btn" data-page="${totalPages}" ${page >= totalPages ? "disabled" : ""}>末页</button>`);

    controls.innerHTML = buttons.join("");
  }

  // ---------------- 员工详情抽屉（F2 + 薪资流水 + 投影日志） ----------------
  function openDetailDrawer(empNo) {
    state.detailEmpNo = empNo;
    $("detailBackdrop").classList.remove("hidden");
    $("detailDrawer").classList.remove("hidden");
    switchDetailTab("profile");
    loadEmployeeDetail(empNo);
  }

  function closeDetailDrawer() {
    state.detailEmpNo = null;
    state.detailEmployee = null;
    $("detailBackdrop").classList.add("hidden");
    $("detailDrawer").classList.add("hidden");
  }

  function switchDetailTab(tabName) {
    document.querySelectorAll(".tab-btn").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.detailTab === tabName);
    });
    document.querySelectorAll(".tab-pane").forEach((pane) => {
      pane.classList.toggle("active", pane.id === `detail-tab-${tabName}`);
    });
    if (tabName === "salary" && state.detailEmpNo) {
      loadSalaryChanges(state.detailEmpNo);
    } else if (tabName === "logs" && state.detailEmpNo) {
      loadEmployeeLogs(state.detailEmpNo);
    }
  }

  async function loadEmployeeDetail(empNo, { silentOn404 = false } = {}) {
    $("detailLoading").classList.remove("hidden");
    $("detailError").classList.add("hidden");
    $("detailName").textContent = "加载中…";
    $("detailEmpNo").textContent = empNo;

    try {
      const emp = await apiRequest(`/api/employees/${encodeURIComponent(empNo)}`);
      if (state.detailEmpNo !== empNo) return;
      state.detailEmployee = emp;
      $("detailLoading").classList.add("hidden");
      renderDetailContent(emp);
      loadSalaryChanges(empNo);
      loadEmployeeLogs(empNo);
    } catch (err) {
      if (state.detailEmpNo !== empNo) return;
      $("detailLoading").classList.add("hidden");
      if (silentOn404 && err.status === 404) {
        closeDetailDrawer();
        return;
      }
      $("detailError").textContent = `加载详情失败：${err.message}`;
      $("detailError").classList.remove("hidden");
    }
  }

  function renderDetailContent(emp) {
    $("detailName").textContent = emp.name;
    $("detailEmpNo").textContent = emp.emp_no;
    $("detailStatusBadge").className = `badge ${emp.status === "active" ? "badge-active" : "badge-resigned"}`;
    $("detailStatusBadge").textContent = emp.status === "active" ? "在职" : "离职";
    $("detailSubMeta").textContent = `${emp.dept_name || emp.dept_id}（${emp.dept_id}） · 当前版本 v${emp.version} · 更新于 ${formatDateTime(emp.updated_at)}`;

    $("detailInfoGrid").innerHTML = `
      <div class="info-item">
        <div class="info-item-label">工号（业务主键）</div>
        <div class="info-item-value mono">${escapeHtml(emp.emp_no)}</div>
      </div>
      <div class="info-item">
        <div class="info-item-label">所属部门</div>
        <div class="info-item-value">${escapeHtml(emp.dept_name || emp.dept_id)} <span class="badge-sub mono">${escapeHtml(emp.dept_id)}</span></div>
      </div>
      <div class="info-item">
        <div class="info-item-label">当前薪资</div>
        <div class="info-item-value mono">${formatMoney(emp.salary)}</div>
      </div>
      <div class="info-item">
        <div class="info-item-label">入职日期</div>
        <div class="info-item-value mono">${escapeHtml(emp.hire_date)}</div>
      </div>
      <div class="info-item">
        <div class="info-item-label">业务状态</div>
        <div class="info-item-value">${emp.status === "active" ? "在职（active）" : "离职（resigned）"}</div>
      </div>
      <div class="info-item">
        <div class="info-item-label">乐观锁版本</div>
        <div class="info-item-value mono">v${escapeHtml(emp.version)}</div>
      </div>
    `;

    const profile = emp.profile && typeof emp.profile === "object" ? emp.profile : {};

    // 技能
    const skills = Array.isArray(profile.skills) ? profile.skills.filter(Boolean) : [];
    $("detailSkills").innerHTML = skills.length
      ? skills.map((s) => `<span class="tag-chip">${escapeHtml(s)}</span>`).join("")
      : `<span class="empty-muted">暂无技能记录（该字段未填写或为空）</span>`;

    // 项目
    const projects = Array.isArray(profile.projects) ? profile.projects.filter(Boolean) : [];
    $("detailProjects").innerHTML = projects.length
      ? projects.map((proj) => {
          if (typeof proj === "string") {
            return `<div class="project-card"><div class="project-card-title">${escapeHtml(proj)}</div></div>`;
          }
          const title = proj.name || proj.title || "未命名项目";
          const metaParts = [];
          if (proj.role) metaParts.push(`角色：${proj.role}`);
          if (proj.period) metaParts.push(`周期：${proj.period}`);
          if (proj.description) metaParts.push(proj.description);
          Object.keys(proj).forEach((k) => {
            if (!["name", "title", "role", "period", "description"].includes(k) && proj[k]) {
              metaParts.push(`${k}：${typeof proj[k] === "object" ? JSON.stringify(proj[k]) : proj[k]}`);
            }
          });
          return `
            <div class="project-card">
              <div class="project-card-title">${escapeHtml(title)}</div>
              ${metaParts.length ? `<div class="project-card-meta">${escapeHtml(metaParts.join(" · "))}</div>` : ""}
            </div>
          `;
        }).join("")
      : `<span class="empty-muted">暂无项目经历</span>`;

    // 证书
    const certs = Array.isArray(profile.certificates) ? profile.certificates.filter(Boolean) : [];
    $("detailCertificates").innerHTML = certs.length
      ? certs.map((c) => `<span class="tag-chip cert">${escapeHtml(c)}</span>`).join("")
      : `<span class="empty-muted">暂无证书记录</span>`;

    // 其他扩展属性
    const extraKeys = Object.keys(profile).filter((k) => !["skills", "projects", "certificates"].includes(k));
    if (extraKeys.length) {
      $("detailExtraProfileBlock").classList.remove("hidden");
      $("detailExtraProfile").innerHTML = extraKeys.map((k) => {
        const val = typeof profile[k] === "object" ? JSON.stringify(profile[k]) : String(profile[k]);
        return `<div><strong>${escapeHtml(k)}：</strong><span class="mono">${escapeHtml(val)}</span></div>`;
      }).join("");
    } else {
      $("detailExtraProfileBlock").classList.add("hidden");
    }

    // 底部按钮状态
    const toggleBtn = $("btnDetailToggleStatus");
    toggleBtn.textContent = emp.status === "active" ? "办理离职" : "办理复职";
  }

  async function loadSalaryChanges(empNo) {
    const tbody = $("detailSalaryTbody");
    tbody.innerHTML = `<tr><td colspan="6" class="table-placeholder">正在加载薪资流水…</td></tr>`;
    try {
      const data = await apiRequest(`/api/employees/${encodeURIComponent(empNo)}/salary-changes`);
      if (state.detailEmpNo !== empNo) return;
      const items = data.items || [];
      if (!items.length) {
        tbody.innerHTML = `<tr><td colspan="6" class="table-placeholder">暂无薪资变更记录</td></tr>`;
        return;
      }
      tbody.innerHTML = items.map((row) => {
        const diffCents = Math.round(Number(row.new_salary) * 100) - Math.round(Number(row.old_salary) * 100);
        const diffYuan = (diffCents / 100).toFixed(2);
        const diffClass = diffCents > 0 ? "delta-pos" : diffCents < 0 ? "delta-neg" : "";
        const diffSign = diffCents > 0 ? "+" : "";
        return `
          <tr>
            <td class="mono">#${escapeHtml(row.change_id)}</td>
            <td class="num mono">${formatMoney(row.old_salary)}</td>
            <td class="num mono">${formatMoney(row.new_salary)}</td>
            <td class="num mono ${diffClass}">${diffSign}${diffYuan}</td>
            <td><code>${escapeHtml(row.operator)}</code></td>
            <td class="mono">${escapeHtml(formatDateTime(row.changed_at))}</td>
          </tr>
        `;
      }).join("");
    } catch (err) {
      if (state.detailEmpNo !== empNo) return;
      tbody.innerHTML = `<tr><td colspan="6" class="table-placeholder">加载薪资流水失败：${escapeHtml(err.message)}</td></tr>`;
    }
  }

  function summarizeLogDiff(log) {
    const before = log.before;
    const after = log.after;
    if (!before && after) {
      return `录入档案：${after.name}，部门 ${after.dept_name || after.dept_id}，薪资 ${formatMoney(after.salary)}`;
    }
    if (!before || !after) return "已记录状态快照";
    const diffs = [];
    if (before.name !== after.name) diffs.push(`姓名 ${before.name} → ${after.name}`);
    if (before.dept_id !== after.dept_id) diffs.push(`部门 ${before.dept_name || before.dept_id} → ${after.dept_name || after.dept_id}`);
    if (before.salary !== after.salary) diffs.push(`薪资 ${formatMoney(before.salary)} → ${formatMoney(after.salary)}`);
    if (before.status !== after.status) diffs.push(`状态 ${before.status} → ${after.status}`);
    if (before.deleted !== after.deleted) diffs.push(after.deleted ? "执行软删除" : "恢复软删除记录");
    if (JSON.stringify(before.profile || null) !== JSON.stringify(after.profile || null)) {
      diffs.push("更新弹性档案");
    }
    return diffs.length ? diffs.join("；") : `版本更新至 v${after.version}`;
  }

  async function loadEmployeeLogs(empNo) {
    const container = $("detailLogsList");
    container.innerHTML = `<div class="drawer-state">正在加载操作日志…</div>`;
    try {
      const data = await apiRequest(`/api/operation-logs?emp_no=${encodeURIComponent(empNo)}&limit=30`);
      if (state.detailEmpNo !== empNo) return;
      const items = data.items || [];
      if (!items.length) {
        container.innerHTML = `<div class="drawer-state">暂无投影操作日志</div>`;
        return;
      }
      container.innerHTML = items.map((log) => `
        <div class="timeline-item">
          <div class="timeline-head">
            <strong>${escapeHtml(ACTION_LABELS[log.action] || log.action)}</strong>
            <span class="muted-text mono">${escapeHtml(formatDateTime(log.created_at))}</span>
          </div>
          <div class="timeline-body">
            ${escapeHtml(summarizeLogDiff(log))} · 操作者：<code>${escapeHtml(log.operator)}</code>
          </div>
        </div>
      `).join("");
    } catch (err) {
      if (state.detailEmpNo !== empNo) return;
      container.innerHTML = `<div class="inline-alert error">加载操作日志失败：${escapeHtml(err.message)}</div>`;
    }
  }

  // ---------------- 新增 / 编辑弹窗（F3 + F4 + 409 冲突） ----------------
  function addProjectRow(name = "", role = "", original) {
    const container = $("projectRows");
    const row = document.createElement("div");
    row.className = "project-editor-row";
    row.innerHTML = `
      <input type="text" class="proj-name" placeholder="项目名称（例如：双库对账平台）" value="${escapeHtml(name)}">
      <input type="text" class="proj-role" placeholder="角色或说明（可选）" value="${escapeHtml(role)}">
      <button type="button" class="btn btn-ghost btn-xs btn-remove-proj" title="移除项目">移除</button>
    `;
    row.querySelector(".btn-remove-proj").addEventListener("click", () => row.remove());
    state.originalProjects.set(row, { name, role, original });
    container.appendChild(row);
  }

  function resetModalBanners() {
    $("conflictBanner").classList.add("hidden");
    $("formErrorBanner").classList.add("hidden");
    $("formErrorBanner").textContent = "";
  }

  function openCreateModal() {
    if (state.editSubmitting) return;
    ++state.editTicket;
    $("btnSubmitEmployee").disabled = false;
    state.modalMode = "create";
    state.editingEmpNo = null;
    state.editingVersion = null;
    state.editingOriginal = null;

    resetModalBanners();
    $("employeeModalTitle").textContent = "新增员工";
    $("employeeModalSub").textContent = "写入 MySQL 权威库并在同一事务中生成 Outbox 事件";
    $("hireDateGroup").classList.remove("hidden");
    $("statusGroup").classList.add("hidden");
    $("modalVersionPill").classList.add("hidden");
    $("fSalaryHint").textContent = "须大于 0，最多两位小数";
    $("btnSubmitEmployee").textContent = "确认新增";

    $("fName").value = "";
    if (state.departments.length) {
      $("fDept").value = state.departments[0].dept_id;
    }
    $("fSalary").value = "";
    $("fHireDate").value = todayIso();
    $("fSkills").value = "";
    $("fCertificates").value = "";
    $("projectRows").innerHTML = "";

    $("employeeModalBackdrop").classList.remove("hidden");
    $("fName").focus();
  }

  async function openEditModal(empNo) {
    if (state.editSubmitting) return;
    state.modalMode = "edit";
    state.editingEmpNo = empNo;
    resetModalBanners();

    $("employeeModalTitle").textContent = `编辑员工 · ${empNo}`;
    $("employeeModalSub").textContent = "支持修改姓名、调岗、调薪（自动记薪资流水）、变更在职状态及弹性档案";
    $("hireDateGroup").classList.add("hidden");
    $("statusGroup").classList.remove("hidden");
    $("modalVersionPill").classList.remove("hidden");
    $("btnSubmitEmployee").textContent = "保存修改";
    $("employeeModalBackdrop").classList.remove("hidden");

    await populateEditForm(empNo);
  }

  async function populateEditForm(empNo) {
    if (state.editSubmitting) return;
    const ticket = ++state.editTicket;
    const isCurrent = () => ticket === state.editTicket &&
      state.modalMode === "edit" && state.editingEmpNo === empNo;
    state.editingVersion = null;
    state.editingOriginal = null;
    $("btnSubmitEmployee").disabled = true;
    $("modalVersionText").textContent = "加载中…";
    resetModalBanners();
    try {
      const emp = await apiRequest(`/api/employees/${encodeURIComponent(empNo)}`);
      if (!isCurrent()) return;
      state.editingVersion = emp.version;
      state.editingOriginal = emp;

      $("modalVersionText").textContent = `v${emp.version}`;
      $("fName").value = emp.name || "";
      $("fDept").value = emp.dept_id || "";
      $("fSalary").value = emp.salary || "";
      $("fSalaryHint").textContent = `原薪资：${formatMoney(emp.salary)}（变更时将在 MySQL 生成薪资流水）`;
      $("fStatus").value = emp.status || "active";

      const profile = emp.profile && typeof emp.profile === "object" ? emp.profile : {};
      $("fSkills").value = Array.isArray(profile.skills) ? profile.skills.join(", ") : "";
      $("fCertificates").value = Array.isArray(profile.certificates) ? profile.certificates.join(", ") : "";

      $("projectRows").innerHTML = "";
      const projects = Array.isArray(profile.projects) ? profile.projects : [];
      projects.forEach((p) => {
        if (typeof p === "string") {
          addProjectRow(p, "", p);
        } else if (p && typeof p === "object") {
          addProjectRow(p.name || p.title || "", p.role || p.description || "", p);
        }
      });
      state.originalProfileForm = JSON.stringify(readProfileControls());
      $("btnSubmitEmployee").disabled = false;
    } catch (err) {
      if (!isCurrent()) return;
      $("formErrorBanner").textContent = `加载员工最新信息失败：${err.message}`;
      $("formErrorBanner").classList.remove("hidden");
    }
  }

  function closeEmployeeModal(force = false) {
    if (state.editSubmitting && force !== true) return;
    ++state.editTicket;
    $("employeeModalBackdrop").classList.add("hidden");
  }

  function parseCsvList(text) {
    return text
      .split(/[,，\n]/)
      .map((s) => s.trim())
      .filter(Boolean);
  }

  function readProfileControls() {
    return {
      skills: $("fSkills").value,
      certificates: $("fCertificates").value,
      projects: Array.from(document.querySelectorAll("#projectRows .project-editor-row"), (row) => [
        row.querySelector(".proj-name").value.trim(), row.querySelector(".proj-role").value.trim(),
      ]),
    };
  }

  function collectProfileFromForm() {
    const form = readProfileControls();
    const previous = state.modalMode === "edit" ? JSON.parse(state.originalProfileForm) : {};
    if (state.modalMode === "edit" && JSON.stringify(form) === state.originalProfileForm) return undefined;
    const profile = { ...(state.editingOriginal?.profile || {}) };
    for (const key of ["skills", "certificates"]) {
      if (form[key] !== previous[key]) {
        const list = parseCsvList(form[key]);
        if (list.length) profile[key] = list;
        else delete profile[key];
      }
    }
    if (JSON.stringify(form.projects) !== JSON.stringify(previous.projects)) {
      const rows = document.querySelectorAll("#projectRows .project-editor-row");
      const projects = form.projects.flatMap(([name, role], i) => {
        if (!name) return [];
        const prior = state.originalProjects.get(rows[i]);
        if (prior?.original !== undefined && name === prior.name && role === prior.role) return [prior.original];
        const project = { ...(typeof prior?.original === "object" ? prior.original : {}), name };
        if (role) project.role = role;
        else if (prior?.role) { delete project.role; delete project.description; }
        return [project];
      });
      if (projects.length) profile.projects = projects;
      else delete profile.projects;
    }
    return Object.keys(profile).length ? profile : null;
  }

  async function handleEmployeeSubmit(evt) {
    evt.preventDefault();
    if (state.editSubmitting || (state.modalMode === "edit" && !state.editingOriginal)) return;
    state.editSubmitting = true;
    resetModalBanners();

    const submitBtn = $("btnSubmitEmployee");
    submitBtn.disabled = true;

    try {
      const profile = collectProfileFromForm();
      if (state.modalMode === "create") {
        const payload = {
          name: $("fName").value.trim(),
          dept_id: $("fDept").value,
          salary: $("fSalary").value.trim(),
          hire_date: $("fHireDate").value.trim(),
          profile,
        };
        const res = await apiRequest("/api/employees", { method: "POST", body: payload });
        closeEmployeeModal(true);
        showToast(`员工 ${res.emp_no} 已写入权威库，正在异步投影`, "success");
        startAsyncProjectionWatch(`新增员工 ${res.emp_no} 已提交至 MySQL，正在等待 Worker 投影到 MongoDB…`);
      } else {
        const payload = {
          expected_version: state.editingVersion,
          name: $("fName").value.trim(),
          dept_id: $("fDept").value,
          salary: $("fSalary").value.trim(),
          status: $("fStatus").value,
          profile,
        };
        const res = await apiRequest(`/api/employees/${encodeURIComponent(state.editingEmpNo)}`, {
          method: "PUT",
          body: payload,
        });
        closeEmployeeModal(true);
        showToast(`员工 ${res.emp_no} 修改已提交（版本 v${res.after.version}）`, "success");
        startAsyncProjectionWatch(`员工 ${res.emp_no} 变更已写入 MySQL（v${res.after.version}），正在同步至 MongoDB…`);
      }
    } catch (err) {
      if (err.status === 409) {
        const latest = err.payload && err.payload.current_version;
        $("conflictMessage").textContent = latest !== undefined
          ? `您提交的版本为 v${state.editingVersion}，数据库最新版本已为 v${latest}。为防止覆盖他人修改，本次提交已被拒绝。请点击右侧“加载最新版本数据”后再重新保存。`
          : err.message;
        $("conflictBanner").classList.remove("hidden");
      } else {
        $("formErrorBanner").textContent = err.message;
        $("formErrorBanner").classList.remove("hidden");
      }
    } finally {
      state.editSubmitting = false;
      submitBtn.disabled = false;
    }
  }

  // ---------------- 确认操作弹窗（离职 / 复职 / 软删除 / 恢复） ----------------
  function openConfirm({ title, message, okText = "确认", danger = false, onConfirm }) {
    $("confirmTitle").textContent = title;
    $("confirmMessage").textContent = message;
    $("confirmError").classList.add("hidden");
    const okBtn = $("btnOkConfirm");
    okBtn.textContent = okText;
    okBtn.className = danger ? "btn btn-danger" : "btn btn-primary";
    okBtn.disabled = false;
    state.confirmAction = onConfirm;
    $("confirmBackdrop").classList.remove("hidden");
  }

  function closeConfirm() {
    $("confirmBackdrop").classList.add("hidden");
    state.confirmAction = null;
  }

  async function executeQuickStatusChange(empNo, version, targetStatus, name) {
    const label = targetStatus === "resigned" ? "办理离职" : "办理复职";
    const desc = targetStatus === "resigned"
      ? `确定为员工 ${name}（${empNo}）办理离职吗？离职后员工记录仍保留，但不再计入部门在职人数与薪资统计。`
      : `确定为员工 ${name}（${empNo}）办理复职吗？复职后状态将恢复为在职并重新纳入部门统计。`;

    openConfirm({
      title: label,
      message: desc,
      okText: `确认${label}`,
      danger: false,
      onConfirm: async () => {
        const res = await apiRequest(`/api/employees/${encodeURIComponent(empNo)}`, {
          method: "PUT",
          body: { expected_version: Number(version), status: targetStatus },
        });
        showToast(`员工 ${empNo} 已${label}（v${res.after.version}）`, "success");
        startAsyncProjectionWatch(`员工 ${empNo} 状态已更新为 ${targetStatus}，正在异步投影…`);
      },
    });
  }

  async function executeSoftDelete(empNo, version, name) {
    openConfirm({
      title: "确认软删除员工",
      message: `确定要软删除员工 ${name}（${empNo}）吗？软删除与离职状态相互独立：两库均保留历史数据，但默认列表和常规详情将隐藏该记录，且需恢复后才可继续编辑。`,
      okText: "确认软删除",
      danger: true,
      onConfirm: async () => {
        await apiRequest(`/api/employees/${encodeURIComponent(empNo)}`, {
          method: "DELETE",
          body: { expected_version: Number(version) },
        });
        if (state.detailEmpNo === empNo) {
          closeDetailDrawer();
        }
        showToast(`员工 ${empNo} 已软删除，可在勾选“包含已软删除”后恢复`, "warn");
        startAsyncProjectionWatch(`员工 ${empNo} 软删除事件已生成，正在同步至 MongoDB…`);
      },
    });
  }

  async function executeRestore(empNo, version, name) {
    openConfirm({
      title: "恢复软删除记录",
      message: `确定恢复员工 ${name}（${empNo}）的软删除标记吗？恢复操作仅取消删除标记，不会自动改变其原在职/离职状态。`,
      okText: "确认恢复",
      danger: false,
      onConfirm: async () => {
        await apiRequest(`/api/employees/${encodeURIComponent(empNo)}/restore`, {
          method: "POST",
          body: { expected_version: Number(version) },
        });
        showToast(`员工 ${empNo} 已恢复正常显示`, "success");
        startAsyncProjectionWatch(`员工 ${empNo} 恢复事件已写入 MySQL，正在同步至 MongoDB…`);
      },
    });
  }

  // ---------------- 部门统计视图（F6） ----------------
  async function loadDepartmentStats() {
    const tbody = $("statsTbody");
    const banner = $("statsCompareBanner");
    banner.classList.add("hidden");
    tbody.innerHTML = `<tr><td colspan="7" class="table-placeholder">正在从 MongoDB 加载统计数据…</td></tr>`;

    try {
      let items = [];
      let realtimeMap = null;

      if (state.statsMode === "materialized") {
        const res = await apiRequest("/api/departments/stats");
        items = res.items || [];
        $("stSourceLabel").textContent = "来源：MongoDB dept_stats 物化视图";
        $("statsExtraColHead").textContent = "物化刷新时间";
      } else if (state.statsMode === "realtime") {
        const res = await apiRequest("/api/departments/stats/realtime");
        items = res.items || [];
        $("stSourceLabel").textContent = "来源：MongoDB 单次实时聚合管道";
        $("statsExtraColHead").textContent = "计算方式";
      } else {
        const [matRes, rtRes] = await Promise.all([
          apiRequest("/api/departments/stats"),
          apiRequest("/api/departments/stats/realtime"),
        ]);
        items = matRes.items || [];
        realtimeMap = new Map((rtRes.items || []).map((r) => [r.dept_id, r]));
        $("stSourceLabel").textContent = "物化视图 vs 单次实时聚合核对";
        $("statsExtraColHead").textContent = "核对结果";

        let allMatch = items.length === (rtRes.items || []).length;
        for (const row of items) {
          const rt = realtimeMap.get(row.dept_id);
          if (!rt || rt.count !== row.count || rt.avg_salary !== row.avg_salary || rt.max_salary !== row.max_salary || rt.min_salary !== row.min_salary) {
            allMatch = false;
            break;
          }
        }
        banner.className = `inline-alert ${allMatch ? "success" : "warn"}`;
        banner.textContent = allMatch
          ? "核对通过：MongoDB 物化统计（dept_stats）与单次实时聚合管道的全部 4 项指标完全一致。"
          : "提示：物化统计与实时聚合存在瞬时差异，可能仍有 Outbox 事件正在追平，请稍后刷新核对。";
        banner.classList.remove("hidden");
      }

      renderStatsView(items, realtimeMap);
    } catch (err) {
      tbody.innerHTML = `<tr><td colspan="7" class="table-placeholder">加载部门统计失败：${escapeHtml(err.message)}</td></tr>`;
    }
  }

  function renderStatsView(items, realtimeMap) {
    const totalActive = items.reduce((s, x) => s + (Number(x.count) || 0), 0);
    $("stTotalActive").textContent = totalActive;

    const nonEmpty = items.filter((x) => (Number(x.count) || 0) > 0);
    if (nonEmpty.length) {
      const topAvg = nonEmpty.reduce((best, cur) => (Number(cur.avg_salary) > Number(best.avg_salary) ? cur : best), nonEmpty[0]);
      const globalMax = Math.max(...nonEmpty.map((x) => Number(x.max_salary)));
      const globalMin = Math.min(...nonEmpty.map((x) => Number(x.min_salary)));
      $("stTopAvg").textContent = formatMoney(topAvg.avg_salary);
      $("stTopAvgDept").textContent = `${topAvg.dept_name}（${topAvg.dept_id}）`;
      $("stGlobalMax").textContent = formatMoney(globalMax);
      $("stGlobalMin").textContent = formatMoney(globalMin);
    } else {
      $("stTopAvg").textContent = "—";
      $("stTopAvgDept").textContent = "暂无在职员工";
      $("stGlobalMax").textContent = "—";
      $("stGlobalMin").textContent = "—";
    }

    const latestRefresh = items.map((x) => x.refreshed_at).filter(Boolean).sort().pop();
    $("statsRefreshedHint").textContent = latestRefresh ? `最近刷新：${formatDateTime(latestRefresh)}` : "按在职人数降序";

    // 纯 CSS 柱状图
    const maxCount = Math.max(1, ...items.map((x) => Number(x.count) || 0));
    $("deptCountChart").innerHTML = items.map((x) => {
      const pct = Math.round(((Number(x.count) || 0) / maxCount) * 100);
      return `
        <div class="bar-row">
          <div class="bar-row-head">
            <span>${escapeHtml(x.dept_name)} <span class="badge-sub mono">${escapeHtml(x.dept_id)}</span></span>
            <strong class="mono">${escapeHtml(x.count)} 人</strong>
          </div>
          <div class="bar-track"><div class="bar-fill" style="width:${pct}%"></div></div>
        </div>
      `;
    }).join("");

    const maxAvg = Math.max(1, ...items.map((x) => Number(x.avg_salary) || 0));
    $("deptSalaryChart").innerHTML = items.map((x) => {
      const avg = Number(x.avg_salary) || 0;
      const pct = avg > 0 ? Math.round((avg / maxAvg) * 100) : 0;
      return `
        <div class="bar-row">
          <div class="bar-row-head">
            <span>${escapeHtml(x.dept_name)}</span>
            <strong class="mono">${formatMoney(x.avg_salary)}</strong>
          </div>
          <div class="bar-track"><div class="bar-fill salary" style="width:${pct}%"></div></div>
        </div>
      `;
    }).join("");

    // 明细表
    $("statsTbody").innerHTML = items.map((x) => {
      let extraCol = "";
      if (state.statsMode === "materialized") {
        extraCol = `<span class="mono muted-text">${escapeHtml(formatDateTime(x.refreshed_at))}</span>`;
      } else if (state.statsMode === "realtime") {
        extraCol = `<span class="badge badge-active">实时聚合</span>`;
      } else {
        const rt = realtimeMap && realtimeMap.get(x.dept_id);
        const match = rt && rt.count === x.count && rt.avg_salary === x.avg_salary && rt.max_salary === x.max_salary && rt.min_salary === x.min_salary;
        extraCol = match
          ? `<span class="badge badge-active">一致</span>`
          : `<span class="badge badge-resigned">存在差异</span>`;
      }
      return `
        <tr>
          <td class="mono">${escapeHtml(x.dept_id)}</td>
          <td><strong>${escapeHtml(x.dept_name)}</strong></td>
          <td class="num mono"><strong>${escapeHtml(x.count)}</strong></td>
          <td class="num mono">${formatMoney(x.avg_salary)}</td>
          <td class="num mono">${formatMoney(x.max_salary)}</td>
          <td class="num mono">${formatMoney(x.min_salary)}</td>
          <td>${extraCol}</td>
        </tr>
      `;
    }).join("");
  }

  // ---------------- 同步与对账视图（F7） ----------------
  async function loadReconcileAndLogs() {
    await Promise.all([loadReconcileReport(), loadGlobalLogs(), refreshOutboxStatus()]);
  }

  async function loadReconcileReport() {
    const badge = $("reconcileStateBadge");
    badge.className = "reconcile-state-badge";
    badge.textContent = "对账中…";

    try {
      const rep = await apiRequest("/api/reconcile");
      const stateMap = {
        CLEAN: { cls: "clean", text: "CLEAN · 双库完全一致" },
        SYNCING: { cls: "syncing", text: "SYNCING · 异步同步中" },
        DIRTY: { cls: "dirty", text: "DIRTY · 检测到数据差异" },
        FAILED_EVENTS: { cls: "failed", text: "FAILED_EVENTS · 存在失败事件" },
      };
      const meta = stateMap[rep.state] || { cls: "syncing", text: rep.state };
      badge.className = `reconcile-state-badge ${meta.cls}`;
      badge.textContent = meta.text;

      $("recMysqlCount").textContent = rep.mysql_count;
      $("recMongoCount").textContent = rep.mongo_count;
      $("recDiffTotal").textContent = rep.diff_total;

      const ob = rep.outbox || {};
      $("recOutboxCounts").textContent = `${ob.PENDING ?? 0} / ${ob.DONE ?? 0} / ${ob.FAILED ?? 0}`;
      const wm = rep.watermark_after || {};
      $("recWatermarkText").textContent = `最新事件水位 #${wm.latest ?? 0}（P/D/F）`;

      const categories = [
        { key: "missing", label: "MongoDB 缺档" },
        { key: "extra", label: "MongoDB 多档" },
        { key: "salary_diff", label: "薪资精度/数值差异" },
        { key: "status_diff", label: "状态/删除标记差异" },
        { key: "field_diff", label: "主档/档案字段差异" },
      ];

      $("reconcileDiffGrid").innerHTML = categories.map((cat) => {
        const list = rep[cat.key] || [];
        const hasDiff = list.length > 0;
        const preview = hasDiff
          ? list.slice(0, 5).map((item) => (typeof item === "string" ? item : item.emp_no)).join(", ")
          : "无差异";
        return `
          <div class="diff-box ${hasDiff ? "has-diff" : ""}">
            <div class="diff-box-label">${cat.label}</div>
            <div class="diff-box-val mono">${list.length}</div>
            <div class="diff-box-list mono">${escapeHtml(preview)}</div>
          </div>
        `;
      }).join("");
    } catch (err) {
      badge.className = "reconcile-state-badge failed";
      badge.textContent = "对账失败";
      $("reconcileDiffGrid").innerHTML = `<div class="inline-alert error" style="grid-column:1/-1;">对账请求失败：${escapeHtml(err.message)}</div>`;
    }
  }

  async function loadGlobalLogs() {
    const tbody = $("globalLogsTbody");
    tbody.innerHTML = `<tr><td colspan="5" class="table-placeholder">正在加载操作日志…</td></tr>`;
    try {
      const data = await apiRequest("/api/operation-logs?limit=25");
      const items = data.items || [];
      if (!items.length) {
        tbody.innerHTML = `<tr><td colspan="5" class="table-placeholder">暂无操作日志</td></tr>`;
        return;
      }
      tbody.innerHTML = items.map((log) => `
        <tr>
          <td class="mono"><strong>${escapeHtml(log.emp_no)}</strong></td>
          <td><span class="ver-pill">${escapeHtml(ACTION_LABELS[log.action] || log.action)}</span></td>
          <td><code>${escapeHtml(log.operator)}</code></td>
          <td>${escapeHtml(summarizeLogDiff(log))}</td>
          <td class="mono">${escapeHtml(formatDateTime(log.created_at))}</td>
        </tr>
      `).join("");
    } catch (err) {
      tbody.innerHTML = `<tr><td colspan="5" class="table-placeholder">加载日志失败：${escapeHtml(err.message)}</td></tr>`;
    }
  }

  // ---------------- 事件绑定 ----------------
  function bindEvents() {
    // 侧边栏导航
    document.querySelectorAll(".nav-item").forEach((btn) => {
      btn.addEventListener("click", () => switchView(btn.dataset.view));
    });
    $("sidebarSyncWidget").addEventListener("click", () => switchView("sync"));
    $("topbarOutboxBtn").addEventListener("click", async () => {
      await refreshOutboxStatus();
      showToast("已刷新 Outbox 投递状态", "info");
    });

    // 全局新增 & 异步横幅立即刷新
    $("btnOpenCreate").addEventListener("click", openCreateModal);
    $("btnAsyncRefreshNow").addEventListener("click", async () => {
      $("asyncBanner").classList.add("hidden");
      await refreshOutboxStatus();
      await refreshActiveViewAfterWrite();
    });

    // 筛选栏
    $("filterForm").addEventListener("submit", (e) => {
      e.preventDefault();
      state.filters.page = 1;
      state.filters.dept_id = $("filterDept").value;
      state.filters.hire_from = $("filterHireFrom").value;
      state.filters.hire_to = $("filterHireTo").value;
      state.filters.desc = $("filterSortDesc").value;
      state.filters.size = Number($("filterPageSize").value) || 20;
      state.filters.include_deleted = $("filterIncludeDeleted").checked;
      loadEmployees();
    });

    $("btnFilterReset").addEventListener("click", () => {
      $("filterDept").value = "";
      $("filterHireFrom").value = "";
      $("filterHireTo").value = "";
      $("filterSortDesc").value = "0";
      $("filterPageSize").value = "20";
      $("filterIncludeDeleted").checked = false;
      state.filters = {
        page: 1,
        size: 20,
        dept_id: "",
        hire_from: "",
        hire_to: "",
        desc: "0",
        include_deleted: false,
      };
      loadEmployees();
    });

    $("btnListRefresh").addEventListener("click", () => {
      loadEmployees();
      loadOverviewStats();
      refreshOutboxStatus();
    });

    // 表格行委托点击
    $("employeeTbody").addEventListener("click", (e) => {
      const btn = e.target.closest("[data-action]");
      if (!btn) return;
      const action = btn.dataset.action;
      const empNo = btn.dataset.emp;
      const ver = btn.dataset.ver;
      const name = btn.dataset.name || empNo;

      if (action === "detail") openDetailDrawer(empNo);
      else if (action === "edit") openEditModal(empNo);
      else if (action === "resign") executeQuickStatusChange(empNo, ver, "resigned", name);
      else if (action === "reinstate") executeQuickStatusChange(empNo, ver, "active", name);
      else if (action === "delete") executeSoftDelete(empNo, ver, name);
      else if (action === "restore") executeRestore(empNo, ver, name);
    });

    // 分页委托点击
    $("paginationControls").addEventListener("click", (e) => {
      const btn = e.target.closest("[data-page]");
      if (!btn || btn.disabled) return;
      const targetPage = Number(btn.dataset.page);
      if (Number.isInteger(targetPage) && targetPage >= 1 && targetPage !== state.filters.page) {
        state.filters.page = targetPage;
        loadEmployees();
      }
    });

    // 详情抽屉
    $("btnCloseDetail").addEventListener("click", closeDetailDrawer);
    $("detailBackdrop").addEventListener("click", closeDetailDrawer);
    document.querySelectorAll(".tab-btn").forEach((btn) => {
      btn.addEventListener("click", () => switchDetailTab(btn.dataset.detailTab));
    });

    $("btnDetailEdit").addEventListener("click", () => {
      if (state.detailEmpNo) openEditModal(state.detailEmpNo);
    });
    $("btnDetailToggleStatus").addEventListener("click", () => {
      const emp = state.detailEmployee;
      if (!emp) return;
      const next = emp.status === "active" ? "resigned" : "active";
      executeQuickStatusChange(emp.emp_no, emp.version, next, emp.name);
    });
    $("btnDetailDelete").addEventListener("click", () => {
      const emp = state.detailEmployee;
      if (!emp) return;
      executeSoftDelete(emp.emp_no, emp.version, emp.name);
    });

    // 新增 / 编辑弹窗
    $("btnCloseModal").addEventListener("click", closeEmployeeModal);
    $("btnCancelModal").addEventListener("click", closeEmployeeModal);
    $("btnAddProjectRow").addEventListener("click", () => addProjectRow("", ""));
    $("employeeForm").addEventListener("submit", handleEmployeeSubmit);
    $("btnReloadLatest").addEventListener("click", () => {
      if (state.editingEmpNo) {
        populateEditForm(state.editingEmpNo);
        showToast("已重新加载最新版本数据，请确认后再次提交", "info");
      }
    });

    // 确认弹窗
    $("btnCloseConfirm").addEventListener("click", closeConfirm);
    $("btnCancelConfirm").addEventListener("click", closeConfirm);
    $("btnOkConfirm").addEventListener("click", async () => {
      if (!state.confirmAction) return;
      const okBtn = $("btnOkConfirm");
      okBtn.disabled = true;
      $("confirmError").classList.add("hidden");
      try {
        await state.confirmAction();
        closeConfirm();
      } catch (err) {
        $("confirmError").textContent = err.message;
        $("confirmError").classList.remove("hidden");
        okBtn.disabled = false;
      }
    });

    // 统计视图切换
    document.querySelectorAll("[data-stats-mode]").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.statsMode = btn.dataset.statsMode;
        document.querySelectorAll("[data-stats-mode]").forEach((b) => {
          b.classList.toggle("active", b.dataset.statsMode === state.statsMode);
        });
        loadDepartmentStats();
      });
    });
    $("btnRefreshStats").addEventListener("click", loadDepartmentStats);

    // 同步与对账视图
    $("btnRunReconcile").addEventListener("click", loadReconcileAndLogs);
    $("btnRefreshLogs").addEventListener("click", loadGlobalLogs);

    // ESC 关闭弹窗或抽屉
    document.addEventListener("keydown", (e) => {
      if (e.key !== "Escape") return;
      if (!$("confirmBackdrop").classList.contains("hidden")) closeConfirm();
      else if (!$("employeeModalBackdrop").classList.contains("hidden")) closeEmployeeModal();
      else if (!$("detailDrawer").classList.contains("hidden")) closeDetailDrawer();
    });
  }

  // ---------------- 启动初始化 ----------------
  async function init() {
    bindEvents();
    await Promise.all([
      loadDepartments(),
      loadEmployees(),
      loadOverviewStats(),
      refreshOutboxStatus(),
    ]);
    // 每 15 秒温和轮询 Outbox 状态，不打扰交互
    setInterval(refreshOutboxStatus, 15000);
  }

  document.addEventListener("DOMContentLoaded", init);
})();
