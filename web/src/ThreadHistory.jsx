import React, { useEffect, useState } from "react";

export function History({ project, api, c, open, disabled, rename, restart }) {
  const [q, search] = useState(""),
    [archived, archive] = useState(false),
    [rows, set] = useState([]),
    [page, go] = useState(0),
    [error, fail] = useState("");
  useEffect(() => {
    let alive = true;
    const timer = setTimeout(
      () =>
        api(
          "/conversations?project=" +
            project +
            "&limit=21&offset=" +
            20 * page +
            "&archived=" +
            archived +
            "&q=" +
            encodeURIComponent(q),
        )
          .then((data) => {
            if (alive) {
              set(data);
              fail("");
            }
          })
          .catch((e) => {
            if (alive) fail(e.message);
          }),
      150,
    );
    return () => {
      alive = false;
      clearTimeout(timer);
    };
  }, [project, q, archived, page, c?.revision, c?.id]);
  return (
    <fieldset className="thread-history" disabled={disabled}>
      <legend>研发会话</legend>
      <div className="thread-tools">
        <input
          aria-label="搜索会话"
          placeholder="搜索标题"
          value={q}
          onChange={(e) => {
            search(e.target.value);
            go(0);
          }}
        />
        <select
          aria-label="历史会话"
          value={rows.slice(0, 20).some((x) => x.id === c?.id) ? c.id : ""}
          onChange={(e) => {
            if (e.target.value) open(e.target.value);
          }}
        >
          <option value="">打开历史会话</option>
          {rows.slice(0, 20).map((x) => (
            <option value={x.id} key={x.id}>
              {x.title} · {new Date(x.updated).toLocaleDateString()}
            </option>
          ))}
        </select>
        <button
          className="secondary"
          onClick={() => {
            archive(!archived);
            go(0);
          }}
        >
          {archived ? "返回会话" : "已归档"}
        </button>
        {page > 0 && (
          <button className="secondary" onClick={() => go(page - 1)}>
            上一页
          </button>
        )}
        {rows.length > 20 && (
          <button className="secondary" onClick={() => go(page + 1)}>
            下一页
          </button>
        )}
      </div>
      {error && <div role="alert">{error}</div>}
      {c && (
        <div className="thread-tools">
          <b>{c.title}</b>
          <button className="secondary" onClick={() => open(c.id)}>
            刷新
          </button>
          {!c.job_id && (
            <>
              <button
                className="secondary"
                onClick={() => {
                  const title = prompt("会话标题", c.title)?.trim();
                  if (title) rename(title, !!c.archived);
                }}
              >
                重命名
              </button>
              <button
                className="secondary"
                onClick={() => rename(c.title, !c.archived)}
              >
                {c.archived ? "恢复" : "归档"}
              </button>
            </>
          )}
        </div>
      )}
      {c && !c.job_id && !c.archived && (
        <div className="thread-tools">
          <button className="secondary" onClick={() => restart(null)}>
            开始新一轮需求
          </button>
          {c.initial && c.initial !== c.head && (
            <button className="secondary" onClick={() => restart(-1)}>
              恢复初始版本
            </button>
          )}
        </div>
      )}
      {c?.head && (
        <small>
          当前代码版本 {c.head.slice(0, 10)} · 已记录 {c.history?.length || 0}{" "}
          次交付决定
        </small>
      )}
      {c?.history?.map((item, i) => (
        <details key={item.job_id}>
          <summary>
            {item.accepted ? "已接受" : "未采纳"} · {item.title} ·{" "}
            {new Date(item.at).toLocaleDateString()}
          </summary>
          <p>{item.draft.description}</p>
          <ul>
            {item.criteria.map((x, j) => (
              <li key={j}>
                {x}
                {item.criterion_notes?.[j] && (
                  <p>核验记录 · {item.criterion_notes[j]}</p>
                )}
              </li>
            ))}
          </ul>
          <p>{item.note}</p>
          <a href={"?job=" + item.job_id} target="_blank" rel="noreferrer">
            查看运行证据
          </a>
          {item.accepted && (
            <>
              {" "}
              ·{" "}
              {!c.job_id && !c.archived && item.snapshot !== c.head && (
                <button className="secondary" onClick={() => restart(i)}>
                  恢复此版本
                </button>
              )}
              <a href={"/api/conversations/" + c.id + "/export/" + i}>
                增量补丁
              </a>{" "}
              ·{" "}
              <a
                href={
                  "/api/conversations/" +
                  c.id +
                  "/export/" +
                  i +
                  "?cumulative=true"
                }
              >
                累计补丁
              </a>{" "}
              ·{" "}
              <a
                href={
                  "/api/conversations/" + c.id + "/export/" + i + "?bundle=true"
                }
              >
                交付包 ZIP
              </a>
            </>
          )}
        </details>
      ))}
    </fieldset>
  );
}

