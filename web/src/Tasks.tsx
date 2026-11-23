import { useState } from "react";
import { CheckSquare2, Download, FileCheck2, Plus, Search } from "lucide-react";
import { api, message, query, safeUrl } from "./api";
import { useResource } from "./hooks";
import {
  Badge,
  BrandName,
  date,
  Empty,
  ErrorNotice,
  label,
  Loading,
  Modal,
  Section,
} from "./ui";
import type { Brand, Diagnosis, Fact, Observation, Task } from "./types";
const transitions: Record<string, string[]> = {
  pending_review: ["approved", "deferred", "rejected", "blocked"],
  approved: ["in_progress", "blocked", "deferred"],
  in_progress: ["awaiting_acceptance", "blocked", "deferred"],
  awaiting_acceptance: [
    "awaiting_retest",
    "in_progress",
    "blocked",
    "deferred",
  ],
  awaiting_retest: ["closed", "in_progress", "blocked"],
  deferred: ["pending_review"],
  blocked: ["pending_review"],
};
type RetestRecord = Record<string, unknown>;
type OpportunityFeedbackResult = Record<string, unknown>;
type OpportunityFeedbackTask = Task & {
  opportunity_feedback?: {
    opportunity_id?: unknown;
    results?: unknown;
  };
};
const feedbackStatusLabels: Record<string, string> = {
  comparable: "样本可比较",
  not_comparable: "比较条件不同",
  insufficient_data: "数据不足，暂不能判断",
};
const feedbackStatusClasses: Record<string, string> = {
  comparable: "state-success",
  not_comparable: "state-deferred",
  insufficient_data: "state-pending",
};
const comparedFieldLabels: Record<string, string> = {
  question_id: "问题",
  question_version: "问题版本",
  question_type: "题型",
  platform: "平台",
  channel: "通道",
  alias_version: "品牌别名版本",
  effective_config_fingerprint: "有效采集配置",
  geo_core_version: "固定题集版本",
  queue_version: "题集版本",
  exploration_queue_id: "探索队列",
  exploration_queue_version: "探索队列版本",
  queue_id: "队列",
  target_alias_version: "目标别名版本",
  brand_id: "品牌",
  competitor_set_version: "竞品集合版本",
  competitor_alias_version: "竞品别名版本",
};
const knownFeedbackReasons: Record<string, string> = {
  historical_feedback_not_recorded:
    "历史复测没有保存机会反馈，无法判断比较范围",
  opportunity_snapshot_missing: "任务没有原始机会快照，无法确认机会来源",
  opportunity_snapshot_digest_invalid: "原始机会快照完整性无法验证",
  opportunity_snapshot_schema_unknown: "原始机会快照版本未知",
  baseline_not_in_opportunity_scope: "基线观测不属于原机会的来源范围",
  answer_body_empty: "去除引用附录后，观测回答正文为空",
  question_type_unknown: "题型未知，无法确定适用的题集版本",
};
const unverifiedOpportunityIdentityReasons = new Set([
  "opportunity_snapshot_digest_invalid",
  "opportunity_snapshot_schema_unknown",
]);

