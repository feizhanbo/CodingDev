import Evaluations from "./Evaluations";
import PlanProgress from "./PlanProgress";
import Conversation from "./Conversation";
import React, { useState, useEffect, useRef } from "react";
import { createRoot } from "react-dom/client";
import {
  Terminal,
  Play,
  ArrowUpRight,
  CheckCircle2,
  Clock,
  GitBranch,
  Layers,
  Activity,
  FileCode2,
  History,
  ChevronRight,
  AlertCircle,
  RefreshCw,
  FlaskConical,
  Search,
  Plus,
  Check,
  ArrowDown,
  ListFilter,
  Cpu,
  FolderGit2,
  ClipboardCheck,
  Code2,
  ChartNoAxesColumn,
  LayoutDashboard,
  Radio,
  SlidersHorizontal,
} from "lucide-react";
import "./style.css";
const api = async (path, options) => {
  const r = await fetch("/api" + path, options);
  const text = await r.text();
  let data;
  try {
    data = JSON.parse(text);
  } catch {
    throw Error("服务暂时不可用，请检查后台日志");
  }
  if (!r.ok)
    throw Error(
      typeof data.detail === "string" ? data.detail : "请求字段不完整",
    );
  return data;
};
const post = (path, body) =>
  api(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
const statusLabel = {
  waiting: "排队中",
  cancelled: "已取消",
  queued: "准备启动",
  running: "正在执行",
  completed: "执行完成",
  failed: "执行失败",
  interrupted: "执行中断",
};
const phaseLabel = {
  understanding: "理解需求",
  exploring: "探索仓库",
  planning: "制定计划",
  implementing: "修改代码",
  verifying: "测试验证",
  repairing: "修复问题",
  completed: "执行完成",
};
function App() {
  const [query, setQuery] = useState("");
  const [issuesOnly, setIssuesOnly] = useState(false);
  const [follow, setFollow] = useState(true);
  const timeline = useRef(null);
  const [threadProject, setThreadProject] = useState(null);
  const [skills, setSkills] = useState([]),
    [skillChoice, setSkillChoice] = useState("default");
  const [tasks, setTasks] = useState([]),
    [env, setEnv] = useState({}),
    [jobs, setJobs] = useState([]),
    [selected, setSelected] = useState("DEV-001"),
    [jobId, setJobId] = useState(() =>
      new URLSearchParams(location.search).get("job"),
    ),
    [refreshKey, setRefreshKey] = useState(0),
    [job, setJob] = useState(null),
    [events, setEvents] = useState([]),
    [diffInfo, setDiff] = useState({}),
    [tab, setTab] = useState("verification"),
    [error, setError] = useState(""),
    [busy, setBusy] = useState(false),
    [form, setForm] = useState({ title: "", description: "", criteria: "" }),
    [replay, setReplay] = useState(false),
    [playing, setPlaying] = useState(false),
    [position, setPosition] = useState(0),
    [speed, setSpeed] = useState(1),
    [caseIndex, setCaseIndex] = useState(0);
  const cursor = useRef(0),
    selection = useRef(null);
  const refresh = () =>
    api("/jobs")
      .then(setJobs)
      .catch((e) => setError(e.message));
  useEffect(() => {
    api("/skills")
      .then(setSkills)
      .catch((e) => setError(e.message));
    Promise.all([api("/tasks"), api("/environment"), api("/jobs")])
      .then(([t, e, j]) => {
        setTasks(t);
        setEnv(e);
        setJobs(j);
        const running = j.find((item) =>
          ["queued", "running", "waiting"].includes(item.status),
        );
        if (running && !jobId && !selection.current && !e.nl_enabled)
          choose(running.job_id);
      })
      .catch((e) => setError(e.message));
  }, []);
  useEffect(() => {
    const timer = setInterval(() => {
      api("/jobs")
        .then(setJobs)
        .catch((e) => setError(e.message));
    }, 3000);
    return () => clearInterval(timer);
  }, []);
  useEffect(() => {
    if (!jobId) return;
    selection.current = jobId;
    cursor.current = 0;
    setEvents([]);
    setJob(null);
    setDiff({});
    let alive = true;
    let timer;
    const poll = async () => {
      try {
        const [j, e] = await Promise.all([
          api("/jobs/" + jobId),
          api("/jobs/" + jobId + "/events?offset=" + cursor.current),
        ]);
        const running = ["queued", "running", "waiting"].includes(j.status);
        const d = running ? {} : await api("/jobs/" + jobId + "/diff");
        if (!alive) return;
        setJob(j);
        setSelected(
          j.mode === "smoke"
            ? "smoke"
            : j.task.id.startsWith("DEV-")
              ? j.task.id
              : "custom",
        );
        setError("");
        setEvents((old) => [...old, ...e.events]);
        cursor.current = e.offset;
        setDiff(d);
        refresh();
        if (running || e.events.length === 500) timer = setTimeout(poll, 1000);
      } catch (e) {
        if (alive) {
          setError(e.message);
          timer = setTimeout(poll, 3000);
        }
      }
    };
    poll();
    return () => {
      alive = false;
      clearTimeout(timer);
    };
  }, [jobId, refreshKey]);
  useEffect(() => {
    if (!playing) return;
    const timer = setInterval(
      () =>
        setPosition((p) => {
          if (p >= events.length) {
            setPlaying(false);
            return p;
          }
          return p + 1;
        }),
      1000 / speed,
    );
    return () => clearInterval(timer);
  }, [playing, speed, events.length]);
  const clearJob = () => {
    selection.current = null;
    setJobId(null);
    setReplay(false);
    setPlaying(false);
    setIssuesOnly(false);
    setFollow(true);
    setTab("verification");
    setJob(null);
    setEvents([]);
    setDiff({});
  };
  const choose = (id) => {
    history.replaceState(null, "", id ? "?job=" + id : location.pathname);
    selection.current = id;
    setJobId(id);
    setQuery("");
    setIssuesOnly(false);
    setFollow(true);
    setTab("verification");
    setReplay(false);
    setPlaying(false);
    setPosition(0);
    setError("");
    const selectedJob = jobs.find((j) => j.job_id === id);
    if (selectedJob)
      setSelected(
        selectedJob.mode === "smoke"
          ? "smoke"
          : selectedJob.task.id.startsWith("DEV-")
            ? selectedJob.task.id
            : "custom",
      );
  };
  const start = async (smoke = false) => {
    setBusy(true);
    setError("");
    try {
      const body = smoke
        ? { smoke: true }
        : selected === "custom"
          ? {
              title: job?.task.title || form.title,
              description: job?.task.description || form.description,
              acceptance_criteria:
                job?.task.acceptance_criteria ||
                form.criteria.split("\n").filter((x) => x.trim()),
            }
          : { issue_id: selected };
      if (skillChoice !== "default") {
        body.skill = ["off", "auto"].includes(skillChoice)
          ? { mode: skillChoice }
          : { mode: "manual", name: skillChoice };
      }
      const j = await post("/jobs", body);
      choose(j.job_id);
      refresh();
    } catch (e) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  };
  const resume = async () => {
    setBusy(true);
    try {
      await post("/jobs/" + jobId + "/resume", {});
      if (selection.current === jobId) {
        setReplay(false);
        setPlaying(false);
        setRefreshKey((x) => x + 1);
      }
      refresh();
    } catch (e) {
      if (selection.current === jobId) setError(e.message);
    } finally {
      setBusy(false);
    }
  };
  const compare = async () => {
    setBusy(true);
    setError("");
    try {
      const c = await post("/jobs/" + jobId + "/compare", {});
      setJob((j) =>
        selection.current === jobId &&
        j?.job_id === jobId &&
        j.run_id === c.run_id
          ? { ...j, comparison: c }
          : j,
      );
    } catch (e) {
      if (selection.current === jobId) setError(e.message);
    } finally {
      setBusy(false);
    }
  };
  const task = job?.task || tasks.find((t) => t.id === selected),
    active = jobs.some((j) =>
      ["queued", "running", "waiting"].includes(j.status),
    ),
    visible = replay ? events.slice(0, position) : events,
    result = job?.result,
    verifiedComparison =
      result?.status === "completed" &&
      job.comparison?.source === "verified_snapshot" &&
      job.comparison.run_id === result.run_id &&
      result.verification?.candidate_sha256 &&
      job.comparison.candidate_sha256 === result.verification.candidate_sha256,
    record = job?.evaluation?.skill ?? result?.skill,
    binding = record?.binding ?? job?.skill_binding,
    coverage =
      (verifiedComparison && job.comparison.acceptance_coverage) ||
      (result?.verification?.candidate_sha256 &&
        job.evaluation?.run_id === result.run_id &&
        job.evaluation?.issue_id === result.task_id &&
        job.evaluation?.verification?.candidate_sha256 ===
          result.verification.candidate_sha256 &&
        job.evaluation?.acceptance_coverage) ||
      result?.acceptance_coverage ||
      [],
    diff = diffInfo.diff,
    evaluation = job?.evaluation;
  const requests = Array.isArray(job?.requests) ? job.requests : [];
  const reported = requests.filter((r) => Number.isFinite(r.total_tokens));
  const tokenUsage =
    evaluation?.token_usage ??
    (reported.length
      ? reported.reduce((sum, r) => sum + r.total_tokens, 0) +
        (reported.length < requests.length
          ? `（部分，${reported.length}/${requests.length} 次）`
          : "")
      : job?.mode === "smoke"
        ? "不适用"
        : "未获取");
  const latestPhase = [...visible]
    .reverse()
    .find((e) => e.data?.to || e.data?.phase);
  const phase = latestPhase?.data?.to || latestPhase?.data?.phase;
  const stageIndex = {
    understanding: 0,
    exploring: 1,
    planning: 2,
    implementing: 3,
    repairing: 3,
    verifying: 4,
    completed: 5,
  };
  const stage = stageIndex[phase];
  const visited = new Set(
    visible.map((e) => stageIndex[e.data?.to || e.data?.phase]),
  );
  const finished = (i) =>
    visited.has(i) && (i < stage || phase === "completed");
  const chosenSkill = skills.find((m) => m.name === skillChoice);
  const matches = jobs.filter((j) =>
    [
      j.task.title,
      j.task.id,
      j.model,
      j.run_id,
      j.task.metadata?.project_name,
    ].some((value) =>
      value?.toLowerCase().includes(query.trim().toLowerCase()),
    ),
  );
  const live = ["running", "queued", "waiting"].includes(job?.status);
  const issues = visible.filter(isIssue).length;
  useEffect(() => {
    const node = timeline.current;
    if (node && follow && (live || replay || result))
      node.scrollTop = node.scrollHeight;
  }, [visible.length, follow, live, replay, result, issuesOnly]);
  function newTask() {
    clearJob();
    setSelected("custom");
    setQuery("");
    setSkillChoice("default");
    history.replaceState(null, "", location.pathname);
    requestAnimationFrame(() =>
      document.querySelector(".custom input")?.focus(),
    );
  }
  return (
    <div className="shell">
      <aside className="sidebar">
        <a className="brand" href="/">
          <span className="brand-icon">
            <Terminal size={22} />
          </span>
          DevPilot<span className="version">V1</span>
        </a>
        <button className="new-task" onClick={newTask}>
          <Plus size={17} />
          新建任务
        </button>
        <div className="nav active">
          <LayoutDashboard size={17} />
          研发工作台
          <span className="nav-dot" />
        </div>
        <div className="section-label">
          <History size={14} />
          运行记录
          <button
            title="刷新记录"
            onClick={() => refresh().catch((e) => setError(e.message))}
          >
            <RefreshCw size={13} />
          </button>
        </div>
        <label className="history-search">
          <Search size={16} />
          <input
            type="search"
            value={query}
            placeholder="搜索运行记录"
            aria-label="搜索运行记录"
            onChange={(e) => setQuery(e.target.value)}
          />
        </label>
        <div className="history">
          {jobs.length === 0 ? (
            <div className="history-empty">暂无运行记录</div>
          ) : !matches.length ? (
            <div className="history-empty">没有匹配的记录</div>
          ) : (
            matches.map((j) => (
              <button
                className={
                  "history-item " + (j.job_id === jobId ? "chosen" : "")
                }
                key={j.job_id}
                onClick={() => choose(j.job_id)}
              >
                <span className={"dot " + j.status} />
                <span>
                  <strong>{j.task.title}</strong>
                  <small>
                    {j.task.metadata?.project_name &&
                      j.task.metadata.project_name + " · "}
                    {j.mode === "smoke"
                      ? "流程自检"
                      : j.mode === "unknown"
                        ? "旧记录 · 来源未知"
                        : "真实模型"}{" "}
                    · {statusLabel[j.status]}
                  </small>
                  <small>
                    {j.model} ·{" "}
                    {new Date(j.created_at).toLocaleString("zh-CN", {
                      month: "2-digit",
                      day: "2-digit",
                      hour: "2-digit",
                      minute: "2-digit",
                      hour12: false,
                    })}
                  </small>
                </span>
              </button>
            ))
          )}
        </div>
        <div className="sidebar-bottom">
          <span className="online" />
          本地工作区
          <div>
            {env.runtime || "LangGraph"} ·{" "}
            {env.llm_backend === "openai" ? "OpenAI SDK" : "LangChain"}
          </div>
        </div>
      </aside>
      <main>
        <header>
          <span>
            <Layers size={16} /> 工作空间 <ChevronRight size={14} />{" "}
            <b>研发工作台</b>
          </span>
          <a href="?view=evaluations" className="eval-link">
            <ChartNoAxesColumn size={16} />
            评测中心
          </a>
          <span className="local-tag">
            <span className="online" /> 仅本机运行
          </span>
        </header>
        <section className="heading">
          <h1>
            {job
              ? job.task.title
              : selected === "custom"
                ? "自定义研发任务"
                : "研发工作台"}
          </h1>
          {job && (
            <a href="#results" className="jump">
              <ArrowDown size={15} />
              查看结果
            </a>
          )}
        </section>
        {error && (
          <div role="alert" className="error">
            <AlertCircle size={18} />
            {error}
            <button onClick={() => setError("")}>关闭</button>
          </div>
        )}
        {env.nl_enabled && (
          <Conversation
            onProject={setThreadProject}
            projects={env.projects}
            api={api}
            post={post}
            jobs={jobs}
            job={job}
            refresh={refresh}
            clearJob={clearJob}
            linked={job?.task?.metadata?.conversation_id}
            onJob={(id) => {
              choose(id);
              refresh();
            }}
          />
        )}
        <div className="metrics">
          <Metric
            icon={<FolderGit2 size={20} />}
            label="目标项目"
            value={
              job?.task?.metadata?.project_name ||
              (!job && threadProject) ||
              env.repository
            }
            detail={
              job?.managed || (!job && threadProject)
                ? "当前会话项目"
                : "经典任务默认项目"
            }
          />
          <Metric
            icon={<Cpu size={20} />}
            label="执行模型"
            value={job?.model || env.model || "读取中"}
            detail={
              job?.mode === "smoke"
                ? "确定性流程自检"
                : env.configured
                  ? "已读取服务端配置"
                  : "尚未配置 API Key"
            }
          />
          <Metric
            icon={<Clock size={19} />}
            label="运行状态"
            value={
              job ? statusLabel[job.status] : active ? "正在执行" : "等待任务"
            }
            detail={
              result
                ? `${result.total_steps} 步 · ${(result.duration_ms / 1000).toFixed(1)} 秒`
                : live
                  ? phaseLabel[phase] || "准备工作区"
                  : "独立工作区"
            }
          />
          <Metric
            icon={<CheckCircle2 size={19} />}
            label="验收覆盖"
            value={
              coverage.length
                ? `${coverage.filter((c) => c.status === "verified").length} / ${coverage.length}`
                : "—"
            }
            detail={
              verifiedComparison
                ? "含业务快照核验"
                : coverage.length
                  ? "已验证 / 全部条件"
                  : "等待验证结果"
            }
          />
        </div>
        <div className={job ? "workgrid has-run" : "workgrid"}>
          <section className="panel task-panel">
            <div className="panel-title">
              <span>
                <FileCode2 size={18} />
                任务配置
              </span>
              <span className="mini-tag">{task?.id}</span>
            </div>
            <label className="field-label" htmlFor="task">
              选择研发任务
            </label>
            <select
              id="task"
              value={selected}
              onChange={(e) => {
                clearJob();
                setSelected(e.target.value);
                history.replaceState(null, "", location.pathname);
              }}
            >
              {tasks.map((t) => (
                <option key={t.id} value={t.id}>
                  {t.id} · {t.title}
                </option>
              ))}
              {selected === "smoke" && (
                <option value="smoke" disabled>
                  流程自检：计算器修复
                </option>
              )}
              <option value="custom">自定义项目需求（{env.repository}）</option>
            </select>
            <label htmlFor="skill" className="field-label">
              新任务技能
            </label>
            <select
              id="skill"
              value={skillChoice}
              onChange={(e) => setSkillChoice(e.target.value)}
            >
              <option value="default">服务端默认（自检默认关闭）</option>
              <option value="off">关闭</option>
              {skills.length > 0 && (
                <option value="auto">根据需求自动选择</option>
              )}
              {skills.map((m) => (
                <option key={m.name} value={m.name} disabled={!m.available}>
                  {m.name} · {m.version}
                  {m.available ? "" : "（权限不足）"}
                </option>
              ))}
            </select>
            {chosenSkill && (
              <small className="skill-note">{chosenSkill.description}</small>
            )}
            {selected === "custom" && !job ? (
              <div className="custom">
                <input
                  aria-label="需求标题"
                  placeholder="需求标题"
                  value={form.title}
                  onChange={(e) => setForm({ ...form, title: e.target.value })}
                />
                <textarea
                  aria-label="需求描述"
                  placeholder="详细描述需要实现的行为"
                  value={form.description}
                  onChange={(e) =>
                    setForm({ ...form, description: e.target.value })
                  }
                />
                <textarea
                  aria-label="验收条件"
                  placeholder="验收条件，每行一条"
                  value={form.criteria}
                  onChange={(e) =>
                    setForm({ ...form, criteria: e.target.value })
                  }
                />
              </div>
            ) : (
              <>
                <h2>{task?.title || "正在读取任务"}</h2>
                {task?.description && (
                  <details
                    className="task-description"
                    key={task.id}
                    open={task.description.length < 55}
                  >
                    <summary>需求说明</summary>
                    <p className="description">{task.description.trim()}</p>
                  </details>
                )}
                <div className="field-label">
                  验收条件 · {task?.acceptance_criteria?.length}
                </div>
                <ul className="criteria">
                  {task?.acceptance_criteria?.map((c, i) => (
                    <li key={i}>
                      <span>{String(i + 1).padStart(2, "0")}</span>
                      {c}
                    </li>
                  ))}
                </ul>
              </>
            )}
            <div className="task-footer">
              <div className="budget">
                <SlidersHorizontal size={13} /> 预算上限 {env.max_steps || "—"}{" "}
                步 · {env.max_run_seconds || "—"} 秒
              </div>
              <button
                className="primary"
                disabled={
                  !env.configured ||
                  busy ||
                  active ||
                  selected === "smoke" ||
                  !!job?.task?.metadata?.conversation_id
                }
                onClick={() => start()}
              >
                <Play size={16} />
                {active ? "任务执行中" : "启动真实任务"}
                <ArrowUpRight size={16} />
              </button>
              <button
                className={
                  env.configured && selected !== "smoke"
                    ? "secondary"
                    : "primary smoke"
                }
                disabled={busy || active}
                onClick={() => start(true)}
              >
                <FlaskConical size={15} />
                流程自检：计算器修复
              </button>
              <small>
                {env.configured
                  ? "自检不调用模型，不计入业务评测。"
                  : "配置 API Key 后可启动真实任务。"}
              </small>
            </div>
          </section>
          <section className="panel execution">
            <div className="panel-title">
              <span>
                <Activity size={18} />
                执行过程{" "}
                {job && (
                  <em className={"badge " + job.status}>
                    {statusLabel[job.status]}
                  </em>
                )}
              </span>
              {visible.length > 0 && (
                <button
                  className="filter"
                  aria-pressed={issuesOnly}
                  onClick={() => setIssuesOnly(!issuesOnly)}
                >
                  <ListFilter size={15} />
                  {issuesOnly ? "显示全部" : "只看异常"} ·{" "}
                  {issuesOnly ? visible.length : issues}
                </button>
              )}
            </div>
            <div className="phase-track" aria-label="执行阶段">
              {["理解", "探索", "计划", "修改", "验证", "交付"].map((p, i) => (
                <span
                  key={p}
                  className={
                    finished(i)
                      ? "past-phase"
                      : i === stage
                        ? "current-phase"
                        : ""
                  }
                  aria-current={i === stage ? "step" : undefined}
                >
                  <i>{finished(i) ? <Check size={14} /> : i + 1}</i>
                  <b>{p}</b>
                </span>
              ))}
            </div>
            <PlanProgress events={visible} />
            {job && !["running", "queued", "waiting"].includes(job.status) && (
              <div className="replay">
                <button
                  onClick={() => {
                    setFollow(true);
                    setIssuesOnly(false);
                    setReplay(true);
                    setPosition(0);
                    setPlaying(true);
                  }}
                >
                  <Play size={13} />
                  历史回放
                </button>
                {replay && (
                  <>
                    <b>
                      历史回放 {position}/{events.length}
                    </b>
                    <button onClick={() => setPlaying(!playing)}>
                      {playing ? "暂停" : "继续"}
                    </button>
                    <select
                      aria-label="回放速度"
                      value={speed}
                      onChange={(e) => setSpeed(Number(e.target.value))}
                    >
                      <option value={1}>1×</option>
                      <option value={2}>2×</option>
                      <option value={4}>4×</option>
                    </select>
                    <button
                      onClick={() => {
                        setReplay(false);
                        setPlaying(false);
                      }}
                    >
                      查看全部
                    </button>
                  </>
                )}
              </div>
            )}
            <div
              ref={timeline}
              className="timeline"
              onScroll={(e) => {
                const node = e.currentTarget;
                if (node.scrollHeight > node.clientHeight)
                  setFollow(
                    node.scrollHeight - node.scrollTop - node.clientHeight < 20,
                  );
              }}
            >
              {!visible.length ? (
                <div className="empty">
                  <div className="illustration" aria-hidden="true">
                    <div className="console">
                      <Terminal size={24} />
                      <i />
                      <i />
                      <i />
                    </div>
                    <span>
                      <GitBranch size={22} />
                    </span>
                    <span>
                      <Check size={22} />
                    </span>
                  </div>
                  <h3>{job ? "等待执行事件" : "等待启动任务"}</h3>
                  <p>
                    {job
                      ? "收到事件后将自动更新"
                      : "启动研发任务或运行自检，在这里查看执行进度。"}
                  </p>
                </div>
              ) : issuesOnly && !issues ? (
                <div className="empty">当前没有异常事件</div>
              ) : (
                visible.map(
                  (e, i) =>
                    (!issuesOnly || isIssue(e)) && (
                      <Event key={i} event={e} index={i} />
                    ),
                )
              )}
            </div>
            {visible.length > 0 && (
              <div className="log-tools">
                <span>
                  <Radio size={14} /> {replay ? "回放" : live ? "实时" : "共"}{" "}
                  {visible.length} 条事件
                </span>
                {!issuesOnly && (
                  <button
                    onClick={() => {
                      const node = timeline.current;
                      if (follow) node.scrollTop = 0;
                      else node.scrollTop = node.scrollHeight;
                      setFollow(!follow);
                    }}
                  >
                    {follow ? "回到开头" : "跳到最新"}
                  </button>
                )}
              </div>
            )}
            <div className="evidence-note">
              <GitBranch size={14} />
              {job?.run_id || "等待生成 Run ID"}
              <span>
                {job?.mode === "smoke"
                  ? "流程自检 · 非业务能力证明"
                  : job
                    ? job.mode === "unknown"
                      ? "旧记录 · 来源未知"
                      : "真实模型 · 证据持续落盘"
                    : "执行记录保存在本机"}
              </span>
            </div>
          </section>
        </div>
        <section id="results" className="panel results">
          <div className="result-top">
            <div className="tabs">
              {[
                ["verification", "验证结果"],
                ["diff", "代码 Diff"],
                ["business", "业务效果"],
              ].map(([id, label]) => (
                <button
                  className={tab === id ? "selected" : ""}
                  key={id}
                  onClick={() => setTab(id)}
                >
                  {id === "verification" ? (
                    <ClipboardCheck size={16} />
                  ) : id === "diff" ? (
                    <Code2 size={16} />
                  ) : (
                    <ChartNoAxesColumn size={16} />
                  )}
                  {label}
                </button>
              ))}
            </div>
          </div>
          {tab === "verification" ? (
            <div className="verification">
              <div>
                <h3>需求验收</h3>
                <p>
                  测试通过不自动代表所有自然语言条件已满足。未绑定检查的条件保持“未验证”。
                </p>
                {job?.error && job.status !== "completed" && (
                  <div className="error">{job.error}</div>
                )}
                {job?.recovery && (
                  <div>
                    <p>{job.recovery.reason}</p>
                    {job.recovery.allowed && (
                      <button disabled={busy || active} onClick={resume}>
                        从检查点继续
                      </button>
                    )}
                  </div>
                )}
                {job && (
                  <details open>
                    <summary>
                      运行技能 ·{" "}
                      {binding?.selection.name ??
                        (binding ? "未启用" : "历史未知")}
                      {binding?.version && " " + binding.version}
                    </summary>
                    {binding && (
                      <p>
                        {
                          {
                            manual: "手动指定",
                            auto: "自动选择",
                            off: "已关闭",
                          }[binding.options.mode]
                        }
                        {binding.options.mode === "auto" &&
                          " · " +
                            ({
                              low_score: "匹配度不足",
                              ambiguous: "多个技能匹配",
                              matched: "命中触发词",
                            }[binding.selection.reason] ||
                              binding.selection.reason)}
                        {record &&
                          " · 注入 " +
                            record.injections +
                            " 次 / " +
                            record.characters +
                            " 字符 · 降级 " +
                            record.reductions +
                            " 次 · 拒绝 " +
                            record.denials +
                            " 次"}
                      </p>
                    )}
                    {binding && (
                      <small>
                        可用工具 {binding.effective_tools.join(" · ") || "无"}
                      </small>
                    )}
                  </details>
                )}
                <div className="evidence-cards">
                  <div>
                    <small>运行状态</small>
                    <strong>{statusLabel[job?.status] || "等待执行"}</strong>
                  </div>
                  <div>
                    <small>综合评测</small>
                    <strong>
                      {evaluation?.evaluation_status ||
                        (job?.mode === "smoke" ? "不适用" : "尚未评测")}
                    </strong>
                  </div>
                  <div>
                    <small>独立隐藏验收</small>
                    <strong>
                      {evaluation?.verification?.hidden?.status ||
                        (job?.mode === "smoke" ? "不适用" : "尚未评测")}
                    </strong>
                  </div>
                  <div>
                    <small>可见测试</small>
                    <strong>
                      {result?.verification?.checks?.find(
                        (c) => c.name === "visible_tests",
                      )?.result?.status ||
                        evaluation?.verification?.visible?.status ||
                        "未获取"}
                    </strong>
                  </div>
                  <div>
                    <small>模型请求次数</small>
                    <strong>
                      {evaluation?.llm_requests ??
                        result?.budget?.llm_requests ??
                        "未获取"}
                    </strong>
                  </div>
                  <div>
                    <small>Token 用量</small>
                    <strong>{tokenUsage}</strong>
                  </div>
                </div>
              </div>
              <div className="coverage">
                {coverage.length ? (
                  coverage.map((c, i) => (
                    <div key={i}>
                      <span
                        className={
                          "badge " +
                          (c.status === "verified"
                            ? "completed"
                            : c.status === "failed"
                              ? "failed"
                              : "unknown")
                        }
                      >
                        {c.status === "verified"
                          ? "已验证"
                          : c.status === "failed"
                            ? "失败"
                            : "未验证"}
                      </span>
                      <span>
                        {c.criterion}
                        <small
                          style={{ display: "block", overflowWrap: "anywhere" }}
                        >
                          {c.checks?.join(" · ")} {c.reason}
                        </small>
                      </span>
                    </div>
                  ))
                ) : (
                  <p>
                    {result
                      ? "本次运行没有逐条验收记录。"
                      : "运行完成后，这里展示逐条验收覆盖和结果。"}
                  </p>
                )}
                <details>
                  <summary>查看原始验证证据</summary>
                  <pre>
                    {JSON.stringify(
                      {
                        coverage,
                        verification: result?.verification,
                        evaluation: evaluation?.verification,
                      },
                      null,
                      2,
                    )}
                  </pre>
                </details>
              </div>
            </div>
          ) : tab === "diff" ? (
            <div className="diff">
              <div className="code-heading">
                <FileCode2 size={15} />
                {diffInfo.diagnostic ? (
                  "工作区诊断差异（未验证）"
                ) : diffInfo.unavailable ? (
                  "诊断差异不可用"
                ) : (
                  <>
                    final.diff <span>来自当前运行产物</span>
                  </>
                )}
              </div>
              <pre>
                {diff
                  ? diff.split("\n").map((line, i) => (
                      <div
                        key={i}
                        className={
                          line.startsWith("+")
                            ? "addition"
                            : line.startsWith("-")
                              ? "deletion"
                              : ""
                        }
                      >
                        <span className="line-number">{i + 1}</span>
                        {line || " "}
                      </div>
                    ))
                  : diffInfo.unavailable
                    ? "无法安全读取工作区或基线。"
                    : "暂无代码差异。"}
              </pre>
            </div>
          ) : (
            <div className="business">
              <div className="business-heading">
                <div>
                  <h3>订单筛选 · 修改前后对比</h3>
                  <p>
                    相同订单数据，实际应用路由响应。每次比较使用独立数据库。
                  </p>
                </div>
                <button
                  className="primary"
                  disabled={
                    busy ||
                    job?.task.id !== "DEV-001" ||
                    job?.mode !== "real" ||
                    !["completed", "failed"].includes(job?.status)
                  }
                  onClick={compare}
                >
                  <Play size={15} />
                  {busy ? "正在核验" : "运行业务对比"}
                </button>
              </div>
              <div className="case-tabs">
                {[
                  "仅查看 paid 订单",
                  "非法状态返回 400",
                  "不传状态保持兼容",
                ].map((s, i) => (
                  <button
                    className={caseIndex === i ? "selected" : ""}
                    key={s}
                    onClick={() => setCaseIndex(i)}
                  >
                    {s}
                  </button>
                ))}
              </div>
              {job?.comparison ? (
                <>
                  <div className="comparison">
                    {["before", "after"].map((side) => {
                      const data = job.comparison[side],
                        c = data?.cases?.[caseIndex];
                      return (
                        <div key={side}>
                          <h4>
                            {side === "before"
                              ? "修改前 · 缺陷起点"
                              : "修改后 · Agent 候选代码"}
                            {c && (
                              <span
                                className={
                                  "badge " + (c.passed ? "completed" : "failed")
                                }
                              >
                                {c.passed == null
                                  ? "缺少基线"
                                  : c.passed
                                    ? "检查通过"
                                    : "检查失败"}
                              </span>
                            )}
                          </h4>
                          <code>
                            {c?.request || "执行异常"} · HTTP {c?.status || "—"}
                          </code>
                          {Array.isArray(c?.body) && (
                            <table className="orders-table">
                              <thead>
                                <tr>
                                  <th>订单</th>
                                  <th>状态</th>
                                  <th>金额</th>
                                </tr>
                              </thead>
                              <tbody>
                                {c.body.map((order, i) => (
                                  <tr key={order.id ?? i}>
                                    <td>#{order.id}</td>
                                    <td>
                                      <span
                                        className={
                                          "badge " +
                                          (order.status === "paid"
                                            ? "completed"
                                            : "unknown")
                                        }
                                      >
                                        {order.status}
                                      </span>
                                    </td>
                                    <td>{order.total_amount}</td>
                                  </tr>
                                ))}
                              </tbody>
                            </table>
                          )}
                          <details open={!Array.isArray(c?.body)}>
                            <summary>原始接口响应</summary>
                            <pre>
                              {JSON.stringify(c?.body || data?.error, null, 2)}
                            </pre>
                          </details>
                        </div>
                      );
                    })}
                  </div>
                  <p className="hash">
                    {job.comparison.source === "verified_snapshot"
                      ? "验证快照"
                      : "诊断快照（不计入验收）"}{" "}
                    SHA-256：{job.comparison.candidate_sha256}
                    <br />
                    证据时间：{job.comparison.created_at}
                  </p>
                </>
              ) : (
                <div className="business-empty">
                  完成真实 DEV-001 运行后，可核验订单筛选效果。
                  <br />
                  其他任务暂未提供专用业务对比；请查看验证结果和代码 Diff。
                </div>
              )}
            </div>
          )}
        </section>
        <footer>DevPilot / Agent Engineering Lab</footer>
      </main>
    </div>
  );
}
function Metric({ icon, label, value, detail }) {
  return (
    <div className="metric">
      <div className="metric-label">
        {label}
        {icon}
      </div>
      <strong>{value}</strong>
      <small>{detail}</small>
    </div>
  );
}
const planTriggers = {
  implementation_tests: "需求同时涉及功能修改和新增测试，写入前需要文件计划",
  criteria_count: "验收条件达到三条，写入前需要文件计划",
  multiple_paths: "需求涉及多个 Python 路径，写入前需要文件计划",
};
const repairAdvice = {
  assertion: "核对断言期望值和实际值，追踪输入与计算过程",
  signature: "检查函数签名、属性和调用方是否一致",
  imports: "检查包结构和模块导入路径",
  syntax: "核对报错行的语法和缩进",
  patch: "核对目标文件的最新内容，缩小补丁范围",
  dependency: "先完成前置文件或修订计划依赖",
  resource: "检查超时和输出限制，缩小测试范围定位问题",
  collection: "检查测试路径、收集规则及收集错误",
};
function isIssue(e) {
  return (
    [
      "run_failed",
      "repair_guidance",
      "decision_redirected",
      "skill_tool_denied",
    ].includes(e.event) || e.data?.success === false
  );
}
function Event({ event: e, index }) {
  const d = e.data || {},
    bad = isIssue(e);
  return (
    <article className={"event " + (bad ? "bad" : "")}>
      <div className="event-marker">
        {bad ? <AlertCircle size={15} /> : <CheckCircle2 size={15} />}
      </div>
      <div className="event-body">
        <div className="event-heading">
          <strong>
            {d.tool ||
              {
                skill_selected: "选定技能",
                skill_rendered: "加载技能指引",
                skill_abstained: "未选择技能",
                skill_restored: "恢复技能",
                skill_tool_denied: "工具受限",
                agent_decision: "模型决策",
                verifier_started: "独立验证",
                verifier_result: "验证结果",
                run_failed: "执行失败",
                run_completed: "完成交付",
                plan_progress: "开发计划",
              }[e.event] ||
              phaseLabel[d.to || d.phase] ||
              {
                repair_guidance: "修复建议",
                decision_redirected: "调整下一步",
              }[e.event] ||
              e.event}
          </strong>
          <small>
            {new Date(e.timestamp).toLocaleTimeString("zh-CN", {
              hour12: false,
            })}
          </small>
        </div>
        <p>
          {{
            skill_selected: d.binding?.selection?.name,
            skill_rendered: `本次注入 ${d.chars} 字符${d.reduced ? "，已按预算精简" : ""}`,
            skill_restored: "沿用检查点的技能设置",
            skill_abstained: "本次任务不使用技能指引",
            skill_tool_denied: "当前技能权限不允许调用此工具",
            agent_decision: {
              action: "准备调用工具",
              finish: "申请交付",
              plan_update: "调整开发计划",
            }[d.decision_type],
            run_started: planTriggers[d.plan_trigger] || "已读取需求与验收条件",
            repair_guidance: d.repeated_after_change
              ? "修改后同一测试仍然失败，请重新检查调用方、依赖或测试夹具"
              : repairAdvice[d.category] || "查看原始报错，补充诊断信息",
            decision_redirected:
              d.reason === "file_plan_required"
                ? "已拦下提前写入或交付，等待模型提交文件计划"
                : "本轮没有新改动，已跳过重复失败的操作",
            tool_called: "调用受控工具",
            tool_result:
              d.success === false
                ? "工具返回失败，交由 Runtime 处理"
                : "工具执行结果已记录",
            verifier_started: "正在执行独立最终验证",
            verifier_result: d.success ? "最终验证通过" : "最终验证未通过",
            run_completed: "执行完成，交付产物已保存",
            run_failed: "执行失败，诊断证据已保留",
            phase_changed: "阶段推进",
            plan_progress: "开发计划进度已更新",
          }[e.event] || e.event}
        </p>
        {d.summary && (
          <p className="tool-summary">{String(d.summary).slice(0, 500)}</p>
        )}
        <details>
          <summary>
            事件 {String(index + 1).padStart(2, "0")} · 查看数据
          </summary>
          <pre>{JSON.stringify(d, null, 2)}</pre>
        </details>
      </div>
    </article>
  );
}
createRoot(document.getElementById("root")).render(
  new URLSearchParams(location.search).get("view") === "evaluations" ? (
    <Evaluations api={api} />
  ) : (
    <App />
  ),
);
