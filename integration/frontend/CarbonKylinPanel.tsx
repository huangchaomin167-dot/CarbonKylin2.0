import { useEffect, useRef, useState, type FormEvent } from "react";
import "./CarbonKylinPanel.css";

export interface CarbonKylinPanelProps {
  threadId: string;
  accessToken: string;
  apiUrl: string;
  onUsePrompt: (text: string) => void;
  busy: boolean;
}

type IndexItem = {
  run_id: string;
  goal: string;
  status: string;
  stop_reason: string;
};

type Point = {
  step: number;
  strain: number;
  force_nN: number;
  scc: boolean;
  geometry: boolean;
};

type Job = {
  id: string;
  job_id: string;
  round: number;
  smiles: string;
  status: "accepted" | "rejected";
  reason: string;
  right_censored: boolean;
  peak_force_nN: number | null;
  strain: number | null;
  exit_code: number | null;
  initial?: { scc: boolean; geometry: boolean };
  points: Point[];
};

type Snapshot = {
  run_id: string;
  goal: string;
  stop_reason: string;
  protocol: { steps: number; axis: string; increment: number };
  jobs: Job[];
  rounds: { round: number; accepted: number; hypervolume: number; decision: string }[];
  experiments: { id: string; sample_id: string; measured_force_nN: number; measured_strain: number }[];
  events: { seq: number; role: string; action: string; detail: string }[];
};

function number(value: number | null, scale = 1) {
  return value !== null && Number.isFinite(value) ? String(Number((value * scale).toFixed(4))) : "—";
}

function label(job: Job) {
  if (job.status !== "accepted") return "未通过审核，不输出性能标签";
  const scope = job.right_censored ? "右端截断，无法确认断裂峰值" : "仅报告窗口内结果";
  return `窗口最大拉力 ${number(job.peak_force_nN)} nN，对应应变 ${number(job.strain, 100)}%，${scope}`;
}

function promptFor(snapshot: Snapshot, job: Job | undefined) {
  const summary = [
    `[CK2:${snapshot.run_id}]`,
    "请结合当前会话中的 CarbonKylin2.0 本地模拟记录，解释此次筛选及停止原因。",
    "以下内容均为演示数据，不能作为真实材料性能证据。",
    `运行编号 ${snapshot.run_id}，目标 ${snapshot.goal}`,
    `共 ${snapshot.rounds.length} 轮，通过审核 ${snapshot.jobs.filter(j => j.status === "accepted").length}/${snapshot.jobs.length} 项。`,
    `停止依据为 ${snapshot.stop_reason}`,
  ];
  if (job) {
    summary.push(`选中单体 ${job.smiles}，模拟作业 ${job.job_id}，${label(job)}。`);
    summary.push(`审核记录为 ${job.reason}，记录了 ${job.points.length}/${snapshot.protocol.steps} 个拉伸步。`);
  }
  summary.push("请指出需要复核的证据，并建议下一步检查。不要提交新作业。");
  return summary.join("\n");
}

function MiniCurve({ job, steps }: { job: Job; steps: number }) {
  const points = job.points.filter(p => Number.isFinite(p.strain) && Number.isFinite(p.force_nN));
  if (!points.length) return <p>没有可画的拉伸点。</p>;
  const xMax = Math.max(...points.map(p => p.strain), 0.0001);
  const yMax = Math.max(...points.map(p => p.force_nN), 0.0001);
  const yMin = Math.min(...points.map(p => p.force_nN), 0);
  const x = (value: number) => 48 + 336 * value / xMax;
  const y = (value: number) => 151 - 117 * (value - yMin) / (yMax - yMin);
  const path = points.map((p, i) => {
    const command = i === 0 || points[i - 1].step + 1 !== p.step ? "M" : "L";
    return `${command}${x(p.strain)} ${y(p.force_nN)}`;
  }).join(" ");
  const accepted = job.status === "accepted";
  return (
    <figure className="ck2-figure">
      <svg viewBox="0 0 414 188" role="img" aria-label="模拟拉力与应变曲线">
        <path d="M48 24V151H384" stroke="#a3b9af" fill="none" />
        <g fill="#536961" fontSize="11">
          <text x="48" y="14">拉力 / nN</text>
          <text x="43" y="38" textAnchor="end">{Number(yMax.toFixed(2))}</text>
          <text x="43" y="153" textAnchor="end">{Number(yMin.toFixed(2))}</text>
          <text x="48" y="171">0</text>
          <text x="212" y="178" textAnchor="middle">应变 / %</text>
          <text x="384" y="171" textAnchor="end">{number(xMax, 100)}</text>
        </g>
        <path d={path} stroke={accepted ? "#0c8764" : "#aa7450"} strokeWidth="2.5" fill="none" />
        {points.map((p, i) => (
          <circle key={i} cx={x(p.strain)} cy={y(p.force_nN)}
            r={p.scc && p.geometry ? 1.6 : 4} fill={p.scc && p.geometry ? "#2c6759" : "#c54d24"}>
            <title>第 {p.step} 步 · {number(p.force_nN)} nN · {number(p.strain, 100)}%</title>
          </circle>
        ))}
        {accepted && job.peak_force_nN !== null && job.strain !== null &&
          <circle cx={x(job.strain)} cy={y(job.peak_force_nN)} r="5" fill="#b9781d" stroke="#fff" />}
      </svg>
      <figcaption>{job.points.length} / {steps} 步 · {label(job)}</figcaption>
    </figure>
  );
}

