import { useCallback, useEffect, useMemo, useState } from "react";
import { AlertCircle, Plus, RefreshCw, Save, Split, Target, Trash2 } from "lucide-react";
import { ApiError, message, query, request } from "./api";
import { useResource } from "./hooks";
import { BrandName, date, Empty, ErrorNotice, label, Loading, Section } from "./ui";
import type {
  Brand,
  UnitDetail,
  UnitListResponse,
  UnitMetricTarget,
  UnitTimelineResponse,
} from "./types";

const METRICS: Record<string, string> = {
  score: "品牌得分",
  mention_rate: "提及率",
  exposure_label: "曝光档位",
};
const COMPARISONS: Record<string, string> = {
  gte: "不低于",
  lte: "不高于",
  change_gte: "提升不低于",
  change_lte: "下降不超过",
  share_gte: "占比不低于",
};
const EXPOSURE_LABELS = ["首位推荐", "包含推荐", "仅背景提及", "未提及"];
const SCOPE_ROLES: Record<string, string> = {
  baseline: "基线",
  monitoring: "监测",
  exploratory: "探索",
  acceptance: "验收",
};
/** 通用 label() 里 active 表示 Stage C 的“已入库”，单元状态必须用独立词表。 */
const UNIT_STATUS: Record<string, string> = {
  draft: "草稿",
  active: "进行中",
  paused: "已暂停",
  completed: "已完成",
  archived: "已归档",
};
const REASONS: Record<string, string> = {
  baseline_incomplete: "基线信息不完整：请补齐范围、指标目标，并提供有效的基线批次",
  baseline_out_of_scope: "基线批次包含单元范围之外的题目或渠道",
  baseline_stale: "基线批次超出允许的基线窗口",
  environment_unknown: "数据库环境身份缺失或不可信，已拒绝操作",
  environment_mismatch: "数据环境与当前工作空间不一致，已拒绝操作",
  identity_mismatch: "品牌、环境或关联对象不一致",
  state_transition_invalid: "当前状态不允许该操作",
  intent_missing: "激活前必须关联至少一个有效 UserIntent",
  reason_required: "该状态变更必须填写原因",
  baseline_coverage_incomplete: "基线批次没有覆盖全部 题目×平台×通道 组合",
  frozen_field_immutable: "该状态下字段已冻结，不能修改",
  question_version_stale: "题目版本已变化，请先复核为最新版本",
  intent_not_linkable: "意图不在可关联状态",
  acceptance_incomplete: "验收材料不完整：请补齐复核意见、数据质量声明与完成原因",
  criterion_failed: "存在未通过的必需成功标准",
  criterion_target_missing: "成功标准缺少对应的指标目标",
  review_required: "需要人工复核意见",
  review_rejected: "存在被拒绝的复核意见",
  waiver_limit_exceeded: "豁免数量超过验收策略上限",
  waiver_review_required: "豁免需要完整的复核人与时间",
  retest_insufficient: "有效复测数量未达到要求",
  sample_size_insufficient: "指标样本量不足",
  metric_not_met: "指标未达标",
  metric_value_invalid: "指标目标配置非法",
  evidence_missing: "证据缺失，无法计算指标",
  evidence_freeze_missing: "复测证据未冻结，不能作为验收依据",
  evidence_changed: "证据在冻结后发生变化，资格失效",
  snapshot_digest_mismatch: "基线快照指纹不一致",
  timestamp_unparseable: "复测时间不可解析或不满足周期要求",
  field_invalid: "字段取值非法",
  code_conflict: "同一品牌下编码已存在",
  actor_label_missing: "请填写操作人",
  api_contract: "请求结构不符合契约",
};
const reasonText = (code?: string | null) =>
  code ? REASONS[code] || `操作被拒绝（${code}）` : "操作被拒绝";

function StatusTag({ value, text }: { value: string; text?: string }) {
  return (
    <span className={`badge state-${value}`}>{text || UNIT_STATUS[value] || label(value)}</span>
  );
}

function errorText(error: unknown): string {
  if (error instanceof ApiError) {
    if (error.status === 409)
      return "该单元已被其他人修改（版本冲突）。请刷新后重新确认再提交。";
    if (error.reasonCode && REASONS[error.reasonCode])
      return `${reasonText(error.reasonCode)}（${error.reasonCode}）`;
    return error.message;
  }
  return message(error);
}

type CriteriaRow = {
  criterion_id: string;
  kind: string;
  description: string;
  metric: string;
  platform: string;
  channel: string;
  comparison: string;
  target_value: string;
  target_labels: string[];
  required: boolean;
};

const blankCriterion = (index: number): CriteriaRow => ({
  criterion_id: `c${index + 1}`,
  kind: "qualitative",
  description: "",
  metric: "",
  platform: "",
  channel: "",
  comparison: "gte",
  target_value: "",
  target_labels: [],
  required: true,
});

function criteriaToRows(criteria: Record<string, unknown>[]): CriteriaRow[] {
  return criteria.map((raw, index) => ({
    criterion_id: String(raw.criterion_id ?? `c${index + 1}`),
    kind: String(raw.kind ?? "qualitative"),
    description: String(raw.description ?? ""),
    metric: String(raw.metric ?? ""),
    platform: String(raw.platform ?? ""),
    channel: String(raw.channel ?? ""),
    comparison: String(raw.comparison ?? "gte"),
    target_value:
      raw.target_value === null || raw.target_value === undefined ? "" : String(raw.target_value),
    target_labels: Array.isArray(raw.target_labels) ? (raw.target_labels as string[]) : [],
    required: raw.required !== false,
  }));
}

function rowsToCriteria(rows: CriteriaRow[]) {
  return rows.map((row) => {
    const base: Record<string, unknown> = {
      criterion_id: row.criterion_id.trim(),
      kind: row.kind,
      description: row.description.trim(),
      required: row.required,
    };
    if (row.kind === "metric") {
      base.metric = row.metric;
      base.comparison = row.comparison;
      if (row.platform.trim()) base.platform = row.platform.trim();
      if (row.channel.trim()) base.channel = row.channel.trim();
      if (row.target_value.trim() !== "") base.target_value = Number(row.target_value);
      if (row.metric === "exposure_label") base.target_labels = row.target_labels;
    }
    return base;
  });
}

type TargetRow = {
  metric: string;
  platform: string;
  channel: string;
  comparison: string;
  target_value: string;
  target_labels: string[];
};

const blankTarget = (): TargetRow => ({
  metric: "score",
  platform: "",
  channel: "",
  comparison: "gte",
  target_value: "",
  target_labels: [],
});

function targetsToRows(targets: UnitMetricTarget[] | null): TargetRow[] {
  return (targets || []).map((target) => ({
    metric: target.metric,
    platform: target.platform || "",
    channel: target.channel || "",
    comparison: target.comparison,
    target_value:
      target.target_value === null || target.target_value === undefined
        ? ""
        : String(target.target_value),
    target_labels: target.target_labels || [],
  }));
}