export function Review({
  c,
  jobs,
  job,
  onJob,
  run,
  display,
  post,
  disabled,
  refresh,
}) {
  const [checked, set] = useState([]),
    [notes, setNotes] = useState({}),
    [note, write] = useState("");
  const current = jobs.find((x) => x.job_id === c.job_id);
  const selected = job?.job_id === c.job_id;
  const criteria = current?.task.acceptance_criteria || [];
  const meta = current?.task?.metadata;
  const overlap = new Set(
    jobs
      .filter(
        (other) =>
          other.managed &&
          other.status === "completed" &&
          other.task.metadata?.project === meta?.project &&
          other.task.metadata?.base_snapshot === meta?.base_snapshot &&
          other.task.metadata?.conversation_id !== c.id,
      )
      .flatMap((other) => other.modified_files || [])
      .filter((file) => current.modified_files?.includes(file)),
  );
  const accept =
    selected && job.status === "completed" && job.result?.verification?.success;
  const submit = (value) =>
    run(async () =>
      display(
        await post("/conversations/" + c.id + "/review", {
          job_id: c.job_id,
          accept: value,
          revision: c.revision,
          checked,
          criterion_notes: criteria.map((_, i) => notes[i] || ""),
          note,
        }),
      ),
    );
  return (
    <fieldset disabled={disabled}>
      <legend>本次开发</legend>
      {overlap.size > 0 && (
        <p role="alert">
          另一个会话从同一版本修改了 {Array.from(overlap).join("、")}
          。请先比较补丁，合并后重新测试。
        </p>
      )}
      <button className="secondary" onClick={() => onJob(c.job_id)}>
        查看关联任务与差异
      </button>
      {c.legacy ? (
        <p>旧任务仅可查看。请在核对项目代码后新建会话。</p>
      ) : ["waiting", "running", "queued"].includes(current?.status) ? (
        <button
          className="secondary"
          onClick={() =>
            run(async () => {
              await post("/jobs/" + c.job_id + "/cancel", {});
              refresh();
            })
          }
        >
          {current.status === "waiting" ? "取消排队" : "停止开发"}
        </button>
      ) : (
        current &&
        ["completed", "failed", "interrupted", "cancelled"].includes(
          current.status,
        ) && (
          <>
            {accept && (
              <>
                <p>
                  请先查看下方差异与测试结果，逐项核实业务条件。接受后，下一轮从此版本开始。
                </p>
                {criteria.map((x, i) => (
                  <div key={i}>
                    <label>
                      <input
                        type="checkbox"
                        checked={checked.includes(i)}
                        onChange={(e) =>
                          set(
                            e.target.checked
                              ? [...checked, i]
                              : checked.filter((n) => n !== i),
                          )
                        }
                      />{" "}
                      {x} ·{" "}
                      {job.result.acceptance_coverage?.[i]?.status ===
                      "verified"
                        ? "有自动检查"
                        : "需人工核实"}
                    </label>
                    <input
                      type="text"
                      maxLength={500}
                      aria-label={`第 ${i + 1} 条核验记录`}
                      placeholder="可选，记录复现步骤、实际结果或证据编号"
                      value={notes[i] || ""}
                      onChange={(e) =>
                        setNotes({ ...notes, [i]: e.target.value })
                      }
                    />
                  </div>
                ))}
              </>
            )}
            <textarea
              aria-label="审查备注"
              maxLength={2000}
              placeholder="记录验收依据或未采纳原因"
              value={note}
              onChange={(e) => write(e.target.value)}
            />
            <button
              className="secondary"
              onClick={() => {
                if (confirm("结束本次任务并保留原版本？")) submit(false);
              }}
            >
              未采纳，继续对话
            </button>
            {accept && (
              <button
                className="primary"
                disabled={checked.length !== criteria.length}
                onClick={() => submit(true)}
              >
                接受版本并继续
              </button>
            )}
          </>
        )
      )}
    </fieldset>
  );
}
