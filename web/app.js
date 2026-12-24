/* CarbonKylin2.0 · offline first. Render only fields of the public snapshot contract. */
(() => {
  "use strict";
  const $ = selector => document.querySelector(selector);
  const enc = value => String(value ?? "").replace(/[&<>"']/g, ch => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
  })[ch]);
  const num = (value, digits = 3) => Number.isFinite(value) ? Number(value.toFixed(digits)).toString() : "—";
  const pct = value => Number.isFinite(value) ? num(value * 100, 2) + "%" : "—";
  const signed = value => Number.isFinite(value) ? (value > 0 ? "+" : "") + num(value) : "—";
  const roleNames = {
    Scientist: "科学家", Researcher: "研究员", Designer: "设计师", MonomerCompute: "单体计算",
    Manufacturer: "实验执行", Characterizer: "性能表征", Analyst: "分析师", Evaluator: "评估器"
  };
  const views = {
    overview: ["研究总览", "M3 3h7v7H3zM14 3h7v7h-7zM3 14h7v7H3zM14 14h7v7h-7z"],
    team: ["智能体协作", "M9 3h6v5H9zM2 16h6v5H2zM16 16h6v5h-6zM12 8v4M5 16v-4h14v4"],
    sources: ["知识与约束", "M12 6Q7 3 2 5v15q5-2 10 1 5-3 10-1V5q-5-2-10 1v15"],
    design: ["设计与优化", "M3 3v18h18M6 15l5-6 4 3 6-8M16 4h5v5"],
    compute: ["单体计算", "M12 2 21 7v10l-9 5-9-5V7zM3 7l9 5 9-5M12 12v10"],
    hpc: ["算力服务", "M3 3h18v7H3zM3 14h18v7H3zM6 6.5h2M6 17.5h2M12 10v4"],
    lab: ["实验验证", "M8 3h8m-6 0v7L3 20q0 1 2 1h14q2 0 2-1l-7-10V3M7 15h10"],
    audit: ["质量审核", "M12 2 3 6v5q0 7 9 11 9-4 9-11V6zM8 12l3 3 5-6"]
  };
  const online = location.protocol === "http:" && ["localhost", "127.0.0.1", "[::1]"].includes(location.hostname);
  const isSnapshot = data => data && data.protocol &&
    ["jobs", "roles", "rounds", "events", "experiments", "sources"].every(key => Array.isArray(data[key]));
  const badge = (label, kind = "neutral") => `<span class="badge ${kind}">${enc(label)}</span>`;
  const status = j => j.status === "accepted" ? badge("通过", "pass") : badge("未通过", "fail");
  const link = (target, text) => `<a class="text-link" href="#${target}">${enc(text)} ↗</a>`;
  const knowledgePath = source => {
    if (!Array.isArray(source.path) || !source.path.length) return "";
    const edges = source.path.map(([from, relation, to]) =>
      `<p><code>${enc(from)} → ${enc(relation)} → ${enc(to)}</code></p>`).join("");
    return `<details><summary>知识图谱路径 · ${source.path.length} 条边</summary>${edges}</details>`;
  };
  const option = (value, label, active) =>
    `<option value="${enc(value)}" ${String(active) === String(value) ? "selected" : ""}>${enc(label)}</option>`;
  const table = (headers, rows) => rows.length ? `<div class="table-scroll">
    <table><thead><tr>${headers.map(h => `<th scope="col">${enc(h)}</th>`).join("")}</tr></thead>
    <tbody>${rows.map(row => `<tr>${row.map(c => `<td>${c}</td>`).join("")}</tr>`).join("")}</tbody></table>
    </div>` : '<p class="empty">当前筛选条件下暂无记录。</p>';
  const card = (title, content, action = "", cls = "") => `<section class="card ${cls}">
    <div class="heading"><h2>${enc(title)}</h2>${action}</div>${content}</section>`;
  const info = (text, tone = "note") => `<div class="notice ${tone}">${enc(text)}</div>`;
  const metric = (label, value, unit, hint) => `<div class="metric">
    <span>${enc(label)}</span><strong>${enc(value)} <small>${enc(unit)}</small></strong><p>${enc(hint)}</p></div>`;
  const title = (heading, description) => `<div class="page-title">
    <h1>${enc(heading)}</h1><p>${enc(description)}</p></div>`;
  const roundName = r => Number(r) > 0 ? `第 ${Number(r)} 轮` : "全局";
  const roundOptions = () => option("", "全部轮次", state.round) +
    data.rounds.map(r => option(r.round, roundName(r.round), state.round)).join("");
  const roleName = role => Object.hasOwnProperty.call(roleNames, role) ? roleNames[role] : String(role);
  const selectJob = j => `<button type="button" class="mono job-link" data-job="${data.jobs.indexOf(j)}">${enc(j.smiles)} ↗</button>`;
  const passed = () => data.jobs.filter(j => j.status === "accepted");
  const initialState = () => ({
    role: "", round: "", index: 0, filter: "", query: "", field: "hypervolume"
  });
  let state = initialState();
  let data = window.CK_DATA;
  let view = "overview";

  function navigation() {
    $("#navigation").innerHTML = Object.entries(views).map(([key, [name, path]], index) =>
      (index === 0 ? "<small>项目空间</small>" : index === 3 ? "<small>研究流程</small>" : "") +
      `<a href="#${key}" ${key === view ? 'aria-current="page"' : ""}>
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.65" stroke-linejoin="round" stroke-linecap="round" aria-hidden="true"><path d="${path}"/></svg>${name}</a>`
    ).join("");
  }

  function eventList(events) {
    if (!events.length) return '<p class="empty">该角色在当前轮次没有执行记录。</p>';
    return `<ol class="timeline">${events.map(e => `<li>
      <span class="seq">${enc(String(e.seq).padStart(2, "0"))}</span>
      <div><div class="event-heading"><strong>${enc(e.action)}</strong>
        <small>${enc(roleName(e.role))} · ${roundName(e.round)}</small></div>
        <p>${enc(e.detail)}</p></div></li>`).join("")}</ol>`;
  }

  function overview() {
    const ok = passed();
    const featured = ok.find(j => j.right_censored) || ok[0];
    const truncated = ok.filter(j => j.right_censored).length;
    const latest = data.rounds[data.rounds.length - 1];
    return `<section class="hero">
      <div><div class="kicker">单体筛选计划　/　${enc(data.run_id)}</div>
      ${data.disclosure ? `<p>${enc(data.disclosure)}</p>` : ""}
      <h1>${enc(data.goal)}</h1><p>${enc(data.stop_reason || "暂无终止记录")}</p></div>
      <div class="hero-art" aria-hidden="true">
        <svg viewBox="0 0 260 130" fill="none">
          <g stroke="currentColor" stroke-width="1.6"><path d="M20 88 60 62 97 80 135 42 178 64 223 26M135 42 127 11M178 64l12 40M97 80l5 39M60 62 45 24"/>
          <ellipse cx="136" cy="63" rx="117" ry="48" stroke-dasharray="4 6" opacity=".42" transform="rotate(-13 136 63)"/></g>
          <g fill="currentColor"><circle cx="20" cy="88" r="7"/><circle cx="60" cy="62" r="12"/><circle cx="97" cy="80" r="7"/><circle cx="135" cy="42" r="14"/><circle cx="178" cy="64" r="9"/><circle cx="223" cy="26" r="8"/><circle cx="127" cy="11" r="4"/><circle cx="190" cy="104" r="5"/><circle cx="102" cy="119" r="5"/><circle cx="45" cy="24" r="4"/></g>
        </svg>
      </div></section>
      <section class="metrics">
        ${metric("优化轮次", data.rounds.length, "轮", "每轮推荐一批单体")}
        ${metric("计算验收", `${ok.length} / ${data.jobs.length}`, "项", `通过项中 ${truncated} 条右端截断`)}
        ${metric("双目标超体积", num(latest?.hypervolume, 4), "", "原点为参考，使用小数应变")}
        ${metric("实验验证", data.experiments.length, "份", "模拟样品表征记录")}
      </section>
      <div class="pair">
        ${featured ? card(`${featured.smiles} · 单体力–应变`, CKCharts.force(featured, data.protocol) +
          (featured.right_censored
            ? info("末步达到最大拉力，可能还会继续上升。可记录窗口最大值，不能据此确认断裂。", "amber")
            : info("窗口内的最大值位于曲线内部，尚不能据此确认断裂。")), selectJob(featured))
          : card("单体力–应变", info("未找到通过审核的曲线，请先检查作业记录。", "amber"), link("audit", "前往审核"))}
        ${card("优化进展", CKCharts.progress(data.rounds, "hypervolume") +
          info("曲线上升表示已覆盖的双目标区域扩大。持平只说明本轮没有扩大覆盖范围。"), link("design","比较指标"))}
      </div>
      ${card("研发流程", `<div class="stages">${[
        ["team","目标规划",`${data.roles.length} 个角色`],["sources","知识筛选",`${data.sources.length} 条依据`],
        ["design","双目标推荐",`${data.rounds.length} 轮优化`],["compute","拉伸计算",`${data.jobs.length} 个作业`],
        ["lab","实验与分析",`${data.experiments.length} 份对照`],["audit","评估与反馈",`${data.jobs.length - ok.length} 项未通过`]
      ].map(([target, label, subtitle], i) => `<a href="#${target}"><span>0${i + 1}</span>
        <strong>${label}</strong><small>${subtitle}</small></a>`).join("")}</div>`, link("team","查看分工"))}
      ${card("本次候选", jobTable(data.jobs), link("compute","查看曲线"))}
      <div class="pair">
        ${card("最近决策", eventList(data.events.slice(-4)), link("team","完整记录"))}
        ${card("算力接入方案", '<p>单体计算智能体通过 MCP 调用统一服务。默认后端为本地模拟。拟接入集群时，Slurm 负责调度，Apptainer 提供固定的软件环境。</p>' +
          info("本页的静态示例由教学脚本合成，无需启动服务。"), link("hpc","查看算力服务"))}
      </div>`;
  }

  function team() {
    const filtered = data.events.filter(e => (!state.role || state.role === e.role) &&
      (!state.round || String(e.round) === state.round));
    return title("智能体协作", data.origin === "synthetic_teaching_script"
      ? "点击角色查看脚本编排的教学事件。这些示例用于解释分工，不代表真实模型调用。"
      : "点击角色查看它的执行记录。角色由本地规则调度，事件顺序以任务账本为准。") +
      `<section class="role-grid">${data.roles.map(r => `<button data-role="${enc(r.name)}" aria-pressed="${state.role === r.name}">
        <small>${enc(r.name)} · ${data.events.filter(e => e.role === r.name).length} 条</small>
        <strong>${enc(roleName(r.name))}</strong><span>${enc(r.description)}</span></button>`).join("")}</section>` +
      card(`执行记录 · ${filtered.length} 条`, eventList(filtered),
        `<div class="actions"><button class="text-link" data-role="">全部角色</button>
        <select aria-label="筛选轮次" id="round">${roundOptions()}</select></div>`);
  }

  function sources() {
    return title("知识与结构约束", "研究员根据可追溯的示例知识筛选候选。这里展示本次引用，不进行在线检索。") +
      card("模拟知识来源", data.sources.map((s, i) => `<article class="source">
        <div class="seq">${i + 1}</div><div><h3>${enc(s.title)}</h3><code>${enc(s.ref)}</code>
        <p>${enc(s.rule)}</p>${knowledgePath(s)}</div></article>`).join("") || '<p class="empty">没有引用记录。</p>') +
      card("研究员的筛选记录", eventList(data.events.filter(e => e.role === "Researcher")),
        link("design", "查看推荐结果"));
  }

  function jobTable(items) {
    return table(["轮次", "单体 SMILES", "预测拉力 / nN", "预测应变", "窗口最大值 / nN", "对应应变", "验收"], items.map(j =>
      [roundName(j.round), selectJob(j), num(j.predicted_force_nN), pct(j.predicted_strain),
        j.status === "accepted" ? num(j.peak_force_nN) : "—", j.status === "accepted" ? pct(j.strain) : "—", status(j) + (j.right_censored ? " " + badge("右端截断", "warn") : "")]));
  }

  function design() {
    const fields = { hypervolume: "超体积", best_force_nN: "最大拉力", best_strain: "最大应变" };
    const switcher = `<div class="segments">${Object.entries(fields).map(([key, label]) =>
      `<button data-field="${key}" aria-pressed="${state.field === key}">${label}</button>`).join("")}</div>`;
    return title("双目标贝叶斯优化", "历史观测用于建模。每轮根据预测和不确定性选择候选，只有通过审核的计算结果才能更新模型。") +
      `<div class="pair">${card("累计表现", CKCharts.progress(data.rounds, state.field) +
        '<p class="muted">两个目标的累计最好值可能来自不同单体。应变取每条曲线窗口最大拉力所在的位置。</p>', switcher)}
      ${card("本次候选表现", CKCharts.scatter(data.jobs) +
        '<p class="muted">绿色表示本次通过验收的候选中，其他候选无法同时改善两个目标的点。灰色为被支配的候选。图中未加入历史样本。</p>')}</div>` +
      card("轮次决策", table(["轮次", "通过数", "超体积", "累计拉力 / nN", "累计应变", "决定"],
        data.rounds.map(r => [roundName(r.round), num(r.accepted), num(r.hypervolume, 4), num(r.best_force_nN), pct(r.best_strain), enc(r.decision)]))) +
      card("设计师推荐", table(["轮次", "单体 SMILES", "推荐分数", "预测拉力 / nN", "预测应变", "验收"],
        data.jobs.map(j => [roundName(j.round), selectJob(j), num(j.acquisition, 6), num(j.predicted_force_nN), pct(j.predicted_strain), status(j)])),
      link("compute", "查看计算结果"));
  }

  function convergence(value) {
    if (value === true) return badge("收敛", "pass");
    if (value === false) return badge("未收敛", "fail");
    return badge("无记录");
  }

  function proof(j) {
    if (j.fixture) return info("教学曲线由脚本生成，仅演示曲线内容验收，没有真实计算制品或作业收据。");
    const artifacts = Object.entries(j.artifacts || {});
    return `<details><summary>文件指纹 · ${artifacts.length} 项</summary>
      ${table(["制品名称", "SHA-256"], artifacts.map(([key, value]) => [
        enc(key.split(/[\\/]/).pop()), `<code class="digest">${enc(value)}</code>`]))}</details>`;
  }

  function jobDetail(j) {
    if (!j) return '<p class="empty">本次没有计算作业。</p>';
    const p = data.protocol;
    const ok = j.status === "accepted";
    const profile = `<div class="summary-row">
      <div><span>窗口最大拉力</span><strong>${ok ? num(j.peak_force_nN) + " nN" : "—"}</strong></div>
      <div><span>对应应变</span><strong>${ok ? pct(j.strain) : "—"}</strong></div>
      <div><span>已记录拉伸步</span><strong>${j.points.length} / ${num(p.steps)}</strong></div>
      </div>`;
    const caution = !ok ? info(j.reason || "该作业未通过审核，不生成训练标签。", "danger")
      : j.right_censored ? info("右端截断。最后一步也达到了窗口最大值，窗口外可能继续上升，无法据此确认断裂峰值。", "amber")
      : info("曲线最大值位于窗口内部。这里只记录窗口内的最大拉力及对应应变，不推断断裂机制。");
    return card(`${j.smiles} · 力–应变曲线`,
      `<p class="mono subtle">${enc(j.id)}　/　${enc(j.job_id)}</p>${profile}
      ${CKCharts.force(j, p)}${caution}
      <div class="specs"><span>轴向 <b>${enc(p.axis)}</b></span><span>每步应变 <b>${pct(p.increment)}</b></span>
        <span>退出码 <b>${num(j.exit_code)}</b></span><span>初始自洽 ${convergence(j.initial?.scc)}</span>
        <span>初始几何优化 ${convergence(j.initial?.geometry)}</span></div>
      <details><summary>逐步收敛与原始拉力</summary>
        ${table(["步号", "应变", "拉力 / nN", "电子自洽", "几何优化"],
          j.points.map(point => [num(point.step), pct(point.strain), num(point.force_nN, 5),
            convergence(point.scc), convergence(point.geometry)]))}</details>${proof(j)}`,
      status(j));
  }

  function jobButtons() {
    return data.jobs.map((j, i) => {
      const hit = [j.smiles, j.id, j.job_id].some(v => String(v).toLowerCase().includes(state.query.toLowerCase()));
      if (!hit || (state.filter && j.status !== state.filter)) return "";
      return `<button data-job="${i}" aria-pressed="${state.index === i}">
        <span class="mono">${enc(j.smiles)}</span>${status(j)}
        <small>${roundName(j.round)}　·　${enc(j.id)}</small></button>`;
    }).join("") || '<p class="empty">没有匹配的单体。</p>';
  }

  function compute() {
    return title("单体计算", "选择作业核对拉伸曲线和收敛证据。拉伸步数不包括初始结构优化。") +
      `<div class="jobs-layout">${card("候选作业", `<input type="search" id="search" aria-label="搜索单体" placeholder="搜索 SMILES 或编号" value="${enc(state.query)}">
        <select id="filter" aria-label="筛选验收状态">${option("", "全部状态", state.filter)}
        ${option("accepted", "通过", state.filter)}${option("rejected", "未通过", state.filter)}</select>
        <div id="job-list">${jobButtons()}</div>`)}
        <div id="job-detail">${jobDetail(data.jobs[state.index])}</div></div>`;
  }

  function hpc() {
    const stages = [
      ["软件注册", "Registry.register", "核验镜像哈希，登记版本、可执行程序、输出文件与资源上限。"],
      ["工具发现", "ToolSession.dispatch", "MCP 握手后列出本次会话可用的工具。工具权限在宿主侧配置。"],
      ["资源调度", "SlurmGateway.plan", "核对软件和已批准的输入包，先生成资源计划，提交前记录唯一请求。"],
      ["容器执行", "render_script", "在分配的节点再次校验镜像和输入，Apptainer 只读挂载输入，独立写入输出。"],
      ["结果回收", "SlurmGateway.collect", "终态后读取退出码，按软件清单收集输出指纹并列出缺失项。"],
      ["独立验收", "summarize_curve", "将原始产物适配为曲线，核查身份、收敛和步数，保留截断标记。"]
    ];
    const clusterTools = [
      ["software.list", "无参数", "查询已登记的软件及版本"],
      ["slurm.plan", "software, bundle, cpus, minutes", "返回 key、请求和脚本，不提交"],
      ["slurm.submit", "software, bundle, cpus, minutes", "提交已批准的计划，返回 job_id"],
      ["slurm.status", "key", "按作业号与作业名核对调度记录"],
      ["slurm.reconcile", "key", "响应丢失时先找回作业，避免重复提交"],
      ["slurm.collect", "key", "返回 artifacts、missing 和 ready_for_validation"]
    ];
    const localTools = [
      ["compute.submit", "candidate, protocol, fault", "提交本地模拟，返回 job_id"],
      ["compute.poll", "job_id", "轮询本地模拟队列"],
      ["compute.collect", "job_id", "读取待验收的模拟证据"]
    ];
    const toolRows = rows => table(["工具", "参数", "用途"], rows.map(([name, args, desc]) =>
      [`<code>${name}</code>`, `<code>${args}</code>`, desc]));
    const chosen = data.jobs[0];
    const request = chosen ? {
      jsonrpc: "2.0", id: 1, method: "tools/call",
      params: { name: "compute.submit", arguments: {
        candidate: { id: chosen.id, smiles: chosen.smiles },
        protocol: { steps: data.protocol.steps, increment: data.protocol.increment, axis: data.protocol.axis },
        fault: "none"
      } }
    } : null;
    return title("统一算力服务", "单体计算智能体通过 MCP 请求计算，宿主决定可用工具、软件版本和作业权限。") +
      card("默认环境 · 本地 MCP 模拟", toolRows(localTools) +
        (request ? `<details><summary>查看第一条候选的请求格式</summary>
          <p class="muted">以下为正常场景下的示意请求。页面不发送此请求。</p>
          <pre class="request-json">${enc(JSON.stringify(request, null, 2))}</pre></details>` : ""),
        badge("离线", "pass")) +
      card("拟接入的集群流程", info("该流程需要已审批的软件镜像、输入包和集群服务。静态示例未注册镜像、调用 MCP 或提交 Slurm 作业。", "amber") +
        `<div class="gateway-stages">${stages.map(([label, method, text], i) =>
          `<article><span class="seq">0${i + 1}</span><div><h3>${label}</h3><code>${method}</code><p>${text}</p></div></article>`
        ).join("")}</div>`, badge("集群未连接", "warn")) +
      card("集群工具与权限", toolRows(clusterTools) +
        info("仅配置集群网关并显式开放对应工具后才能调用。即使有提交工具，调度器也需要单独启用。")) +
      card("结果接收条件", `<p>只有当调度状态为 completed 且清单中的输出没有缺失，服务才会设置 <code>ready_for_validation</code>。这表示可以开始审核。</p>
        <p class="muted">科学验收还需核对结构、文件、初始状态、逐步收敛和曲线。演示中有一条退出码为零却缺少拉伸步的示例，不能作为训练标签。</p>`,
        link("audit", "查看审核记录"));
  }

  function replicateTable(exp) {
    const records = exp.replicates || [];
    if (!records.length) return "";
    return `<details><summary>${enc(exp.sample_id)} · ${records.length} 次模拟测量</summary>
      ${table(["重复编号", "模拟拉力 / nN", "应变", "测量协议"], records.map(m =>
        [num(m.replicate), num(m.force_nN, 5), pct(m.strain), enc(m.method)]))}
      <p class="muted">拉力标准差 ${num(exp.sd_force_nN, 5)} nN， 应变标准差 ${pct(exp.sd_strain)}。重复测量不计为独立单体。</p>
    </details>`;
  }

  function lab() {
    return title("实验与性能表征", "实验执行、性能表征和分析三个角色分别负责样品制备、测量和对照。此处展示合成的配对数据。") +
      card("模拟验证记录", table(["样品编号", "候选", "模拟测量 / nN", "模拟应变", "拉力差 / nN", "应变差 / 百分点"],
        data.experiments.map(exp => {
          const j = data.jobs.find(job => job.id === exp.id);
          return [enc(exp.sample_id), j ? selectJob(j) : enc(exp.id), num(exp.measured_force_nN),
            pct(exp.measured_strain), signed(exp.delta_force_nN),
            Number.isFinite(exp.delta_strain) ? signed(exp.delta_strain * 100) : "—"];
        })) + info("差值采用模拟测量值减去计算值。真实实验需要先核对样品、量纲和测量条件，不能直接用单体拉力代替材料强度。") + data.experiments.map(replicateTable).join("")) +
      card("样品流转与分析", eventList(data.events.filter(e => ["Manufacturer", "Characterizer", "Analyst"].includes(e.role))));
  }

  function audit() {
    const ok = passed();
    const exceptions = data.jobs.filter(j => j.status !== "accepted");
    return title("质量审核", "作业完成后仍需检查初始结构、拉伸步、收敛和文件证据。每项结论来自快照中的验收记录。") +
      `<section class="metrics">${metric("计算作业", data.jobs.length, "个", "仅计本次模拟")}
      ${metric("通过", ok.length, "个", "可回传给设计师")}
      ${metric("右端截断", ok.filter(j => j.right_censored).length, "个", "通过项中的窗口边界值")}
      ${metric("未通过", exceptions.length, "个", "不提供性能标签")}</section>` +
      card("验收明细", table(["单体", "退出码", "初始自洽", "初始几何", "步数", "审核", "依据"],
        data.jobs.map(j => [selectJob(j), num(j.exit_code), convergence(j.initial?.scc), convergence(j.initial?.geometry),
          `${j.points.length}/${num(data.protocol.steps)}`, status(j), enc(j.reason) || "—"]))) +
      card("终止依据", info(data.stop_reason || "没有终止记录。") + eventList(data.events.filter(e => e.role === "Evaluator")));
  }

  function render(resetScroll = false) {
    const pages = { overview, team, sources, design, compute, hpc, lab, audit };
    const key = location.hash.slice(1);
    view = Object.prototype.hasOwnProperty.call(pages, key) ? key : "overview";
    navigation();
    $("#view-title").textContent = views[view][0];
    document.title = views[view][0] + " · CarbonKylin2.0";
    if (!isSnapshot(data)) {
      $("#content").innerHTML = info("尚未加载演示快照。请确认 snapshot.js 与工作台文件位于同一目录。", "amber");
      return;
    }
    $("#save").hidden = false;
    $(".sim").textContent = data.origin === "synthetic_teaching_script" ? "静态教学模拟" : "模拟数据";
    $("#content").innerHTML = pages[view]();
    if (resetScroll) window.scrollTo(0, 0);
  }

  function refreshJobs() {
    $("#job-list").innerHTML = jobButtons();
    if (!$("#job-list [aria-pressed=true]")) {
      const first = $("#job-list [data-job]");
      state.index = first ? Number(first.dataset.job) : -1;
      if (first) first.setAttribute("aria-pressed", "true");
    }
    $("#job-detail").innerHTML = state.index < 0 ?
      '<p class="empty">请选择匹配的候选。</p>' : jobDetail(data.jobs[state.index]);
  }

  $("#content").addEventListener("click", event => {
    const button = event.target.closest("button");
    if (!button) return;
    const { role, field, job } = button.dataset;
    if (role !== undefined) state.role = state.role === role ? "" : role;
    else if (field !== undefined) state.field = field;
    else if (job !== undefined) {
      state.index = Number(job);
      if (view !== "compute") {
        state.query = "";
        state.filter = "";
        location.hash = "compute";
      } else refreshJobs();
      return;
    } else return;
    render();
  });

  $("#content").addEventListener("input", event => {
    if (event.target.id === "search") {
      state.query = event.target.value.trim();
      refreshJobs();
    }
  });

  $("#content").addEventListener("change", event => {
    if (event.target.id === "round") {
      state.round = event.target.value;
      render();
    } else if (event.target.id === "filter") {
      state.filter = event.target.value;
      refreshJobs();
    }
  });
  window.addEventListener("hashchange", () => render(true));

  $("#save").addEventListener("click", () => {
    const anchor = document.createElement("a");
    const objectURL = URL.createObjectURL(new Blob([JSON.stringify(data, null, 2)], { type: "application/json" }));
    anchor.href = objectURL;
    anchor.download = "CarbonKylin2.0-simulation.json";
    anchor.click();
    setTimeout(() => URL.revokeObjectURL(objectURL), 1000);
  });

  if (online) {
    const modal = $("#new-run");
    const form = $("#config");
    const submit = form.querySelector('[type="submit"]');
    $("#create").hidden = false;
    $("#create").addEventListener("click", () => {
      form.elements.goal.value = data?.goal || "提高窗口最大拉力和对应应变";
      $("#error").textContent = "";
      modal.showModal();
    });
    $("#dismiss").addEventListener("click", () => modal.close());
    modal.addEventListener("cancel", event => { if (submit.disabled) event.preventDefault(); });
    form.addEventListener("submit", async event => {
      event.preventDefault();
      if (submit.disabled) return;
      const values = new FormData(form);
      const goal = values.get("goal").trim();
      if (!goal) {
        $("#error").textContent = "请填写优化目标。";
        return;
      }
      const payload = {
        goal, rounds: Number(values.get("rounds")),
        batch_size: Number(values.get("batch_size")), fault: values.get("fault")
      };
      $("#error").textContent = "";
      submit.disabled = true;
      $("#dismiss").disabled = true;
      submit.textContent = "正在生成模拟记录…";
      try {
        const response = await fetch("/api/runs", {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload), redirect: "error"
        });
        if (!response.ok) throw new Error(`本地服务返回 ${response.status}，请检查配置及演示服务。`);
        const snapshot = await response.json();
        if (!isSnapshot(snapshot)) throw new Error("服务没有返回完整的演示快照。");
        data = snapshot;
        state = initialState();
        modal.close();
        if (location.hash === "#overview") render(true);
        else location.hash = "overview";
      } catch (err) {
        $("#error").textContent = "未能加载新记录，已保留原快照。" + err.message;
      } finally {
        submit.disabled = false;
        $("#dismiss").disabled = false;
        submit.textContent = "生成模拟记录";
      }
    });
  }

  render();
})();