function RunReview({ snapshot, onUsePrompt, busy }: {
  snapshot: Snapshot;
  onUsePrompt: (text: string) => void;
  busy: boolean;
}) {
  const [jobIndex, selectJob] = useState(0);
  const job = snapshot.jobs[jobIndex];
  const count = snapshot.jobs.filter(j => j.status === "accepted").length;
  return (
    <section className="ck2-review">
      <h3>运行详情</h3>
      <p>{snapshot.goal}</p>
      <small>{snapshot.run_id}</small>
      <p>{snapshot.rounds.length} 轮 · 验收通过 {count}/{snapshot.jobs.length} · 模拟实验 {snapshot.experiments.length} 份</p>
      <p className="ck2-notice">{snapshot.stop_reason}</p>
      {job && <>
        <label>查看单体
          <select value={jobIndex} onChange={e => selectJob(Number(e.target.value))}>
            {snapshot.jobs.map((item, i) => (
              <option value={i} key={item.job_id}>
                第 {item.round} 轮 · {item.smiles} · {item.status === "accepted" ? "通过" : "未通过"}
              </option>
            ))}
          </select>
        </label>
        <MiniCurve job={job} steps={snapshot.protocol.steps} />
        <p>{job.reason}</p>
        <details>
          <summary>检查作业与收敛</summary>
          <p>{job.job_id} · 退出码 {job.exit_code ?? "无记录"}</p>
          <p>沿 {snapshot.protocol.axis} 轴，每步施加 {number(snapshot.protocol.increment, 100)}% 应变。</p>
          <p>初始自洽与几何优化{job.initial?.scc && job.initial.geometry ? "都已收敛" : "缺少完整收敛证据"}。</p>
          <p>已记录步中有 {job.points.filter(p => !p.scc || !p.geometry).length} 步未证实收敛。</p>
        </details>
      </>}
      <details>
        <summary>逐轮优化与审核</summary>
        {snapshot.rounds.map(r => <p key={r.round}>第 {r.round} 轮 · 超体积 {number(r.hypervolume)} · 通过 {r.accepted} 项 · {r.decision}</p>)}
      </details>
      <details>
        <summary>角色事件 · {snapshot.events.length} 条</summary>
        {snapshot.events.map(e => <p key={e.seq}><b>{e.seq} · {e.role} · {e.action}</b><br/>{e.detail}</p>)}
      </details>
      <p className="ck2-hint">将用这份模拟摘要替换当前对话输入框的草稿，仍需手动发送。</p>
      <button className="ck2-primary" type="button" disabled={busy}
        onClick={() => onUsePrompt(promptFor(snapshot, job))}>
        {busy ? "等待当前对话完成" : "把分析提问填入当前对话"}
      </button>
    </section>
  );
}

async function readJson<T>(path: string, token: string, signal: AbortSignal, body?: object): Promise<T> {
  const response = await fetch(path, {
    method: body ? "POST" : "GET",
    headers: {
      Authorization: `Bearer ${token}`,
      ...(body ? { "Content-Type": "application/json" } : {}),
    },
    cache: "no-store",
    redirect: "error",
    signal,
    body: body ? JSON.stringify(body) : undefined,
  });
  if (response.status === 401 || response.status === 403) throw new Error("请检查登录状态和当前对话权限。");
  if (response.status === 404) throw new Error("找不到该记录，或后端尚未启用单体计算接口。");
  if (!response.ok) throw new Error(`请求未完成（HTTP ${response.status}），请先刷新运行列表核对。`);
  return await response.json() as T;
}

