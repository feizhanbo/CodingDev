import React, { useState, useEffect } from "react";
import { ArrowLeft, RefreshCw, ChartNoAxesColumn } from "lucide-react";
import "./evaluations.css";

const stateNames = {
  PASS: "通过",
  FAIL: "失败",
  ERROR: "执行错误",
  NOT_EVALUATED: "未判定",
  PENDING: "未运行",
  RUNNING: "已派发",
};
const suites = {
  smoke: "离线自检",
  benchmark: "正式基准",
  intent: "意图分类",
  preflight: "用量预检",
};
const reasons = {
  duplicate_run: "运行编号重复，已停止派发",
  requests: "请求上限",
  tokens: "Token 额度不足",
  micro_usd: "费用额度不足",
  time: "已到截止时间",
  unknown_usage: "用量不明，请核对账单",
  execution: "执行异常",
  classification: "分类错误",
  agent: "研发过程",
  hidden: "独立验证",
  visible: "可见测试",
  review: "待复核引用",
  no_citation: "缺少引用",
};
const money = (x) => (x == null ? "未知" : "$" + (x / 1e6).toFixed(6));

export default function Evaluations({ api }) {
  const [items, set] = useState([]),
    [message, msg] = useState("正在读取批次…"),
    [filters, filter] = useState({}),
    [detail, open] = useState(null);
  async function refresh() {
    try {
      const data = await api("/evaluations");
      set(data);
      msg(
        data.length ? "" : "尚无评测记录。使用 devpilot batch run 创建批次。",
      );
      open(null);
    } catch (e) {
      msg(e.message);
      set([]);
      open(null);
    }
  }
  useEffect(() => {
    refresh();
  }, []);
  const all = items
    .filter((b) => !b.error)
    .flatMap((b) =>
      b.rows.map((r) => ({
        ...r,
        id: b.id,
        revision: b.revision,
        model: b.model,
        skill: b.skill,
        suite: b.suite,
        batch: b,
      })),
    );
  const planned = all.filter((r) =>
    Object.entries(filters).every(
      ([k, v]) => k === "status" || !v || r[k] === v,
    ),
  );
  const rows = planned.filter(
    (r) => !filters.status || filters.status === r.status,
  );
  const benchmark = planned.filter((r) => r.suite === "benchmark");
  const live = planned.filter((r) => r.suite !== "smoke");
  const cost = live.some((r) => r.unknown)
    ? null
    : live.reduce((a, r) => a + r.micro_usd, 0);
  const metrics = [
    ["计划样本", planned.length],
    [
      "正式基准通过",
      benchmark.filter((r) => r.status === "PASS").length +
        " / " +
        benchmark.length,
    ],
    [
      "失败与错误",
      planned.filter((r) => ["FAIL", "ERROR"].includes(r.status)).length,
    ],
    ["未运行", planned.filter((r) => r.status === "PENDING").length],
    ["模型费用估算", live.length ? money(cost) : "—"],
  ];
  return (
    <div className="evaluation-page">
      <div className="eval-bar">
        <a href="/">
          <ArrowLeft size={16} />
          返回工作台
        </a>
        <button onClick={refresh}>
          <RefreshCw size={15} />
          刷新记录
        </button>
      </div>
      <h1>
        <ChartNoAxesColumn size={25} />
        评测中心
      </h1>
      <p>
        按计划样本统计。离线自检、意图分类和预检单独记录，不计入正式基准通过数。
      </p>
      {message && <p role="status">{message}</p>}
      {items
        .filter((b) => b.error || b.stop)
        .map((b) => (
          <p className="eval-alert" key={b.id}>
            {b.id} ·{" "}
            {b.error ? "批次文件异常，已排除" : reasons[b.stop] || b.stop}
          </p>
        ))}
      <div className="eval-filter">
        {Object.entries({
          id: "批次",
          suite: "类别",
          revision: "版本",
          sample: "题目",
          model: "模型",
          skill: "技能",
          status: "结果",
        }).map(([k, label]) => (
          <label key={k}>
            {label}
            <select
              value={filters[k] || ""}
              onChange={(e) => {
                filter({ ...filters, [k]: e.target.value });
                open(null);
              }}
            >
              <option value="">全部</option>
              {[...new Set(all.map((r) => r[k]))].map((v) => (
                <option key={v} value={v}>
                  {stateNames[v] || suites[v] || v}
                </option>
              ))}
            </select>
          </label>
        ))}
      </div>
      <div className="eval-metrics">
        {metrics.map(([k, v]) => (
          <div key={k}>
            {k}
            <strong>{v}</strong>
          </div>
        ))}
      </div>
      <p>显示 {rows.length} 条记录。结果筛选只影响明细，保留上方计划总数。</p>
      <div className="eval-table">
        <table>
          <thead>
            <tr>
              {[
                "批次 / 类别",
                "题目",
                "结果",
                "耗时",
                "请求",
                "Token",
                "预估费用",
                "",
              ].map((k) => (
                <th key={k}>{k}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {rows.map((r) => (
              <React.Fragment key={r.id + ":" + r.key}>
                <tr>
                  <td>
                    {r.id}
                    <small>
                      {suites[r.suite]} · {r.revision.slice(0, 9)}
                    </small>
                  </td>
                  <td>
                    {r.sample} · 第 {r.round} 轮
                  </td>
                  <td>
                    <span data-state={r.status}>{stateNames[r.status]}</span>
                  </td>
                  <td>
                    {r.duration_ms == null
                      ? "—"
                      : (r.duration_ms / 1000).toFixed(2) + " s"}
                  </td>
                  <td>{r.requests}</td>
                  <td>
                    {r.unknown ? "≥ " : ""}
                    {r.known_tokens}
                  </td>
                  <td>
                    {r.suite === "smoke" || r.status === "PENDING"
                      ? "—"
                      : money(r.micro_usd)}
                  </td>
                  <td>
                    <button
                      aria-expanded={detail === r.id + ":" + r.key}
                      onClick={() =>
                        open(
                          detail === r.id + ":" + r.key
                            ? null
                            : r.id + ":" + r.key,
                        )
                      }
                    >
                      {detail === r.id + ":" + r.key ? "收起" : "查看证据"}
                    </button>
                  </td>
                </tr>
                {detail === r.id + ":" + r.key && (
                  <tr>
                    <td colSpan={8}>
                      <div className="eval-proof">
                        <div>
                          模型 {r.model} · 技能 {r.skill} · 重试{" "}
                          {r.retries ?? "—"} · 阶段{" "}
                          {reasons[r.stage] || r.stage || "—"}
                        </div>
                        <div>
                          可见检查 {stateNames[r.visible] || "—"} · 独立检查{" "}
                          {stateNames[r.hidden] || "—"} · 条件验证{" "}
                          {r.verified ?? "—"} / {r.criteria ?? "—"}
                        </div>
                        <div>
                          运行编号 {r.run_id || "—"} · 候选摘要{" "}
                          {r.candidate || "—"}
                        </div>
                        <div>
                          数据集 {r.batch.version} · {r.batch.dataset}
                        </div>
                        <div>
                          输入 {r.input_tokens} · 输出 {r.output_tokens} ·{" "}
                          {r.unknown ? "用量不完整" : "已知 Token"}
                        </div>
                        {r.first_correct != null && (
                          <div>
                            首次分类 {r.first_correct ? "正确" : "未通过"} ·
                            最终分类 {r.correct ? "正确" : "未通过"}
                          </div>
                        )}
                        {r.batch.limits && (
                          <div>
                            批次限额 {r.batch.limits.requests} 次请求 ·{" "}
                            {r.batch.limits.tokens} Token ·{" "}
                            {money(r.batch.limits.micro_usd)} ·{" "}
                            {r.batch.limits.seconds} 秒
                          </div>
                        )}
                      </div>
                    </td>
                  </tr>
                )}
              </React.Fragment>
            ))}
          </tbody>
        </table>
        {!rows.length && <p>没有符合条件的样本</p>}
      </div>
    </div>
  );
}