function isRecord(value: unknown): value is RetestRecord {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function metricText(value: unknown): string {
  if (typeof value === "number")
    return Number.isFinite(value) ? String(value) : "未知";
  if (typeof value === "string" && value.trim()) return value;
  return "未知";
}

function feedbackMessages(feedback: OpportunityFeedbackResult): string[] {
  if (Array.isArray(feedback.reasons)) {
    const messages = feedback.reasons.flatMap((reason) =>
      isRecord(reason) &&
      typeof reason.message === "string" &&
      reason.message.trim()
        ? [reason.message]
        : [],
    );
    if (messages.length) return messages;
  }
  if (!Array.isArray(feedback.reason_codes)) return [];
  return feedback.reason_codes.flatMap((code) => {
    if (typeof code !== "string") return [];
    if (knownFeedbackReasons[code]) return [knownFeedbackReasons[code]];
    const suffixes = [
      ["_opportunity_scope_mismatch", "与原机会范围不一致"],
      ["_mismatch", "不一致"],
      ["_missing", "缺失，无法确认比较范围"],
      ["_unverified", "无法核验"],
      ["_invalid", "格式无效"],
    ] as const;
    const suffix = suffixes.find(([ending]) => code.endsWith(ending));
    if (suffix) {
      const field = code.slice(0, -suffix[0].length);
      const label = comparedFieldLabels[field] || "比较条件";
      return [`${label}${suffix[1]}`];
    }
    return ["比较范围信息缺失或无法验证"];
  });
}

function hasUnverifiedOpportunityIdentity(
  feedback: OpportunityFeedbackResult,
): boolean {
  const codes = new Set<string>();
  if (Array.isArray(feedback.reason_codes)) {
    for (const code of feedback.reason_codes) {
      if (typeof code === "string") codes.add(code);
    }
  }
  if (Array.isArray(feedback.reasons)) {
    for (const reason of feedback.reasons) {
      if (isRecord(reason) && typeof reason.code === "string") {
        codes.add(reason.code);
      }
    }
  }
  return [...unverifiedOpportunityIdentityReasons].some((code) =>
    codes.has(code),
  );
}

function feedbackForRetest(
  task: Task,
  retest: RetestRecord,
): OpportunityFeedbackResult | undefined {
  const retestId = typeof retest.id === "string" ? retest.id : "";
  const taskFeedback = (task as OpportunityFeedbackTask).opportunity_feedback;
  if (Array.isArray(taskFeedback?.results)) {
    const result = taskFeedback.results.find(
      (candidate) =>
        isRecord(candidate) &&
        candidate.retest_id === retestId &&
        retestId.length > 0,
    );
    if (isRecord(result)) return result;
  }
  const storedResult = isRecord(retest.result) ? retest.result : undefined;
  return isRecord(storedResult?.opportunity_feedback)
    ? storedResult.opportunity_feedback
    : undefined;
}

function RetestFeedback({
  task,
  retest,
}: {
  task: Task;
  retest: RetestRecord;
}) {
  const storedResult = isRecord(retest.result) ? retest.result : {};
  const feedback = feedbackForRetest(task, retest);
  const status =
    typeof feedback?.status === "string"
      ? feedback.status
      : "insufficient_data";
  const opportunityId = feedback?.opportunity_id;
  const opportunityIdentityUnverified =
    feedback !== undefined && hasUnverifiedOpportunityIdentity(feedback);
  const comparedFields = Array.isArray(feedback?.compared_fields)
    ? feedback.compared_fields.flatMap((field) =>
        typeof field === "string" ? [field] : [],
      )
    : [];
  const reasons = feedback ? feedbackMessages(feedback) : [];
  const summary =
    typeof retest.summary === "string" && retest.summary.trim()
      ? retest.summary
      : "已保存复测关联";

  return (
    <article className="execution-row">
      <div className="inline spread">
        <strong>{summary}</strong>
        {feedback && (
          <span
            className={`badge ${feedbackStatusClasses[status] || ""}`.trim()}
          >
            {feedbackStatusLabels[status] || "无法判断"}
          </span>
        )}
      </div>
      <p className="mono">
        {String(retest.baseline_observation_id || "未知")} →{" "}
        {String(retest.followup_observation_id || "未知")}
      </p>
      {feedback ? (
        <>
          <p>
            {opportunityIdentityUnverified
              ? "原始机会快照无法验证，来源身份未知"
              : typeof opportunityId === "string" && opportunityId
              ? `原始机会：${opportunityId}`
              : "无法确认原始机会"}
          </p>
          <dl className="detail-grid">
            <dt>Exposure</dt>
            <dd>
              {metricText(storedResult.baseline_exposure)} →{" "}
              {metricText(storedResult.followup_exposure)}
            </dd>
            <dt>Score</dt>
            <dd>
              {metricText(storedResult.baseline_score)} →{" "}
              {metricText(storedResult.followup_score)}
            </dd>
          </dl>
          {reasons.length > 0 && (
            <details>
              <summary>查看判断依据</summary>
              <ul>
                {reasons.map((reason, index) => (
                  <li key={`${index}-${reason}`}>{reason}</li>
                ))}
              </ul>
            </details>
          )}
          {comparedFields.length > 0 && (
            <details>
              <summary>查看比较范围</summary>
              <p>
                {comparedFields
                  .map((field) => comparedFieldLabels[field])
                  .filter(Boolean)
                  .join("、") || "范围信息已由后端核验"}
              </p>
            </details>
          )}
        </>
      ) : (
        <p>此复测未记录机会反馈，无法确认原始机会或比较结论。</p>
      )}
      <time>{date(String(retest.created_at || ""))}</time>
    </article>
  );
}
function TaskPlanForm({ task, onSaved }: { task: Task; onSaved: () => void }) {
  const r = useResource<Fact[]>(`/facts${query({ brand_id: task.brand_id })}`);
  const [selected, setSelected] = useState<string[]>(
    task.required_fact_ids || [],
  );
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  async function save(e: React.FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (busy) return;
    const form = new FormData(e.currentTarget);
    setBusy(true);
    setError("");
    try {
      await api(`/tasks/${encodeURIComponent(task.id)}/plan`, {
        version: task.version,
        required_fact_ids: selected,
        publish_query: form.get("publish_query") || undefined,
        publisher_mode: form.get("publisher_mode") || undefined,
        content_job: form.get("content_job") || undefined,
        conversion_owner: form.get("conversion_owner") || undefined,
        information_gain: form.get("information_gain") || undefined,
      });
      onSaved();
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(false);
    }
  }
  const facts =
    r.data?.filter(
      (f) => f.status === "verified" && (f.source_url || f.source_note),
    ) || [];
  return (
    <form className="detail-form plan-form" onSubmit={save}>
      <h4>任务依据与 Writer 简报</h4>
      <p className="muted small">
        为内容任务明确选择相关事实。保存会更新任务版本，批准后冻结本次依据。
      </p>
      <fieldset disabled={busy}>
        <legend>引用的已核实事实</legend>
        {r.loading ? (
          <Loading />
        ) : r.error ? (
          <ErrorNotice retry={r.retry}>{r.error}</ErrorNotice>
        ) : facts.length ? (
          facts.map((f) => (
            <label className="check-row" key={f.id}>
              <input
                type="checkbox"
                checked={selected.includes(f.id)}
                onChange={(e) =>
                  setSelected((v) =>
                    e.target.checked
                      ? [...v, f.id]
                      : v.filter((id) => id !== f.id),
                  )
                }
              />
              <span>
                {f.claim}
                <small>{f.subject || "本品牌事实"}</small>
              </span>
            </label>
          ))
        ) : (
          <p className="field-help">
            本品牌暂无含来源的已核实事实，请先到「品牌资料」补充。
          </p>
        )}
      </fieldset>
      <label>
        目标搜索问题
        <input
          name="publish_query"
          defaultValue={task.publish_query || ""}
          placeholder="希望内容回答的具体问题"
        />
      </label>
      <div className="two-col">
        <label>
          发布身份
          <select
            name="publisher_mode"
            defaultValue={task.publisher_mode || ""}
          >
            <option value="">待确认</option>
            <option value="official">品牌官方</option>
            <option value="affiliated_distribution">关联渠道分发</option>
          </select>
        </label>
        <label>
          内容目标
          <select name="content_job" defaultValue={task.content_job || ""}>
            <option value="">待确认</option>
            <option value="brand_knowledge">品牌认知</option>
            <option value="consumer_education">消费科普</option>
            <option value="channel_acquisition">渠道获客</option>
            <option value="manufacturing_service">制造服务</option>
          </select>
        </label>
      </div>
      <label>
        转化归属
        <select
          name="conversion_owner"
          defaultValue={task.conversion_owner || ""}
        >
          <option value="">待确认</option>
          <option value="none">无转化诉求</option>
          <option value={task.brand_id}>本品牌</option>
        </select>
      </label>
      <label>
        新增信息价值
        <textarea
          name="information_gain"
          defaultValue={task.information_gain || ""}
          placeholder="这篇内容补充哪些已有内容没有的事实、方法或证据"
        />
      </label>
      {error && <ErrorNotice>{error}</ErrorNotice>}
      <button className="button secondary" disabled={busy}>
        {busy ? "正在保存…" : "保存任务依据"}
      </button>
    </form>
  );
}
function RetestForm({ task, onSaved }: { task: Task; onSaved: () => void }) {
  const r = useResource<Observation[]>(
    `/observations${query({ brand_id: task.brand_id })}`,
  );
  const diagnoses = useResource<Diagnosis[]>(
    `/diagnoses${query({ brand_id: task.brand_id })}`,
  );
  const originalBaseline = diagnoses.data?.find(
    (d) => d.id === task.diagnosis_id,
  )?.observation_id;
  const [baseline, setBaseline] = useState("");
  const selectedBaseline = originalBaseline || baseline;
  const [followup, setFollowup] = useState("");
  const [summary, setSummary] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const base = r.data?.find((o) => o.id === selectedBaseline);
  const rows =
    r.data?.filter(
      (o) =>
        o.id !== selectedBaseline &&
        base &&
        o.question === base.question &&
        o.platform === base.platform &&
        o.channel === base.channel &&
        !!o.is_mock === !!base.is_mock &&
        ["completed", "success"].includes(o.status) &&
        !!o.answer &&
        o.question_version === base.question_version &&
        !!base.capture_settings &&
        !!o.capture_settings &&
        JSON.stringify(
          o.capture_settings,
          Object.keys(o.capture_settings).sort(),
        ) ===
          JSON.stringify(
            base.capture_settings,
            Object.keys(base.capture_settings).sort(),
          ) &&
        new Date(o.collected_at).getTime() >
          new Date(base.collected_at).getTime(),
    ) || [];
  async function save(e: React.FormEvent) {
    e.preventDefault();
    if (busy || !selectedBaseline || !followup) return;
    setBusy(true);
    setError("");
    try {
      await api(`/tasks/${encodeURIComponent(task.id)}/retest`, {
        baseline_observation_id: selectedBaseline,
        followup_observation_id: followup,
        summary,
      });
      onSaved();
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(false);
    }
  }
  return (
    <form className="detail-form" onSubmit={save}>
      <h4>关联效果复测</h4>
      <p className="muted small">
        只比较同品牌、同问题、同平台、同通道及一致采集参数的有效记录，演示样本与真实样本严格分开。
      </p>
      {r.error ? (
        <ErrorNotice retry={r.retry}>{r.error}</ErrorNotice>
      ) : (
        <>
          <label>
            基线记录
            <select
              required
              value={selectedBaseline}
              disabled={!!originalBaseline}
              onChange={(e) => {
                setBaseline(e.target.value);
                setFollowup("");
              }}
            >
              <option value="">选择基线记录</option>
              {r.data
                ?.filter((o) => !originalBaseline || o.id === originalBaseline)
                .map((o) => (
                  <option key={o.id} value={o.id}>
                    {date(o.collected_at)} · {o.platform} · {o.question}
                  </option>
                ))}
            </select>
          </label>
          <label>
            复测记录
            <select
              required
              disabled={!base}
              value={followup}
              onChange={(e) => setFollowup(e.target.value)}
            >
              <option value="">
                {base && !rows.length
                  ? "暂无相同条件的复测记录"
                  : "选择复测记录"}
              </option>
              {rows.map((o) => (
                <option key={o.id} value={o.id}>
                  {date(o.collected_at)} · {o.question}
                </option>
              ))}
            </select>
          </label>
          <label>
            复测结论
            <textarea
              value={summary}
              onChange={(e) => setSummary(e.target.value)}
              placeholder="记录变化及仍需核实的内容"
            />
          </label>
        </>
      )}
      {error && <ErrorNotice>{error}</ErrorNotice>}
      <button
        className="button primary"
        disabled={busy || !followup}
        type="submit"
      >
        {busy ? "正在保存…" : "保存复测关联"}
      </button>
    </form>
  );
}
function ExecutionForm({ task, onSaved }: { task: Task; onSaved: () => void }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  async function save(e: React.FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (busy) return;
    const form = new FormData(e.currentTarget);
    setBusy(true);
    setError("");
    try {
      await api(`/tasks/${encodeURIComponent(task.id)}/execution`, {
        summary: form.get("summary"),
        artifact_path: form.get("artifact_path") || undefined,
        published_url: form.get("published_url") || undefined,
        content_version: form.get("content_version") || undefined,
      });
      onSaved();
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(false);
    }
  }
  return (
    <form className="detail-form" onSubmit={save}>
      <h4>记录执行结果</h4>
      <label>
        完成内容
        <textarea
          name="summary"
          required
          placeholder="说明做了什么、采用哪些已核实事实"
        />
      </label>
      <div className="two-col">
        <label>
          产物路径
          <input name="artifact_path" placeholder="本地文稿路径（可选）" />
        </label>
        <label>
          内容版本
          <input name="content_version" placeholder="版本标识（可选）" />
        </label>
      </div>
      <label>
        已发布链接
        <input
          name="published_url"
          type="url"
          placeholder="https://（可选，仅记录，不会自动发布）"
        />
      </label>
      {error && <ErrorNotice>{error}</ErrorNotice>}
      <button type="submit" className="button primary" disabled={busy}>
        <Plus size={15} />
        {busy ? "正在保存…" : "保存执行记录"}
      </button>
    </form>
  );
}
export function TaskDetail({
  id,
  brands,
  onClose,
  onRefresh,
  notify,
}: {
  id: string;
  brands: Brand[];
  onClose: () => void;
  onRefresh: () => void;
  notify: (text: string) => void;
}) {
  const r = useResource<Task>(`/tasks/${encodeURIComponent(id)}`);
  const [status, setStatus] = useState("");
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [handoff, setHandoff] = useState<unknown>(null);
  const [handoffVersion, setHandoffVersion] = useState(0);
  const [tab, setTab] = useState("review");
  const task = r.data;
  const gateBlocked = task?.fact_gate === "blocked";
  const reload = () => {
    r.retry();
    onRefresh();
    notify("任务已更新");
  };
  async function transition(e: React.FormEvent) {
    e.preventDefault();
    if (busy || !task) return;
    setBusy(true);
    setError("");
    try {
      await api(`/tasks/${encodeURIComponent(id)}/transition`, {
        status,
        reason,
        version: task.version,
      });
      setReason("");
      setStatus("");
      reload();
    } catch (e) {
      setError(message(e));
      r.retry();
    } finally {
      setBusy(false);
    }
  }
  async function getHandoff() {
    if (busy) return;
    setBusy(true);
    setError("");
    try {
      setHandoff(await api(`/tasks/${encodeURIComponent(id)}/handoff`));
      setHandoffVersion(task?.version || 0);
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(false);
    }
  }
  function download() {
    const blob = new Blob([JSON.stringify(handoff, null, 2)], {
      type: "application/json",
    });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `writer-task-${id}.json`;
    a.click();
    URL.revokeObjectURL(url);
  }
  return (
    <Modal title="任务详情" onClose={onClose} wide>
      {r.loading ? (
        <Loading />
      ) : r.error ? (
        <ErrorNotice retry={r.retry}>{r.error}</ErrorNotice>
      ) : (
        task && (
          <>
            <div className="inline detail-meta">
              <BrandName id={task.brand_id} brands={brands} />
              <Badge value={task.status} />
              <span className="muted small">
                版本 {task.version} · {date(task.created_at)}
              </span>
            </div>
            <h3 className="question-heading">{task.title}</h3>
            <dl className="detail-grid">
              <dt>任务类型</dt>
              <dd>{label(task.action_type)}</dd>
              <dt>验收标准</dt>
              <dd>{task.acceptance}</dd>
              <dt>事实门禁</dt>
              <dd>
                <span className={gateBlocked ? "error-text" : "success-text"}>
                  {gateBlocked
                    ? "事实阻塞，需先补充本品牌有效来源"
                    : "审核时检查品牌事实和来源"}
                </span>
              </dd>
            </dl>
            <div className="tabs" role="tablist" aria-label="任务操作">
              {[
                ["review", "审核与状态"],
                ...(task.action_type === "optimize_website" ? [] : [["writer", "Writer 任务包"]]),
                ["execution", "执行记录"],
                ["retest", "效果复测"],
              ].map(([key, name]) => (
                <button
                  role="tab"
                  aria-selected={tab === key}
                  key={key}
                  className={tab === key ? "active" : ""}
                  onClick={() => {
                    setTab(key);
                    setError("");
                  }}
                >
                  {name}
                </button>
              ))}
            </div>
            {error && <ErrorNotice>{error}</ErrorNotice>}
            {tab === "review" && (
              <>
                {task.action_type === "optimize_website" && (
                  <div className="notice info">
                    官网来源：{task.website_url || "官网 SEO / GEO 扫描"}。此任务只记录人工审核、执行和验收；工作台不会修改官网。
                    {task.finding?.url && <a href={safeUrl(task.finding.url)} target="_blank" rel="noreferrer">查看问题页面</a>}
                  </div>
                )}
                {["pending_review", "blocked", "deferred"].includes(
                  task.status,
                ) && task.action_type !== "optimize_website" && (
                  <TaskPlanForm
                    key={`${task.id}-${task.version}`}
                    task={task}
                    onSaved={reload}
                  />
                )}{" "}
                {transitions[task.status]?.length ? (
                  <form className="detail-form" onSubmit={transition}>
                    <label>
                      下一状态
                      <select
                        required
                        value={status}
                        onChange={(e) => setStatus(e.target.value)}
                      >
                        <option value="">选择状态</option>
                        {transitions[task.status].map((s) => (
                          <option
                            value={s}
                            key={s}
                            disabled={s === "approved" && gateBlocked}
                          >
                            {label(s)}
                          </option>
                        ))}
                      </select>
                    </label>
                    <label>
                      审核或变更理由
                      <textarea
                        required
                        value={reason}
                        onChange={(e) => setReason(e.target.value)}
                        placeholder="说明判断依据；审核绑定当前任务版本"
                      />
                    </label>
                    <button
                      className="button primary"
                      disabled={busy || !status || !reason.trim()}
                    >
                      <FileCheck2 size={16} />
                      {busy ? "正在保存…" : "确认状态变更"}
                    </button>
                  </form>
                ) : (
                  <p className="muted">此任务已结束，不再接受状态变更。</p>
                )}
                <h4>操作记录</h4>
                {task.events?.length ? (
                  <ol className="event-list">
                    {task.events.map((event, i) => (
                      <li key={i}>
                        <strong>
                          {label(
                            String(
                              event.to_status ||
                                event.status ||
                                event.event_type ||
                                "状态更新",
                            ),
                          )}
                        </strong>
                        <p>{String(event.reason || event.detail || "")}</p>
                        <time>{date(String(event.created_at || ""))}</time>
                      </li>
                    ))}
                  </ol>
                ) : (
                  <p className="muted">暂无审核记录。</p>
                )}
              </>
            )}
            {tab === "writer" && (
              <div className="detail-form">
                <h4>交接给 Writer</h4>
                <p className="muted">
                  任务包包含品牌边界、已核实事实、来源和验收要求。导出前由后端核对审批版本及事实门禁。
                </p>
                <button
                  className="button primary"
                  disabled={
                    busy ||
                    gateBlocked ||
                    ![
                      "approved",
                      "in_progress",
                      "awaiting_acceptance",
                      "awaiting_retest",
                    ].includes(task.status)
                  }
                  onClick={getHandoff}
                >
                  <FileCheck2 size={16} />
                  {busy ? "正在核验…" : "生成 Writer 任务包"}
                </button>
                {![
                  "approved",
                  "in_progress",
                  "awaiting_acceptance",
                  "awaiting_retest",
                ].includes(task.status) && (
                  <p className="field-help">请先在「审核与状态」中批准任务。</p>
                )}
                {handoff !== null && handoffVersion === task.version && (
                  <>
                    <div className="inline spread">
                      <h4>任务包预览</h4>
                      <button className="button secondary" onClick={download}>
                        <Download size={15} />
                        下载 JSON
                      </button>
                    </div>
                    <pre className="json-preview">
                      {JSON.stringify(handoff, null, 2)}
                    </pre>
                  </>
                )}
              </div>
            )}
            {tab === "execution" && (
              <>
                {["in_progress", "awaiting_acceptance"].includes(
                  task.status,
                ) ? (
                  <ExecutionForm task={task} onSaved={reload} />
                ) : (
                  <p className="notice info">
                    任务进入执行中后可记录产物；本工作台不自动发布内容。
                  </p>
                )}
                <h4>已有执行记录</h4>
                {task.executions?.length ? (
                  task.executions.map((e, i) => (
                    <article className="execution-row" key={i}>
                      <strong>{String(e.summary || "执行记录")}</strong>
                      <p>
                        {String(e.artifact_path || "")}
                        {e.content_version
                          ? ` · ${String(e.content_version)}`
                          : ""}
                      </p>
                      {safeUrl(String(e.published_url || "")) && (
                        <a
                          target="_blank"
                          rel="noreferrer"
                          href={safeUrl(String(e.published_url))}
                        >
                          查看已发布内容
                        </a>
                      )}
                      <time>{date(String(e.created_at || ""))}</time>
                    </article>
                  ))
                ) : (
                  <p className="muted">暂无执行记录。</p>
                )}
              </>
            )}
            {tab === "retest" && (
              <>
                {task.status === "awaiting_retest" ? (
                  <RetestForm task={task} onSaved={reload} />
                ) : (
                  <p className="notice info">
                    完成验收并进入「待复测」后，可以关联两次监测结果。
                  </p>
                )}
                {task.retests?.length ? (
                  <p className="notice info">
                    以下是单次观察比较，不能证明行动导致变化，也不代表整个题集的发现率或提及率变化。
                  </p>
                ) : null}
                <h4>已有复测关联</h4>
                {task.retests?.length ? (
                  task.retests.map((retest, i) => (
                    <RetestFeedback
                      key={String(retest.id || i)}
                      task={task}
                      retest={retest}
                    />
                  ))
                ) : (
                  <p className="muted">暂无复测关联。</p>
                )}
              </>
            )}
          </>
        )
      )}
    </Modal>
  );
}
export function Tasks({
  brandId,
  brands,
  refresh,
  onDetail,
}: {
  brandId: string;
  brands: Brand[];
  refresh: number;
  onDetail: (id: string) => void;
}) {
  const r = useResource<Task[]>(
    `/tasks${query({ brand_id: brandId })}`,
    refresh,
  );
  const [status, setStatus] = useState("");
  const [search, setSearch] = useState("");
  const rows =
    r.data?.filter(
      (t) =>
        (!status || t.status === status) &&
        (!search || t.title.includes(search)),
    ) || [];
  return (
    <>
      <div className="page-heading">
        <div>
          <h1>任务管理</h1>
          <p>审核有依据的行动，交接内容任务，并用复测完成闭环。</p>
        </div>
      </div>
      <Section
        title="行动队列"
        icon={<CheckSquare2 size={20} />}
        action={
          <span className="muted small">{r.data?.length ?? "—"} 个任务</span>
        }
      >
        <div className="filters">
          <label className="search-input">
            <Search size={16} />
            <input
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              aria-label="搜索任务"
              placeholder="搜索任务"
            />
          </label>
          <select
            aria-label="筛选任务状态"
            value={status}
            onChange={(e) => setStatus(e.target.value)}
          >
            <option value="">全部状态</option>
            {Object.keys({ ...transitions, closed: [], rejected: [] }).map(
              (s) => (
                <option value={s} key={s}>
                  {label(s)}
                </option>
              ),
            )}
          </select>
        </div>
        {r.loading ? (
          <Loading />
        ) : r.error ? (
          <ErrorNotice retry={r.retry}>{r.error}</ErrorNotice>
        ) : rows.length ? (
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>品牌</th>
                  <th>任务 / 验收</th>
                  <th>优先级</th>
                  <th>状态</th>
                  <th>版本</th>
                  <th>操作</th>
                </tr>
              </thead>
              <tbody>
                {rows.map((t) => (
                  <tr key={t.id}>
                    <td>
                      <BrandName id={t.brand_id} brands={brands} />
                    </td>
                    <td className="issue-title">
                      <button
                        className="row-link"
                        onClick={() => onDetail(t.id)}
                      >
                        {t.title}
                      </button>
                      <span className="subline">{t.acceptance}</span>
                    </td>
                    <td>{label(t.priority)}</td>
                    <td>
                      <Badge value={t.status} />
                    </td>
                    <td>v{t.version}</td>
                    <td>
                      <button
                        className="text-button"
                        onClick={() => onDetail(t.id)}
                      >
                        管理任务
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <Empty
            title={status || search ? "没有符合条件的任务" : "还没有行动任务"}
          >
            {status || search
              ? "调整筛选条件后重试。"
              : "在「问题与建议」中核对诊断，创建待审核任务。"}
          </Empty>
        )}
      </Section>
    </>
  );
}