function PanelBody({ threadId, accessToken, apiUrl, onUsePrompt, busy, close }: CarbonKylinPanelProps & { close: () => void }) {
  const root = `${apiUrl.replace(/\/$/, "")}/api/carbonkylin/threads/${encodeURIComponent(threadId)}/runs`;
  const [runs, setRuns] = useState<IndexItem[]>([]);
  const [snapshot, setSnapshot] = useState<Snapshot | null>(null);
  const [error, setError] = useState("");
  const [pending, setPending] = useState("");
  const [revision, refresh] = useState(0);
  const request = useRef<AbortController | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    request.current = controller;
    setPending("正在读取本次对话的运行记录…");
    setError("");
    readJson<{ items: IndexItem[] }>(root, accessToken, controller.signal)
      .then(result => {
        if (!Array.isArray(result.items)) throw new Error("返回的记录列表格式不正确。");
        if (!controller.signal.aborted) setRuns(result.items);
      })
      .catch(err => { if (!controller.signal.aborted) setError(err.message); })
      .finally(() => { if (!controller.signal.aborted) setPending(""); });
    return () => {
      controller.abort();
      request.current?.abort();
    };
  }, [root, accessToken, revision]);

  async function load(runId: string | null, payload?: object) {
    if (pending || busy) return;
    request.current?.abort();
    const controller = new AbortController();
    request.current = controller;
    setPending(runId ? "正在读取详情…" : "正在生成本地模拟…");
    setError("");
    try {
      const path = runId ? `${root}/${encodeURIComponent(runId)}` : root;
      const data = await readJson<Snapshot>(path, accessToken, controller.signal, payload);
      if (controller.signal.aborted) return;
      if (!data.run_id || !Array.isArray(data.jobs) || !Array.isArray(data.rounds) ||
          !Array.isArray(data.events) || !Array.isArray(data.experiments) || !data.protocol ||
          (runId !== null && runId !== data.run_id)) {
        throw new Error("运行标识不符或记录缺失，请先刷新列表。");
      }
      setSnapshot(data);
      if (payload) refresh(value => value + 1);
    } catch (err) {
      if (!controller.signal.aborted) {
        const message = err instanceof Error ? err.message : "读取失败";
        setError(`${message} ${payload ? "提交结果未知时请先核对列表，避免重复提交。" : ""}`);
      }
    } finally {
      if (!controller.signal.aborted) setPending("");
    }
  }

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const values = new FormData(event.currentTarget);
    const goal = String(values.get("goal") || "").trim();
    if (!goal) return setError("请填写研究目标。");
    void load(null, {
      goal, rounds: Number(values.get("rounds")),
      batch_size: Number(values.get("batch_size")), fault: values.get("fault"),
    });
  }

  return <>
    <form onSubmit={submit}>
      <label>优化目标
        <textarea name="goal" required maxLength={180} defaultValue="提高单体在规定窗口内的最大拉力及其对应应变" />
      </label>
      <div className="ck2-grid">
        <label>最大轮数<input type="number" name="rounds" defaultValue={3} min={1} max={5} required /></label>
        <label>每轮候选数<input type="number" name="batch_size" defaultValue={2} min={1} max={4} required /></label>
      </div>
      <label>模拟场景
        <select name="fault" defaultValue="none">
          <option value="none">正常筛选</option>
          <option value="missing_step">曲线缺步</option>
          <option value="unconverged">未收敛</option>
          <option value="failed">计算失败</option>
        </select>
      </label>
      <button className="ck2-primary" type="submit" disabled={busy || Boolean(pending)}>启动本地模拟</button>
    </form>
    <div role="status">{pending}</div>
    {error && <p className="ck2-error" role="alert">{error}</p>}
    <section>
      <div className="ck2-row">
        <h3>当前对话的运行记录</h3>
        <button type="button" disabled={Boolean(pending)} onClick={() => refresh(v => v + 1)}>刷新</button>
      </div>
      {!runs.length && !pending && !error && <p>暂无记录，可以先创建一次模拟。</p>}
      <div className="ck2-list">{runs.map(r => (
        <button type="button" key={r.run_id} disabled={busy || Boolean(pending)}
          aria-pressed={r.run_id === snapshot?.run_id} onClick={() => void load(r.run_id)}>
          <b>{r.goal}</b><small>{r.run_id} · {r.status}</small>{r.stop_reason}
        </button>
      ))}</div>
    </section>
    {snapshot && <RunReview key={snapshot.run_id} snapshot={snapshot} busy={busy || Boolean(pending)}
      onUsePrompt={text => { onUsePrompt(text); close(); }} />}
  </>;
}

export function CarbonKylinPanel(props: CarbonKylinPanelProps) {
  const drawer = useRef<HTMLDialogElement>(null);
  const [open, setOpen] = useState(false);
  const available = Boolean(props.threadId && props.accessToken);
  return <>
    <button className="ck2-trigger" type="button" aria-haspopup="dialog" onClick={() => {
      setOpen(true);
      drawer.current?.showModal();
    }}>单体计算 · 模拟</button>
    <dialog ref={drawer} className="ck2-panel" aria-label="CarbonKylin2.0 单体计算" onClose={() => setOpen(false)}>
      <div className="ck2-row">
        <h2>CarbonKylin2.0 · 单体计算</h2>
        <button type="button" onClick={() => drawer.current?.close()}>关闭</button>
      </div>
      <p className="ck2-notice">本地模拟使用合成数据，不连接超算或实验设备。关闭抽屉不会撤回已提交的模拟。</p>
      {!available && <p>请先登录并打开一个已有对话。</p>}
      {available && open && <PanelBody key={props.threadId} {...props} close={() => drawer.current?.close()} />}
    </dialog>
  </>;
}