function rowsToTargets(rows: TargetRow[]) {
  return rows.map((row) => {
    const item: Record<string, unknown> = {
      metric: row.metric,
      comparison: row.comparison,
    };
    if (row.platform.trim()) item.platform = row.platform.trim();
    if (row.channel.trim()) item.channel = row.channel.trim();
    if (row.target_value.trim() !== "") item.target_value = Number(row.target_value);
    if (row.metric === "exposure_label") item.target_labels = row.target_labels;
    return item;
  });
}

function splitList(value: string) {
  return value
    .split(/[,，\n]/)
    .map((item) => item.trim())
    .filter(Boolean);
}

export function OptimizationUnits({
  brandId,
  brands,
  notify,
}: {
  brandId: string;
  brands: Brand[];
  notify: (text: string) => void;
}) {
  const [status, setStatus] = useState("");
  const [actor, setActor] = useState("运营者");
  const [selected, setSelected] = useState("");
  const [creating, setCreating] = useState(false);
  const [actionError, setActionError] = useState("");
  const [busy, setBusy] = useState(false);
  const listPath = `/optimization-units?limit=100${brandId ? `&brand_id=${encodeURIComponent(brandId)}` : ""}${status ? `&status=${status}` : ""}`;
  const list = useResource<UnitListResponse>(listPath);
  const detail = useResource<UnitDetail>(
    selected ? `/optimization-units/${encodeURIComponent(selected)}` : "/health",
  );
  const timeline = useResource<UnitTimelineResponse>(
    selected ? `/optimization-units/${encodeURIComponent(selected)}/timeline` : "/health",
  );

  useEffect(() => {
    if (selected && !list.data?.items.some((u) => u.id === selected)) setSelected("");
  }, [list.data, selected]);

  const refreshAll = useCallback(() => {
    list.retry();
    if (selected) {
      detail.retry();
      timeline.retry();
    }
  }, [list, selected, detail, timeline]);

  const run = useCallback(
    async (action: () => Promise<unknown>, done: string) => {
      if (busy) return;
      setBusy(true);
      setActionError("");
      try {
        await action();
        notify(done);
        refreshAll();
      } catch (error) {
        setActionError(errorText(error));
        // A conflict means our snapshot is stale; refresh so the operator sees
        // the real row_version before retrying.
        if (error instanceof ApiError && error.status === 409) refreshAll();
      } finally {
        setBusy(false);
      }
    },
    [busy, notify, refreshAll],
  );

  const actorOf = () => actor.trim() || "运营者";
  const items = list.data?.items || [];

  return (
    <div className="page">
      <Section
        title="优化单元"
        icon={<Target size={20} />}
        action={
          <div className="toolbar">
            <label className="inline-field">
              <span>操作人</span>
              <input
                value={actor}
                onChange={(e) => setActor(e.target.value)}
                placeholder="操作人标识"
                aria-label="操作人标识"
              />
            </label>
            <label className="inline-field">
              <span>状态</span>
              <select
                value={status}
                onChange={(e) => setStatus(e.target.value)}
                aria-label="按状态筛选"
              >
                <option value="">全部状态</option>
                <option value="draft">草稿</option>
                <option value="active">进行中</option>
                <option value="paused">已暂停</option>
                <option value="completed">已完成</option>
                <option value="archived">已归档</option>
              </select>
            </label>
            <button
              className="button primary"
              onClick={() => setCreating((v) => !v)}
              aria-expanded={creating}
            >
              <Plus size={16} />
              {creating ? "收起创建表单" : "新建单元"}
            </button>
            <button className="icon-button" onClick={refreshAll} aria-label="刷新">
              <RefreshCw size={16} />
            </button>
          </div>
        }
      >
        {list.loading ? (
          <Loading />
        ) : list.error ? (
          <ErrorNotice retry={list.retry}>{list.error}</ErrorNotice>
        ) : items.length === 0 ? (
          <Empty title="还没有优化单元">
            点击「新建单元」创建第一个优化目标；草稿可以先不完整，激活前补齐范围与基线即可。
          </Empty>
        ) : (
          <table className="data-table">
            <thead>
              <tr>
                <th>编码</th>
                <th>标题</th>
                <th>品牌</th>
                <th>状态</th>
                <th>周期</th>
                <th>优先级</th>
                <th>更新时间</th>
              </tr>
            </thead>
            <tbody>
              {items.map((item) => (
                <tr
                  key={item.id}
                  className={selected === item.id ? "selected" : ""}
                  onClick={() => {
                    setSelected(item.id);
                    setActionError("");
                  }}
                >
                  <td>
                    <code>{item.code}</code>
                  </td>
                  <td>
                    {item.title}
                    {item.is_mock ? "（演示）" : ""}
                  </td>
                  <td>
                    <BrandName id={item.brand_id} brands={brands} />
                  </td>
                  <td>
                    <StatusTag value={item.status} />
                  </td>
                  <td>第 {item.cycle_no} 轮</td>
                  <td>P{item.priority}</td>
                  <td>{date(item.updated_at)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </Section>

      {creating && (
        <UnitForm
          mode="create"
          brands={brands}
          busy={busy}
          onCancel={() => setCreating(false)}
          onSubmit={(payload, code) =>
            run(async () => {
              const created = await request<UnitDetail>("POST", "/optimization-units", {
                ...payload,
                actor_label: actorOf(),
              });
              setCreating(false);
              setSelected(created.id);
              notify(`已创建草稿 ${code}`);
            }, "已创建草稿单元")
          }
        />
      )}

      {actionError && <ErrorNotice>{actionError}</ErrorNotice>}

      {/* 只渲染与当前选择匹配的详情，避免切换时把上一份（或 /health 占位）数据当成单元。 */}
      {selected && detail.data && detail.data.id === selected && (
        <DetailPanel
          unit={detail.data}
          detail={detail}
          timeline={timeline}
          busy={busy}
          actorOf={actorOf}
          run={run}
          onRefresh={refreshAll}
          notify={notify}
        />
      )}
    </div>
  );
}

/* -------------------------------------------------------------- create/edit */

function UnitForm({
  mode,
  unit,
  brands,
  busy,
  onCancel,
  onSubmit,
}: {
  mode: "create" | "edit";
  unit?: UnitDetail;
  brands: Brand[];
  busy: boolean;
  onCancel: () => void;
  onSubmit: (payload: Record<string, unknown>, code: string) => void;
}) {
  const [brand, setBrand] = useState(unit?.brand_id || brands[0]?.id || "");
  const [code, setCode] = useState(unit?.code || "");
  const [title, setTitle] = useState(unit?.title || "");
  const [objective, setObjective] = useState(unit?.objective || "");
  const [context, setContext] = useState(unit?.business_context || "");
  const [priority, setPriority] = useState(String(unit?.priority ?? 3));
  const [owner, setOwner] = useState(unit?.owner_label || "");
  const [platforms, setPlatforms] = useState((unit?.scope?.platforms || []).join(", "));
  const [coverage, setCoverage] = useState((unit?.scope?.coverage || []).join(", "));
  const [sampleTypes, setSampleTypes] = useState((unit?.scope?.sample_types || []).join(", "));
  const [windowDays, setWindowDays] = useState(String(unit?.scope?.window_days ?? 14));
  const [criteria, setCriteria] = useState<CriteriaRow[]>(
    unit ? criteriaToRows(unit.success_criteria) : [blankCriterion(0)],
  );
  const [targets, setTargets] = useState<TargetRow[]>(
    unit ? targetsToRows(unit.metric_targets) : [blankTarget()],
  );
  const [requiredRetests, setRequiredRetests] = useState(
    String(unit?.acceptance_policy?.required_retests ?? 1),
  );
  const [maxWaivers, setMaxWaivers] = useState(String(unit?.acceptance_policy?.max_waivers ?? 0));
  const [baselineWindow, setBaselineWindow] = useState(
    String(unit?.acceptance_policy?.baseline_window_days ?? 30),
  );
  const [manualReview, setManualReview] = useState(
    unit?.acceptance_policy?.manual_review_required ?? false,
  );
  const [qualityStatement, setQualityStatement] = useState(
    unit?.acceptance_policy?.require_quality_statement ?? false,
  );
  const [formError, setFormError] = useState("");

  function build(): Record<string, unknown> | null {
    setFormError("");
    if (mode === "create" && !brand) {
      setFormError("请选择品牌");
      return null;
    }
    if (!code.trim() && mode === "create") {
      setFormError("请填写编码");
      return null;
    }
    if (!title.trim()) {
      setFormError("请填写标题");
      return null;
    }
    if (!objective.trim()) {
      setFormError("请填写目标");
      return null;
    }
    for (const row of criteria) {
      if (!row.criterion_id.trim()) {
        setFormError("成功标准需要编号");
        return null;
      }
      if (!row.description.trim()) {
        setFormError("成功标准需要填写说明");
        return null;
      }
      if (row.kind === "metric" && !row.metric) {
        setFormError("指标标准需要选择指标");
        return null;
      }
      if (row.kind === "metric" && row.metric === "exposure_label") {
        if (!row.target_labels.length || !row.target_value.trim()) {
          setFormError("曝光档位标准需要选择目标档位并填写占比门槛");
          return null;
        }
        const value = Number(row.target_value);
        if (!(value > 0 && value <= 1)) {
          setFormError("占比门槛必须满足 0 < 值 ≤ 1");
          return null;
        }
      }
      if (row.kind === "metric" && row.metric !== "exposure_label" && !row.target_value.trim()) {
        setFormError("数值指标标准需要填写目标值");
        return null;
      }
    }
    const policy = {
      required_retests: Number(requiredRetests),
      max_waivers: Number(maxWaivers),
      baseline_window_days: Number(baselineWindow),
      manual_review_required: manualReview,
      require_quality_statement: qualityStatement,
      allowed_alternatives: [],
    };
    if (!(policy.required_retests >= 1)) {
      setFormError("必需复测次数至少为 1");
      return null;
    }
    if (!(policy.baseline_window_days >= 1)) {
      setFormError("基线窗口至少 1 天");
      return null;
    }
    const scope =
      platforms.trim() || coverage.trim() || sampleTypes.trim()
        ? {
            platforms: splitList(platforms),
            coverage: splitList(coverage),
            sample_types: splitList(sampleTypes),
            window_days: Number(windowDays) || 1,
          }
        : undefined;
    if (
      scope &&
      (!scope.platforms.length || !scope.coverage.length || !scope.sample_types.length)
    ) {
      setFormError("范围需要同时填写平台、覆盖渠道与样本类型，或全部留空");
      return null;
    }
    const parsedTargets = rowsToTargets(targets.filter((t) => t.target_value.trim() !== ""));
    return {
      ...(mode === "create" ? { brand_id: brand, code: code.trim() } : {}),
      title: title.trim(),
      objective: objective.trim(),
      business_context: context,
      priority: Number(priority) || 3,
      owner_label: owner.trim() || null,
      ...(scope ? { scope } : {}),
      success_criteria: rowsToCriteria(criteria),
      ...(parsedTargets.length ? { metric_targets: parsedTargets } : {}),
      acceptance_policy: policy,
    };
  }

  return (
    <Section
      title={mode === "create" ? "新建优化单元（草稿）" : "编辑草稿"}
      icon={<Split size={20} />}
      action={
        <div className="toolbar">
          <button className="button" onClick={onCancel} disabled={busy}>
            取消
          </button>
          <button
            className="button primary"
            disabled={busy}
            onClick={() => {
              const payload = build();
              if (payload) onSubmit(payload, code);
            }}
          >
            <Save size={16} />
            保存
          </button>
        </div>
      }
    >
      {formError && <ErrorNotice>{formError}</ErrorNotice>}
      <div className="form-grid">
        {mode === "create" && (
          <label className="inline-field">
            <span>品牌</span>
            <select value={brand} onChange={(e) => setBrand(e.target.value)} aria-label="品牌">
              {brands.map((b) => (
                <option value={b.id} key={b.id}>
                  {b.name}
                </option>
              ))}
            </select>
          </label>
        )}
        {mode === "create" && (
          <label className="inline-field">
            <span>编码</span>
            <input value={code} onChange={(e) => setCode(e.target.value)} aria-label="编码" />
          </label>
        )}
        <label className="inline-field">
          <span>标题</span>
          <input value={title} onChange={(e) => setTitle(e.target.value)} aria-label="标题" />
        </label>
        <label className="inline-field">
          <span>优先级</span>
          <input
            type="number"
            min={1}
            max={5}
            value={priority}
            onChange={(e) => setPriority(e.target.value)}
            aria-label="优先级"
          />
        </label>
        <label className="inline-field">
          <span>负责人（可选）</span>
          <input value={owner} onChange={(e) => setOwner(e.target.value)} aria-label="负责人" />
        </label>
      </div>
      <label className="block-field">
        <span>目标</span>
        <textarea
          value={objective}
          onChange={(e) => setObjective(e.target.value)}
          aria-label="目标"
          rows={2}
        />
      </label>
      <label className="block-field">
        <span>业务背景</span>
        <textarea
          value={context}
          onChange={(e) => setContext(e.target.value)}
          aria-label="业务背景"
          rows={2}
        />
      </label>

      <h4>范围（可留空，激活前必须补齐）</h4>
      <div className="form-grid">
        <label className="inline-field">
          <span>平台（逗号分隔）</span>
          <input value={platforms} onChange={(e) => setPlatforms(e.target.value)} aria-label="平台" />
        </label>
        <label className="inline-field">
          <span>覆盖渠道</span>
          <input value={coverage} onChange={(e) => setCoverage(e.target.value)} aria-label="覆盖渠道" />
        </label>
        <label className="inline-field">
          <span>样本类型</span>
          <input
            value={sampleTypes}
            onChange={(e) => setSampleTypes(e.target.value)}
            aria-label="样本类型"
          />
        </label>
        <label className="inline-field">
          <span>窗口天数</span>
          <input
            type="number"
            min={1}
            value={windowDays}
            onChange={(e) => setWindowDays(e.target.value)}
            aria-label="窗口天数"
          />
        </label>
      </div>

      <h4>成功标准</h4>
      {criteria.map((row, index) => (
        <div className="row-card" key={index}>
          <div className="form-grid">
            <label className="inline-field">
              <span>编号</span>
              <input
                value={row.criterion_id}
                onChange={(e) =>
                  setCriteria((rows) =>
                    rows.map((r, i) => (i === index ? { ...r, criterion_id: e.target.value } : r)),
                  )
                }
                aria-label={`标准编号 ${index + 1}`}
              />
            </label>
            <label className="inline-field">
              <span>类型</span>
              <select
                value={row.kind}
                onChange={(e) =>
                  setCriteria((rows) =>
                    rows.map((r, i) => (i === index ? { ...r, kind: e.target.value } : r)),
                  )
                }
                aria-label={`标准类型 ${index + 1}`}
              >
                <option value="qualitative">定性复核</option>
                <option value="metric">指标</option>
              </select>
            </label>
            <label className="inline-field">
              <span>必需</span>
              <input
                type="checkbox"
                checked={row.required}
                onChange={(e) =>
                  setCriteria((rows) =>
                    rows.map((r, i) => (i === index ? { ...r, required: e.target.checked } : r)),
                  )
                }
                aria-label={`标准必需 ${index + 1}`}
              />
            </label>
            {row.kind === "metric" && (
              <>
                <label className="inline-field">
                  <span>指标</span>
                  <select
                    value={row.metric}
                    onChange={(e) =>
                      setCriteria((rows) =>
                        rows.map((r, i) =>
                          i === index
                            ? {
                                ...r,
                                metric: e.target.value,
                                comparison: e.target.value === "exposure_label" ? "share_gte" : "gte",
                              }
                            : r,
                        ),
                      )
                    }
                    aria-label={`标准指标 ${index + 1}`}
                  >
                    <option value="">请选择</option>
                    {Object.entries(METRICS).map(([value, name]) => (
                      <option value={value} key={value}>
                        {name}
                      </option>
                    ))}
                  </select>
                </label>
                <label className="inline-field">
                  <span>比较</span>
                  <select
                    value={row.comparison}
                    disabled={row.metric === "exposure_label"}
                    onChange={(e) =>
                      setCriteria((rows) =>
                        rows.map((r, i) => (i === index ? { ...r, comparison: e.target.value } : r)),
                      )
                    }
                    aria-label={`标准比较 ${index + 1}`}
                  >
                    {Object.entries(COMPARISONS).map(([value, name]) => (
                      <option value={value} key={value}>
                        {name}
                      </option>
                    ))}
                  </select>
                </label>
                <label className="inline-field">
                  <span>{row.metric === "exposure_label" ? "占比门槛(0-1)" : "目标值"}</span>
                  <input
                    value={row.target_value}
                    onChange={(e) =>
                      setCriteria((rows) =>
                        rows.map((r, i) =>
                          i === index ? { ...r, target_value: e.target.value } : r,
                        ),
                      )
                    }
                    aria-label={`标准目标值 ${index + 1}`}
                  />
                </label>
                {row.metric === "exposure_label" && (
                  <label className="inline-field">
                    <span>目标档位</span>
                    <select
                      multiple
                      value={row.target_labels}
                      onChange={(e) =>
                        setCriteria((rows) =>
                          rows.map((r, i) =>
                            i === index
                              ? {
                                  ...r,
                                  target_labels: Array.from(e.target.selectedOptions).map(
                                    (o) => o.value,
                                  ),
                                }
                              : r,
                          ),
                        )
                      }
                      aria-label={`标准目标档位 ${index + 1}`}
                    >
                      {EXPOSURE_LABELS.map((name) => (
                        <option value={name} key={name}>
                          {name}
                        </option>
                      ))}
                    </select>
                  </label>
                )}
              </>
            )}
            <button
              className="icon-button"
              aria-label={`删除标准 ${index + 1}`}
              onClick={() => setCriteria((rows) => rows.filter((_, i) => i !== index))}
            >
              <Trash2 size={15} />
            </button>
          </div>
          <label className="block-field">
            <span>说明</span>
            <input
              value={row.description}
              onChange={(e) =>
                setCriteria((rows) =>
                  rows.map((r, i) => (i === index ? { ...r, description: e.target.value } : r)),
                )
              }
              aria-label={`标准说明 ${index + 1}`}
            />
          </label>
        </div>
      ))}
      <button
        className="text-button"
        onClick={() => setCriteria((rows) => [...rows, blankCriterion(rows.length)])}
      >
        <Plus size={14} /> 添加成功标准
      </button>

      <h4>指标目标（激活必需）</h4>
      {targets.map((row, index) => (
        <div className="form-grid" key={index}>
          <label className="inline-field">
            <span>指标</span>
            <select
              value={row.metric}
              onChange={(e) =>
                setTargets((rows) =>
                  rows.map((r, i) =>
                    i === index
                      ? {
                          ...r,
                          metric: e.target.value,
                          comparison: e.target.value === "exposure_label" ? "share_gte" : "gte",
                        }
                      : r,
                  ),
                )
              }
              aria-label={`目标指标 ${index + 1}`}
            >
              {Object.entries(METRICS).map(([value, name]) => (
                <option value={value} key={value}>
                  {name}
                </option>
              ))}
            </select>
          </label>
          <label className="inline-field">
            <span>平台（可选）</span>
            <input
              value={row.platform}
              onChange={(e) =>
                setTargets((rows) =>
                  rows.map((r, i) => (i === index ? { ...r, platform: e.target.value } : r)),
                )
              }
              aria-label={`目标平台 ${index + 1}`}
            />
          </label>
          <label className="inline-field">
            <span>渠道（可选）</span>
            <input
              value={row.channel}
              onChange={(e) =>
                setTargets((rows) =>
                  rows.map((r, i) => (i === index ? { ...r, channel: e.target.value } : r)),
                )
              }
              aria-label={`目标渠道 ${index + 1}`}
            />
          </label>
          <label className="inline-field">
            <span>{row.metric === "exposure_label" ? "占比门槛(0-1)" : "目标值"}</span>
            <input
              value={row.target_value}
              onChange={(e) =>
                setTargets((rows) =>
                  rows.map((r, i) => (i === index ? { ...r, target_value: e.target.value } : r)),
                )
              }
              aria-label={`目标值 ${index + 1}`}
            />
          </label>
          {row.metric === "exposure_label" && (
            <label className="inline-field">
              <span>目标档位</span>
              <select
                multiple
                value={row.target_labels}
                onChange={(e) =>
                  setTargets((rows) =>
                    rows.map((r, i) =>
                      i === index
                        ? {
                            ...r,
                            target_labels: Array.from(e.target.selectedOptions).map((o) => o.value),
                          }
                        : r,
                    ),
                  )
                }
                aria-label={`目标档位 ${index + 1}`}
              >
                {EXPOSURE_LABELS.map((name) => (
                  <option value={name} key={name}>
                    {name}
                  </option>
                ))}
              </select>
            </label>
          )}
          <button
            className="icon-button"
            aria-label={`删除目标 ${index + 1}`}
            onClick={() => setTargets((rows) => rows.filter((_, i) => i !== index))}
          >
            <Trash2 size={15} />
          </button>
        </div>
      ))}
      <button className="text-button" onClick={() => setTargets((rows) => [...rows, blankTarget()])}>
        <Plus size={14} /> 添加指标目标
      </button>

      <h4>验收策略</h4>
      <div className="form-grid">
        <label className="inline-field">
          <span>必需复测次数</span>
          <input
            type="number"
            min={1}
            value={requiredRetests}
            onChange={(e) => setRequiredRetests(e.target.value)}
            aria-label="必需复测次数"
          />
        </label>
        <label className="inline-field">
          <span>最多豁免</span>
          <input
            type="number"
            min={0}
            value={maxWaivers}
            onChange={(e) => setMaxWaivers(e.target.value)}
            aria-label="最多豁免"
          />
        </label>
        <label className="inline-field">
          <span>基线窗口（天）</span>
          <input
            type="number"
            min={1}
            value={baselineWindow}
            onChange={(e) => setBaselineWindow(e.target.value)}
            aria-label="基线窗口"
          />
        </label>
        <label className="inline-field">
          <span>需要人工复核</span>
          <input
            type="checkbox"
            checked={manualReview}
            onChange={(e) => setManualReview(e.target.checked)}
            aria-label="需要人工复核"
          />
        </label>
        <label className="inline-field">
          <span>需要数据质量声明</span>
          <input
            type="checkbox"
            checked={qualityStatement}
            onChange={(e) => setQualityStatement(e.target.checked)}
            aria-label="需要数据质量声明"
          />
        </label>
      </div>
    </Section>
  );
}

/* ------------------------------------------------------------------ detail */

function DetailPanel({
  unit,
  detail,
  timeline,
  busy,
  actorOf,
  run,
  onRefresh,
  notify,
}: {
  unit: UnitDetail;
  detail: ReturnType<typeof useResource<UnitDetail>>;
  timeline: ReturnType<typeof useResource<UnitTimelineResponse>>;
  busy: boolean;
  actorOf: () => string;
  run: (action: () => Promise<unknown>, done: string) => Promise<void>;
  onRefresh: () => void;
  notify: (text: string) => void;
}) {
  const [editing, setEditing] = useState(false);
  const [baselineBatch, setBaselineBatch] = useState("");
  const [newObjective, setNewObjective] = useState("");
  const [reason, setReason] = useState("");
  if (detail.loading) return <Loading />;
  if (detail.error) return <ErrorNotice retry={detail.retry}>{detail.error}</ErrorNotice>;

  const transition = (target: string, extra: Record<string, unknown> = {}) =>
    run(
      () =>
        request("POST", `/optimization-units/${encodeURIComponent(unit.id)}/transition`, {
          target_status: target,
          expected_version: unit.row_version,
          actor_label: actorOf(),
          ...(reason.trim() ? { reason: reason.trim() } : {}),
          ...extra,
        }),
      `已切换到${UNIT_STATUS[target] || target}`,
    );

  const missing = [
    unit.scope ? "" : "范围（平台/覆盖/样本类型）",
    (unit.metric_targets || []).length ? "" : "指标目标",
    unit.question_scope.length ? "" : "题目范围",
    (unit.success_criteria || []).length ? "" : "成功标准",
    unit.intent_ids.length ? "" : "至少一个有效 UserIntent",
  ].filter(Boolean);

  return (
    <>
      <Section
        title={`${unit.code} · ${unit.title || "未命名单元"}`}
        icon={<Split size={20} />}
        action={
          <div className="toolbar">
            <StatusTag value={unit.status} />
            <span className="hint">版本 v{unit.row_version}</span>
          </div>
        }
      >
        <div className="detail-grid">
          <div>
            <h4>目标</h4>
            <p>{unit.objective}</p>
            {unit.business_context && (
              <>
                <h4>业务背景</h4>
                <p>{unit.business_context}</p>
              </>
            )}
            <h4>范围</h4>
            {unit.scope ? (
              <p>
                平台 {unit.scope.platforms.join("、")} · 覆盖 {unit.scope.coverage.join("、")} · 样本{" "}
                {unit.scope.sample_types.join("、")} · 窗口 {unit.scope.window_days} 天
              </p>
            ) : (
              <p>尚未设置范围。</p>
            )}
            <h4>指标目标</h4>
            {(unit.metric_targets || []).length ? (
              <ul>
                {unit.metric_targets!.map((target, index) => (
                  <li key={index}>
                    {METRICS[target.metric] || target.metric}
                    {target.platform ? ` @ ${target.platform}` : ""} ·{" "}
                    {COMPARISONS[target.comparison] || target.comparison}{" "}
                    {target.comparison === "share_gte"
                      ? `${(Number(target.target_value || 0) * 100).toFixed(0)}%`
                      : target.target_value}
                    {target.target_labels?.length ? ` · ${target.target_labels.join("、")}` : ""}
                  </li>
                ))}
              </ul>
            ) : (
              <p>尚未设置指标目标。</p>
            )}
            <h4>成功标准</h4>
            <ul>
              {unit.success_criteria.map((criterion, index) => (
                <li key={index}>
                  {String(criterion.description || "")}
                  {criterion.required === false ? "（可选）" : ""}
                </li>
              ))}
            </ul>
          </div>
          <div>
            <h4>状态</h4>
            <p>
              <StatusTag value={unit.status} /> · 第 {unit.cycle_no} 轮 · P{unit.priority}
              {unit.owner_label ? ` · 负责人 ${unit.owner_label}` : ""}
              {unit.is_mock ? " · 演示数据" : ""}
            </p>
            <h4>当前基线</h4>
            {unit.baseline_batch_id ? (
              <p>
                批次 <code>{unit.baseline_batch_id}</code> · 冻结于{" "}
                {date(String(unit.baseline_snapshot?.frozen_at || ""))}
              </p>
            ) : (
              <p>尚未冻结基线。</p>
            )}
            <h4>问题覆盖</h4>
            <p>
              共 {unit.coverage.total_questions} 个问题 · {unit.coverage.needs_review_count} 个待复核
            </p>
            <h4>复测资格</h4>
            {unit.eligibility ? (
              <p>
                有效复测对 {unit.eligibility.qualifying_pairs}/{unit.eligibility.required_retests}
                {unit.eligibility.evidence_integrity_ok ? "" : " · 证据完整性异常"}
                {unit.eligibility.snapshot_digest_ok ? "" : " · 快照指纹异常"}
                {unit.eligibility.reason_codes.length
                  ? ` · ${unit.eligibility.reason_codes.map(reasonText).join("；")}`
                  : ""}
              </p>
            ) : (
              <p>草稿阶段不做复测资格判定。</p>
            )}
            <h4>生命周期操作</h4>
            <Transitions
              unit={unit}
              busy={busy}
              reason={reason}
              setReason={setReason}
              baselineBatch={baselineBatch}
              setBaselineBatch={setBaselineBatch}
              newObjective={newObjective}
              setNewObjective={setNewObjective}
              missing={missing}
              transition={transition}
              onEdit={() => setEditing((v) => !v)}
            />
          </div>
        </div>
      </Section>

      {editing && unit.status === "draft" && (
        <UnitForm
          mode="edit"
          unit={unit}
          brands={[]}
          busy={busy}
          onCancel={() => setEditing(false)}
          onSubmit={(payload, code) =>
            run(async () => {
              const body: Record<string, unknown> = {
                ...payload,
                expected_version: unit.row_version,
                actor_label: actorOf(),
              };
              delete body.brand_id;
              delete body.code;
              await request("PATCH", `/optimization-units/${encodeURIComponent(unit.id)}`, body);
              setEditing(false);
              notify(`已保存草稿 ${code}`);
            }, "已保存草稿")
          }
        />
      )}

      {unit.status === "active" && (
        <AcceptancePanel unit={unit} busy={busy} actorOf={actorOf} run={run} />
      )}

      <LinksPanel unit={unit} busy={busy} actorOf={actorOf} run={run} />

      {unit.question_scope.length > 0 && (
        <QuestionPanel unit={unit} busy={busy} actorOf={actorOf} run={run} />
      )}

      <Section title="时间线">
        {timeline.loading ? (
          <Loading />
        ) : timeline.error ? (
          <ErrorNotice retry={timeline.retry}>{timeline.error}</ErrorNotice>
        ) : (
          <ul className="timeline-list" aria-label="状态时间线">
            {(timeline.data?.events || []).map((event) => (
              <li key={event.id}>
                <span className="timeline-time">{date(event.created_at)}</span>
                <span>
                  {event.from_status ? `${UNIT_STATUS[event.from_status] || label(event.from_status)} → ` : ""}
                  <strong>{UNIT_STATUS[event.to_status] || label(event.to_status)}</strong>
                  {event.reason ? ` · ${event.reason}` : ""} · 第 {event.cycle_no} 轮 ·{" "}
                  {event.actor_label}
                </span>
              </li>
            ))}
          </ul>
        )}
        <button className="text-button" onClick={onRefresh}>
          <RefreshCw size={14} /> 刷新时间线
        </button>
      </Section>
    </>
  );
}

function Transitions({
  unit,
  busy,
  reason,
  setReason,
  baselineBatch,
  setBaselineBatch,
  newObjective,
  setNewObjective,
  missing,
  transition,
  onEdit,
}: {
  unit: UnitDetail;
  busy: boolean;
  reason: string;
  setReason: (value: string) => void;
  baselineBatch: string;
  setBaselineBatch: (value: string) => void;
  newObjective: string;
  setNewObjective: (value: string) => void;
  missing: string[];
  transition: (target: string, extra?: Record<string, unknown>) => void;
  onEdit: () => void;
}) {
  if (unit.status === "archived") return <p className="hint">已归档：只读，不能再次变更。</p>;
  return (
    <div className="stack">
      <label className="inline-field">
        <span>变更原因（暂停 / 恢复 / 重启 / 归档必填）</span>
        <input value={reason} onChange={(e) => setReason(e.target.value)} aria-label="变更原因" />
      </label>
      {unit.status === "draft" && (
        <>
          {missing.length > 0 && (
            <p className="hint">
              <AlertCircle size={14} /> 激活前仍需补齐：{missing.join("、")}
            </p>
          )}
          <label className="inline-field">
            <span>基线批次 ID（必填）</span>
            <input
              value={baselineBatch}
              onChange={(e) => setBaselineBatch(e.target.value)}
              placeholder="选择已完成且包含本单元题目的监测批次"
              aria-label="基线批次 ID"
            />
          </label>
          <div className="toolbar">
            <button
              className="button primary"
              disabled={busy || !baselineBatch.trim() || missing.length > 0}
              onClick={() =>
                transition("active", { baseline_batch_id: baselineBatch.trim() })
              }
            >
              激活并冻结基线
            </button>
            <button className="button" disabled={busy} onClick={onEdit}>
              编辑草稿
            </button>
            <button
              className="button"
              disabled={busy || !reason.trim()}
              onClick={() => transition("archived")}
            >
              归档
            </button>
          </div>
        </>
      )}
      {unit.status === "active" && (
        <div className="toolbar">
          <button
            className="button"
            disabled={busy || !reason.trim()}
            onClick={() => transition("paused")}
          >
            暂停
          </button>
          <button
            className="button"
            disabled={busy || !reason.trim()}
            onClick={() => transition("archived")}
          >
            归档
          </button>
          <span className="hint">完成验收请使用下方「验收与完成」面板。</span>
        </div>
      )}
      {unit.status === "paused" && (
        <div className="toolbar">
          <button
            className="button primary"
            disabled={busy || !reason.trim()}
            onClick={() => transition("active")}
          >
            恢复
          </button>
          <button
            className="button"
            disabled={busy || !reason.trim()}
            onClick={() => transition("archived")}
          >
            归档
          </button>
        </div>
      )}
      {unit.status === "completed" && (
        <>
          <label className="inline-field">
            <span>新周期基线批次（必填，且不能与上一周期相同）</span>
            <input
              value={baselineBatch}
              onChange={(e) => setBaselineBatch(e.target.value)}
              aria-label="新周期基线批次"
            />
          </label>
          <label className="inline-field">
            <span>新周期目标（可选）</span>
            <input
              value={newObjective}
              onChange={(e) => setNewObjective(e.target.value)}
              aria-label="新周期目标"
            />
          </label>
          <div className="toolbar">
            <button
              className="button primary"
              disabled={busy || !baselineBatch.trim() || !reason.trim()}
              onClick={() =>
                transition("active", {
                  baseline_batch_id: baselineBatch.trim(),
                  ...(newObjective.trim() ? { objective: newObjective.trim() } : {}),
                })
              }
            >
              开启新周期
            </button>
            <button
              className="button"
              disabled={busy || !reason.trim()}
              onClick={() => transition("archived")}
            >
              归档
            </button>
          </div>
        </>
      )}
    </div>
  );
}

/* ------------------------------------------------------------- acceptance */

function AcceptancePanel({
  unit,
  busy,
  actorOf,
  run,
}: {
  unit: UnitDetail;
  busy: boolean;
  actorOf: () => string;
  run: (action: () => Promise<unknown>, done: string) => Promise<void>;
}) {
  const [reviews, setReviews] = useState<Record<string, { outcome: string; note: string }>>({});
  const [quality, setQuality] = useState("");
  const [reason, setReason] = useState("");
  const [error, setError] = useState("");
  const eligibility = unit.eligibility;
  const missing: string[] = [];
  if (!eligibility) missing.push("复测资格尚未计算");
  else {
    if (eligibility.qualifying_pairs < (eligibility.required_retests || 1))
      missing.push(`有效复测 ${eligibility.qualifying_pairs}/${eligibility.required_retests}`);
    if (!eligibility.evidence_integrity_ok) missing.push("证据完整性异常");
    if (!eligibility.snapshot_digest_ok) missing.push("快照指纹异常");
  }
  if (unit.acceptance_policy.require_quality_statement && !quality.trim())
    missing.push("数据质量声明");
  const qualitative = unit.success_criteria.filter(
    (c) => c.kind === "qualitative" && c.required !== false,
  );
  const unreviewed = qualitative.filter((c) => !reviews[String(c.criterion_id)]);

  function submit() {
    setError("");
    if (!reason.trim()) {
      setError("请填写完成原因");
      return;
    }
    if (unit.acceptance_policy.require_quality_statement && !quality.trim()) {
      setError("验收策略要求填写数据质量声明");
      return;
    }
    if (unreviewed.length) {
      setError(`以下定性标准仍缺复核意见：${unreviewed.map((c) => c.criterion_id).join("、")}`);
      return;
    }
    const now = new Date().toISOString();
    const criterion_reviews = Object.entries(reviews).map(([criterion_id, value]) => ({
      criterion_id,
      reviewer_label: actorOf(),
      outcome: value.outcome,
      note: value.note || null,
      reviewed_at: now,
    }));
    run(
      () =>
        request("POST", `/optimization-units/${encodeURIComponent(unit.id)}/transition`, {
          target_status: "completed",
          expected_version: unit.row_version,
          actor_label: actorOf(),
          reason: reason.trim(),
          acceptance: {
            criterion_reviews,
            data_quality_statement: quality.trim() || null,
            reason: reason.trim(),
            actor_label: actorOf(),
          },
        }),
      "已完成验收并关闭本轮",
    );
  }

  return (
    <Section title="验收与完成">
      {error && <ErrorNotice>{error}</ErrorNotice>}
      <div className="detail-grid">
        <div>
          <h4>本轮成功标准</h4>
          <ul>
            {unit.success_criteria.map((criterion) => {
              const id = String(criterion.criterion_id);
              const review = reviews[id] || { outcome: "approved", note: "" };
              return (
                <li key={id}>
                  <strong>{id}</strong> · {String(criterion.description || "")}
                  {criterion.required === false ? "（可选）" : ""}
                  {criterion.kind === "metric" ? (
                    <span className="hint">
                      {" "}
                      （指标 {METRICS[String(criterion.metric)] || String(criterion.metric)} ·{" "}
                      {COMPARISONS[String(criterion.comparison)] || String(criterion.comparison)}{" "}
                      {String(criterion.target_value ?? "")}；实际值由服务端计算）
                    </span>
                  ) : (
                    <div className="toolbar">
                      <select
                        value={review.outcome}
                        onChange={(e) =>
                          setReviews((all) => ({
                            ...all,
                            [id]: { ...review, outcome: e.target.value },
                          }))
                        }
                        aria-label={`复核结论 ${id}`}
                      >
                        <option value="approved">通过</option>
                        <option value="rejected">不通过</option>
                      </select>
                      <input
                        value={review.note}
                        placeholder="复核说明"
                        onChange={(e) =>
                          setReviews((all) => ({
                            ...all,
                            [id]: { ...review, note: e.target.value },
                          }))
                        }
                        aria-label={`复核说明 ${id}`}
                      />
                    </div>
                  )}
                </li>
              );
            })}
          </ul>
        </div>
        <div>
          <h4>复测资格</h4>
          {eligibility ? (
            <p>
              有效复测对 {eligibility.qualifying_pairs}/{eligibility.required_retests}
              {eligibility.reason_codes.length
                ? ` · ${eligibility.reason_codes.map(reasonText).join("；")}`
                : ""}
            </p>
          ) : (
            <p>尚未计算。</p>
          )}
          <h4>完成前缺失条件</h4>
          {missing.length ? (
            <ul>
              {missing.map((item) => (
                <li key={item}>{item}</li>
              ))}
            </ul>
          ) : (
            <p>数据侧条件已满足，可以提交完成。</p>
          )}
          <label className="block-field">
            <span>数据质量声明</span>
            <textarea
              value={quality}
              onChange={(e) => setQuality(e.target.value)}
              rows={2}
              aria-label="数据质量声明"
            />
          </label>
          <label className="block-field">
            <span>完成原因</span>
            <textarea
              value={reason}
              onChange={(e) => setReason(e.target.value)}
              rows={2}
              aria-label="完成原因"
            />
          </label>
          <button className="button primary" disabled={busy} onClick={submit}>
            提交验收并完成
          </button>
        </div>
      </div>
    </Section>
  );
}

/* ------------------------------------------------------------------ links */

function LinksPanel({
  unit,
  busy,
  actorOf,
  run,
}: {
  unit: UnitDetail;
  busy: boolean;
  actorOf: () => string;
  run: (action: () => Promise<unknown>, done: string) => Promise<void>;
}) {
  const intents = useResource<{
    items: { id: string; name?: string; title?: string; status: string }[];
  }>(`/intents?brand_id=${encodeURIComponent(unit.brand_id)}&limit=200`);
  const tasks = useResource<{ id: string; title: string; status: string; is_mock?: boolean }[]>(
    `/tasks?brand_id=${encodeURIComponent(unit.brand_id)}`,
  );
  const [intentId, setIntentId] = useState("");
  const [taskId, setTaskId] = useState("");
  const readOnly = ["completed", "archived"].includes(unit.status);
  const availableIntents = (intents.data?.items || []).filter(
    (item) => item.status === "active" && !unit.intent_ids.includes(item.id),
  );
  const availableTasks = (tasks.data || []).filter(
    (item) =>
      !unit.linked_task_ids.includes(item.id) &&
      Boolean(item.is_mock) === Boolean(unit.is_mock) &&
      item.status !== "archived",
  );
  return (
    <Section title="关联意图与任务">
      <div className="detail-grid">
        <div>
          <h4>意图</h4>
          <ul>
            {unit.intent_ids.map((id) => (
              <li key={id}>
                <code>{id}</code>{" "}
                {!readOnly && (
                  <button
                    className="text-button"
                    disabled={busy}
                    onClick={() =>
                      run(
                        () =>
                          request(
                            "DELETE",
                            `/optimization-units/${encodeURIComponent(unit.id)}/intents/${encodeURIComponent(id)}${query(
                              {
                                expected_version: String(unit.row_version),
                                actor_label: actorOf(),
                              },
                            )}`,
                          ),
                        "已解除意图关联",
                      )
                    }
                  >
                    解除
                  </button>
                )}
              </li>
            ))}
            {unit.intent_ids.length === 0 && <li className="hint">尚未关联意图</li>}
          </ul>
          {!readOnly && (
            <div className="toolbar">
              <select
                value={intentId}
                onChange={(e) => setIntentId(e.target.value)}
                aria-label="选择意图"
              >
                <option value="">选择 active 意图</option>
                {availableIntents.map((item) => (
                  <option value={item.id} key={item.id}>
                    {item.name || item.title || item.id}
                  </option>
                ))}
              </select>
              <button
                className="button"
                disabled={busy || !intentId}
                onClick={() =>
                  run(
                    () =>
                      request("POST", `/optimization-units/${encodeURIComponent(unit.id)}/intents`, {
                        intent_id: intentId,
                        relation_type: "primary",
                        expected_version: unit.row_version,
                        actor_label: actorOf(),
                      }),
                    "已关联意图",
                  )
                }
              >
                添加
              </button>
            </div>
          )}
        </div>
        <div>
          <h4>任务</h4>
          <ul>
            {unit.linked_task_ids.map((id) => (
              <li key={id}>
                <code>{id}</code>{" "}
                {!readOnly && (
                  <button
                    className="text-button"
                    disabled={busy}
                    onClick={() =>
                      run(
                        () =>
                          request(
                            "DELETE",
                            `/optimization-units/${encodeURIComponent(unit.id)}/tasks/${encodeURIComponent(id)}${query(
                              {
                                expected_version: String(unit.row_version),
                                actor_label: actorOf(),
                              },
                            )}`,
                          ),
                        "已解除任务关联",
                      )
                    }
                  >
                    解除
                  </button>
                )}
              </li>
            ))}
            {unit.linked_task_ids.length === 0 && <li className="hint">尚未关联任务</li>}
          </ul>
          {!readOnly && (
            <div className="toolbar">
              <select
                value={taskId}
                onChange={(e) => setTaskId(e.target.value)}
                aria-label="选择任务"
              >
                <option value="">选择同环境任务</option>
                {availableTasks.map((item) => (
                  <option value={item.id} key={item.id}>
                    {item.title}
                  </option>
                ))}
              </select>
              <button
                className="button"
                disabled={busy || !taskId}
                onClick={() =>
                  run(
                    () =>
                      request("POST", `/optimization-units/${encodeURIComponent(unit.id)}/tasks`, {
                        task_id: taskId,
                        relation_type: "primary",
                        expected_version: unit.row_version,
                        actor_label: actorOf(),
                      }),
                    "已关联任务",
                  )
                }
              >
                添加
              </button>
            </div>
          )}
          {tasks.error && <p className="hint">任务列表读取失败：{tasks.error}</p>}
        </div>
      </div>
      <button
        className="text-button"
        onClick={() => {
          intents.retry();
          tasks.retry();
        }}
      >
        <RefreshCw size={14} /> 刷新可选对象
      </button>
      <span className="hint">关联对象由服务端校验品牌、环境与任务状态。</span>
    </Section>
  );
}

/* -------------------------------------------------------------- questions */

function QuestionPanel({
  unit,
  busy,
  actorOf,
  run,
}: {
  unit: UnitDetail;
  busy: boolean;
  actorOf: () => string;
  run: (action: () => Promise<unknown>, done: string) => Promise<void>;
}) {
  const questions = useResource<{ id: string; prompt?: string; version: number }[]>(
    `/questions?brand_id=${encodeURIComponent(unit.brand_id)}`,
  );
  const latest = useMemo(() => {
    const map = new Map<string, number>();
    (questions.data || []).forEach((item) => map.set(item.id, Number(item.version)));
    return map;
  }, [questions.data]);
  return (
    <Section
      title="问题范围"
      action={
        <button className="text-button" onClick={questions.retry}>
          <RefreshCw size={14} /> 刷新最新版本
        </button>
      }
    >
      {questions.error && <p className="hint">题目列表读取失败：{questions.error}</p>}
      <table className="data-table">
        <thead>
          <tr>
            <th>问题</th>
            <th>映射版本</th>
            <th>最新版本</th>
            <th>角色</th>
            <th>状态</th>
            <th></th>
          </tr>
        </thead>
        <tbody>
          {unit.question_scope.map((item) => {
            const newest = latest.get(item.question_id);
            const stale =
              unit.coverage.stale_question_ids.includes(item.question_id) ||
              (newest !== undefined && newest !== item.question_version);
            return (
              <tr key={item.question_id}>
                <td>
                  <code>{item.question_id}</code>
                </td>
                <td>v{item.question_version}</td>
                <td>{newest === undefined ? "读取中…" : `v${newest}`}</td>
                <td>{SCOPE_ROLES[item.scope_role] || label(item.scope_role)}</td>
                <td>
                  <StatusTag value={stale ? "needs_review" : "synced"} text={stale ? "待复核" : "已同步"} />
                </td>
                <td>
                  {stale && newest !== undefined && (
                    <button
                      className="text-button"
                      disabled={busy}
                      onClick={() =>
                        run(
                          () =>
                            request(
                              "POST",
                              `/optimization-units/${encodeURIComponent(unit.id)}/questions/${encodeURIComponent(item.question_id)}/review`,
                              {
                                question_version: newest,
                                expected_version: unit.row_version,
                                actor_label: actorOf(),
                              },
                            ),
                          "已把题目映射复核为最新版本",
                        )
                      }
                    >
                      复核为 v{newest}
                    </button>
                  )}
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </Section>
  );
}
