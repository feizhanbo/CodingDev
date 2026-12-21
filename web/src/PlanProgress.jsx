import React from "react";

export default function PlanProgress({ events }) {
  const plan = events.findLast(
    (event) => event.event === "plan_progress",
  )?.data;
  if (!plan?.steps?.length) return null;
  const written = plan.steps.filter((step) => step.write_step).length;
  return (
    <details className="file-plan">
      <summary>
        开发计划 v{plan.revision} · 已写入 {written}/{plan.steps.length} ·{" "}
        {plan.suite_step
          ? `完整测试通过（第 ${plan.suite_step} 步）`
          : "待完整测试通过"}
      </summary>
      <p>写入记录只说明文件有改动，交付还需独立验证和验收。</p>
      {plan.steps.map((step) => (
        <div key={step.id}>
          <strong>
            {step.id}. {step.target}
          </strong>
          <span>
            {step.write_step
              ? `第 ${step.write_step} 步写入`
              : {
                  running: "建议下一步",
                  pending: "待处理",
                  blocked: "等待依赖",
                }[step.status]}
          </span>
          <p>{step.description}</p>
          <small>
            {step.depends_on.length > 0 &&
              `依赖步骤 ${step.depends_on.join("、")} · `}
            验收条件 {step.criteria.join("、") || "未关联"}
          </small>
        </div>
      ))}
    </details>
  );
}
