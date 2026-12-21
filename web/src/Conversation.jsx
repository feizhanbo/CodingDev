import React, { useState, useEffect, useRef } from "react";
import { MessagesSquare } from "lucide-react";

import { History, Review } from "./ThreadHistory";
const fields = {
  title: "标题",
  description: "需求描述",
  acceptance_criteria: "验收条件（每行一条）",
  constraints: "明确限制",
  assumptions: "建议假设（确认后也将作为约束）",
};
const status = {
  ready: "可以继续开发",
  clarify: "待补充",
  draft: "待确认",
  answer: "只读回答",
  manual: "请转手填任务",
  unsupported: "暂不支持",
  error: "识别失败",
  submitted: "已提交",
  interrupted: "处理中或已中断",
};
const flatten = (d) =>
  Object.fromEntries(
    Object.entries(d || {}).map(([k, v]) => [
      k,
      Array.isArray(v) ? v.join("\n") : v,
    ]),
  );
function draftValue(form) {
  return Object.fromEntries(
    Object.entries(form).map(([k, v]) => [
      k,
      ["title", "description"].includes(k)
        ? v
        : v
            .split("\n")
            .map((s) => s.trim())
            .filter(Boolean),
    ]),
  );
}

export default function Conversation({
  projects,
  onProject,
  api,
  post,
  jobs,
  job,
  refresh,
  onJob,
  linked,
  clearJob,
}) {
  const defaultId = projects.find((p) => p.default).id;
  const [project, setProject] = useState(
    () =>
      projects.find((p) => p.id === sessionStorage.getItem("activeProject"))
        ?.id || defaultId,
  );
  const selected = projects.find((p) => p.id === project);
  const [inspection, inspect] = useState(null);
  useEffect(() => {
    onProject(selected?.name);
    inspect(null);
  }, [project, onProject, selected]);
  const [c, setC] = useState(null),
    [text, setText] = useState(""),
    [form, setForm] = useState({}),
    [busy, setBusy] = useState(false),
    [error, setError] = useState("");
  const pending = useRef(null);
  const [visible, show] = useState(12);
  const path = "/conversations";
  const id = c?.id;
  const url = path + "/" + id;
  const dirty =
    JSON.stringify(form) !== JSON.stringify(flatten(c?.result?.draft));
  function display(data) {
    show(12);
    if (data) {
      const key = data.project || defaultId;
      setProject(key);
      sessionStorage.setItem("activeProject", key);
    }
    setC(data);
    setForm(flatten(data?.result?.draft));
    setError("");
    setText("");
    if (
      data &&
      !data.job_id &&
      !new URLSearchParams(location.search).has("job")
    )
      history.replaceState(null, "", "?thread=" + data.id);
    if (data) sessionStorage.setItem("conversation", data.id);
    else sessionStorage.removeItem("conversation");
  }
  useEffect(() => {
    const params = new URLSearchParams(location.search);
    if (!linked && params.has("job")) return;
    const last =
      linked ||
      new URLSearchParams(location.search).get("thread") ||
      sessionStorage.getItem("conversation");
    let alive = true;
    if (last) {
      setBusy(true);
      api(path + "/" + last)
        .then((data) => {
          if (alive) display(data);
        })
        .catch((e) => {
          if (alive) setError(e.message);
        })
        .finally(() => {
          if (alive) setBusy(false);
        });
    }
    return () => {
      alive = false;
    };
  }, [linked]);
  async function run(action) {
    setBusy(true);
    setError("");
    try {
      await action();
    } catch (e) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  }
  function open(id) {
    run(async () => {
      const data = id ? await api(path + "/" + id) : null;
      pending.current = null;
      if (job?.task?.metadata?.conversation_id !== id) clearJob();
      history.replaceState(null, "", id ? "?thread=" + id : location.pathname);
      display(data);
    });
  }
  function switchProject(key) {
    pending.current = null;
    clearJob();
    setProject(key);
    sessionStorage.setItem("activeProject", key);
    history.replaceState(null, "", location.pathname);
    display(null);
  }
  function rename(title, archived) {
    run(async () =>
      display(
        await api(url, {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ revision: c.revision, title, archived }),
        }),
      ),
    );
  }
  function send() {
    run(async () => {
      const message = text.trim();
      if (
        pending.current?.message !== message ||
        pending.current?.project !== project
      )
        pending.current = { message, project, key: crypto.randomUUID() };
      display(
        id
          ? await post(url + "/messages", { message, revision: c.revision })
          : await post(path, pending.current),
      );
      pending.current = null;
    });
  }
  function save() {
    run(async () =>
      display(
        await api(url + "/draft", {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            revision: c.revision,
            draft: draftValue(form),
          }),
        }),
      ),
    );
  }
  function launch() {
    run(async () => {
      const source = await api(url + "/source");
      if (
        source.changed &&
        !confirm(
          "本地项目与会话初始版本有 " +
            source.changed +
            " 个文件不同（最多显示 20 个）：\n" +
            source.paths.join("\n") +
            "\n本次开发将继续使用会话版本，忽略外部修改。要采用本地最新代码，请取消并新建会话。是否继续？",
        )
      )
        return;
      const j = await post(url + "/execute", {
        acknowledge_source: source.digest,
        revision: c.revision,
        key: id + "_" + c.revision,
      });
      display(await api(url));
      onJob(j.job_id);
    });
  }
  return (
    <section className="panel conversation">
      <div className="panel-title">
        <span>
          <MessagesSquare size={17} />
          自然语言研发
        </span>
        <button
          className="secondary"
          disabled={busy}
          onClick={() => {
            if (
              (dirty || text.trim()) &&
              !confirm("将丢弃未保存的内容。继续吗？")
            )
              return;
            open(null);
          }}
        >
          新建会话
        </button>
      </div>
      <div className="dialog">
        <div className="thread-tools">
          <label htmlFor="thread-project">会话项目</label>
          <select
            id="thread-project"
            value={project}
            disabled={busy || dirty || !!text.trim()}
            onChange={(e) => switchProject(e.target.value)}
          >
            {!selected && (
              <option value={project} disabled>
                原项目未登记
              </option>
            )}
            {projects.map((p) => (
              <option key={p.id} value={p.id}>
                {p.name}
                {p.default ? "（默认）" : ""}
              </option>
            ))}
          </select>
          {selected && (
            <button
              className="secondary"
              disabled={busy}
              onClick={() =>
                run(async () =>
                  inspect(await post("/projects/" + project + "/check", {})),
                )
              }
            >
              检查项目
            </button>
          )}
          <small>切换后可打开该项目的历史会话，已有任务继续运行。</small>
        </div>
        {inspection && (
          <div className="inspection" role="status">
            <b>{inspection.issues.length ? "项目需要检查" : "项目检查通过"}</b>
            {inspection.modules} 个 Python 源文件 · {inspection.tests}{" "}
            个测试文件 · {Math.ceil(inspection.bytes / 1024)} KB
            {inspection.issues.map((x) => (
              <div key={x}>{x}</div>
            ))}
            <small>仅检查文件与 pytest 环境，未运行测试。</small>
          </div>
        )}
        {!selected && (
          <div role="alert">请恢复原项目配置，或切换到其他项目。</div>
        )}
        {selected && (
          <History
            project={project}
            key={project}
            api={api}
            c={c}
            open={open}
            disabled={busy || dirty || !!text.trim()}
            restart={(index) => {
              if (confirm("当前草稿将结束，已验收的历史仍会保留。继续吗？"))
                run(async () =>
                  display(
                    await post(url + "/restart", {
                      revision: c.revision,
                      index,
                    }),
                  ),
                );
            }}
            rename={rename}
          />
        )}
        {c?.messages.length > visible && (
          <button className="secondary" onClick={() => show(visible + 20)}>
            查看更早消息
          </button>
        )}
        {c?.messages.slice(-visible).map((m, i) => (
          <div key={i} className={"bubble " + m.role}>
            <b>
              {m.role === "user" ? "我" : "DevPilot"}{" "}
              {m.at && <small>{new Date(m.at).toLocaleString()}</small>}
            </b>
            {m.content}
          </div>
        ))}
        {c && (
          <small>
            {status[c.status]} · {c.result?.intent} · 第 {c.revision} 版 ·
            需求处理 {c.metrics.length} 次请求 · 已知{" "}
            {c.metrics.reduce((n, m) => n + (m.tokens ?? 0), 0)} Token（缺失{" "}
            {c.metrics.filter((m) => m.tokens == null).length} 次）
          </small>
        )}
        {c?.answer?.citations.map((ref, i) => (
          <code key={i}>
            {ref.path}:{ref.line}
          </code>
        ))}
        {selected && !c?.archived && c?.status === "draft" && (
          <fieldset disabled={busy}>
            <legend>任务草稿</legend>
            {Object.entries(fields).map(([k, label]) => (
              <label key={k}>
                {label}
                <textarea
                  aria-label={label}
                  rows={k === "title" ? 1 : k === "acceptance_criteria" ? 4 : 2}
                  value={form[k] || ""}
                  onChange={(e) => setForm({ ...form, [k]: e.target.value })}
                />
              </label>
            ))}
            <button className="secondary" disabled={!dirty} onClick={save}>
              保存修改
            </button>
            <button
              className="primary"
              disabled={dirty || !!text.trim()}
              onClick={launch}
            >
              确认并启动研发
            </button>
          </fieldset>
        )}
        {!selected ? null : c?.job_id ? (
          <Review
            key={c.job_id}
            {...{ c, jobs, job, onJob, run, display, post, refresh }}
            disabled={busy}
          />
        ) : (
          !c?.archived &&
          c?.status !== "manual" && (
            <>
              <textarea
                aria-label="自然语言需求"
                disabled={busy || dirty}
                value={text}
                maxLength={2000}
                rows={3}
                onChange={(e) => setText(e.target.value)}
                placeholder={
                  dirty
                    ? "请先保存草稿"
                    : id
                      ? "补充要求或纠正理解…"
                      : "例如：给订单列表增加金额区间筛选，或者只解释当前分页逻辑。"
                }
              />
              <div className="send">
                <small>
                  发送将调用真实模型。代码问答仅检索源码，修改需确认草稿。
                </small>
                <button
                  className="primary"
                  disabled={busy || dirty || !text.trim()}
                  onClick={send}
                >
                  {busy ? "处理中…" : "发送需求"}
                </button>
              </div>
            </>
          )
        )}
        {error && <div role="alert">{error}</div>}
      </div>
    </section>
  );
}
