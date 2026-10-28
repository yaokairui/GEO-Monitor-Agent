import {
  AlertCircle,
  ArrowRight,
  BarChart3,
  Clock3,
  Lightbulb,
  ListTodo,
  RefreshCw,
} from "lucide-react";
import { useResource } from "./hooks";
import { query } from "./api";
import {
  Badge,
  BrandName,
  date,
  Empty,
  ErrorNotice,
  label,
  Loading,
  More,
  Section,
} from "./ui";
import type {
  Brand,
  ContentStrategyIdea,
  Diagnosis,
  DiagnosisGroup,
  Overview as OverviewData,
  Trend,
} from "./types";
export function TrendChart({
  trend,
  brands,
  note,
}: {
  trend: Trend[];
  brands: Brand[];
  note?: string;
}) {
  if (!trend.length)
    return (
      <Empty title="暂不展示趋势">
        {note || "需要同口径样本；缺失日期不会插值。"}
      </Empty>
    );
  const dates = [...new Set(trend.map((t) => t.date))].sort();
  const width = 620,
    height = 200,
    left = 40,
    top = 15,
    bottom = 35,
    plotHeight = height - top - bottom;
  const values = trend.map((t) => t.rate);
  const normalized = Math.max(...values) <= 1;
  const x = (d: string) =>
    left +
    (dates.length === 1
      ? (width - left - 15) / 2
      : (dates.indexOf(d) / (dates.length - 1)) * (width - left - 15));
  const y = (r: number) =>
    top + plotHeight - ((normalized ? r * 100 : r) / 100) * plotHeight;
  return (
    <div className="chart">
      <svg
        viewBox={`0 0 ${width} ${height}`}
        role="img"
        aria-label="各品牌真实样本提及率趋势"
      >
        {[0, 25, 50, 75, 100].map((v) => (
          <g key={v}>
            <line
              x1={left}
              x2={width - 10}
              y1={y(normalized ? v / 100 : v)}
              y2={y(normalized ? v / 100 : v)}
              stroke="var(--line)"
            />
            <text
              x={left - 10}
              y={y(normalized ? v / 100 : v) + 4}
              textAnchor="end"
            >
              {v}%
            </text>
          </g>
        ))}
        {brands.map((b) => {
          const rows = trend
            .filter((t) => t.brand_id === b.id)
            .sort((a, b) => a.date.localeCompare(b.date));
          return (
            <g key={b.id}>
              <polyline
                points={rows.map((t) => `${x(t.date)},${y(t.rate)}`).join(" ")}
                fill="none"
                stroke={b.color}
                strokeWidth="2.5"
              />
              {rows.map((t) => (
                <circle
                  key={t.date}
                  cx={x(t.date)}
                  cy={y(t.rate)}
                  r="3"
                  fill={b.color}
                >
                  <title>
                    {b.name} {t.date}：
                    {normalized ? Math.round(t.rate * 100) : t.rate}% ·{" "}
                    {t.samples} 个样本
                  </title>
                </circle>
              ))}
            </g>
          );
        })}
        {dates
          .filter(
            (_, i) =>
              i === 0 ||
              i === dates.length - 1 ||
              i === Math.floor(dates.length / 2),
          )
          .map((d) => (
            <text key={d} x={x(d)} y={height - 8} textAnchor="middle">
              {d.slice(5, 10)}
            </text>
          ))}
      </svg>
      <div className="chart-legend">
        {brands
          .filter((b) => trend.some((t) => t.brand_id === b.id))
          .map((b) => (
            <BrandName key={b.id} id={b.id} brands={brands} />
          ))}
      </div>
    </div>
  );
}
export function IssuesTable({
  issues,
  groups,
  brands,
  onDetail,
  onGroup,
}: {
  issues: Diagnosis[];
  groups?: DiagnosisGroup[];
  brands: Brand[];
  onDetail: (id: string) => void;
  onGroup?: (ids: string[]) => void;
}) {
  const rows = groups || issues;
  return rows.length ? (
    <div className="table-wrap">
      <table>
        <thead>
          <tr>
            <th>品牌</th>
            <th>发现的问题</th>
            <th>建议行动</th>
            <th>状态</th>
            <th>操作</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((issue) => {
            const group = "diagnosis_ids" in issue ? issue : null;
            const id = group ? group.diagnosis_ids[0] : issue.id;
            return (
            <tr key={issue.id}>
              <td>
                <BrandName id={issue.brand_id} brands={brands} />
              </td>
              <td className="issue-title">
                <button className="row-link" onClick={() => group && onGroup ? onGroup(group.diagnosis_ids) : onDetail(id)}>
                  {issue.title}
                </button>
                <span className="subline">{group ? `${group.count} 条同类观测${group.platforms.length ? ` · ${group.platforms.join("、")}` : ""}` : issue.observation}</span>
              </td>
              <td className="action-cell">{label(issue.suggested_action)}</td>
              <td>
                <Badge value={issue.status} />
              </td>
              <td>
                <More onClick={() => group && onGroup ? onGroup(group.diagnosis_ids) : onDetail(id)}>{group ? "查看观测" : "查看详情"}</More>
              </td>
            </tr>
          );})}
        </tbody>
      </table>
    </div>
  ) : (
    <Empty title="暂无待处理的问题">
      完成监测后，可在「问题与建议」中运行诊断，核对依据并创建行动任务。
    </Empty>
  );
}

export function groupDiagnosisRows(issues: Diagnosis[]): DiagnosisGroup[] {
  const groups = new Map<string, DiagnosisGroup>();
  for (const issue of issues.filter((item) => item.status === "open")) {
    const key = JSON.stringify([issue.brand_id, issue.kind, issue.suggested_action]);
    const group = groups.get(key);
    if (group) {
      group.count += 1;
      group.diagnosis_ids.push(issue.id);
      if (issue.platform && !group.platforms.includes(issue.platform)) group.platforms.push(issue.platform);
      continue;
    }
    const index = groups.size;
    groups.set(key, {
      id: `group-${index}`,
      brand_id: issue.brand_id,
      kind: issue.kind,
      title: issue.title,
      observation: issue.observation,
      suggested_action: issue.suggested_action,
      status: "open",
      count: 1,
      diagnosis_ids: [issue.id],
      platforms: issue.platform ? [issue.platform] : [],
    });
  }
  return [...groups.values()];
}
export function Overview({
  brandId,
  brands,
  refresh,
  navigate,
  onIssue,
  onIssueGroup,
  onBatch,
  onMonitor,
}: {
  brandId: string;
  brands: Brand[];
  refresh: number;
  navigate: (page: string) => void;
  onIssue: (id: string) => void;
  onIssueGroup: (ids: string[]) => void;
  onBatch: (id: string) => void;
  onMonitor: () => void;
}) {
  const { data, loading, error, retry } = useResource<OverviewData>(
    `/overview${query({ brand_id: brandId })}`,
    refresh,
  );
  const plans = useResource<ContentStrategyIdea[]>(
    `/content-strategy${query({ brand_id: brandId })}`,
    refresh,
  );
  if (loading) return <Loading />;
  if (error) return <ErrorNotice retry={retry}>{error}</ErrorNotice>;
  if (!data) return null;
  const metric = data.metrics;
  const rate = (v: number | null) =>
    v === null || v === undefined
      ? "—"
      : `${(v <= 1 ? v * 100 : v).toFixed(1)}%`;
  return (
    <>
      <section className="hero panel">
        <div className="eyebrow">GEO OPERATIONS</div>
        <h1>
          {brandId
            ? `${brands.find((b) => b.id === brandId)?.name || "品牌"} GEO 运营简报`
            : "三品牌 GEO 运营简报"}
        </h1>
        <p>追踪品牌在 AI 回答中的可见度，把有依据的问题转化为行动。</p>
        <div className="hero-actions">
          <button className="button primary" onClick={onMonitor}><RefreshCw size={15} />开始新监测</button>
          <button className="button secondary" onClick={() => navigate(metric.suggested_actions ? "tasks" : "issues")}>
            {metric.suggested_actions ? "审核待办任务" : "核对诊断问题"}<ArrowRight size={15} />
          </button>
          <span className="next-action-hint">{metric.suggested_actions ? `${metric.suggested_actions} 项待人工审核` : `${metric.pending_issues} 类问题待核对`}</span>
        </div>
        <div className="summary-grid">
          {[
            {
              name: "待处理问题",
              value: metric.pending_issues,
              icon: AlertCircle,
              tone: "red",
              hint: `聚合自 ${metric.pending_observations} 条原始诊断`,
              page: "issues",
            },
            {
              name: "建议行动",
              value: metric.suggested_actions,
              icon: Lightbulb,
              tone: "blue",
              hint: "经过人工审核后执行",
              page: "tasks",
            },
            {
              name: "待复测",
              value: metric.pending_retests,
              icon: RefreshCw,
              tone: "amber",
              hint: "用同一问题、平台与通道验证效果",
              page: "tasks",
            },
          ].map((m) => (
            <button
              key={m.name}
              className={`summary ${m.tone}`}
              onClick={() => navigate(m.page)}
            >
              <span className="summary-icon">
                <m.icon size={26} />
              </span>
              <span>
                <span className="summary-name">{m.name}</span>
                <strong>{m.value ?? "—"}</strong>
                <small>{m.hint}</small>
              </span>
              <ArrowRight size={18} />
            </button>
          ))}
        </div>
      </section>
      <Section
        title="今日运营计划"
        icon={<Lightbulb size={20} />}
        action={<More onClick={() => navigate("content")}>进入内容策略</More>}
      >
        {plans.loading ? <Loading /> : plans.error ? <ErrorNotice retry={plans.retry}>{plans.error}</ErrorNotice> : plans.data?.filter((idea) => idea.review_state !== "rejected").length ? (
          <div className="today-plan-list">
            {plans.data.filter((idea) => idea.review_state !== "rejected").slice(0, 3).map((idea) => (
              <button className="today-plan-row" key={idea.id} onClick={() => navigate("content")}>
                <span className="today-plan-priority"><Badge value={idea.priority} /></span>
                <span className="today-plan-main"><strong>{idea.title}</strong><small>{idea.rationale}</small></span>
                <span className="today-plan-action">{idea.action_type.replaceAll("_", " ")}</span>
                <ArrowRight size={17} />
              </button>
            ))}
          </div>
        ) : (
          <Empty title="还没有可审核的内容方案">导入品牌历史内容和发布记录后，生成可去重的运营计划。</Empty>
        )}
      </Section>
      <Section
        title="重点问题速览"
        icon={<ListTodo size={20} />}
        action={<More onClick={() => navigate("issues")}>查看全部问题</More>}
      >
        <IssuesTable
          issues={[]}
          groups={data.issues.slice(0, 5)}
          brands={brands}
          onDetail={onIssue}
          onGroup={onIssueGroup}
        />
      </Section>
      <div className="overview-bottom">
        <Section
          title="品牌可见度趋势"
          icon={<BarChart3 size={20} />}
          action={<span className="muted small">基于有效样本</span>}
        >
          <TrendChart trend={data.trend} brands={brands} note={data.trend_note} />
          <div className="sample-stats">
            <span>
              有效样本 <b>{metric.valid_samples}</b>
            </span>
            <span>
              品牌提及率 <b>{rate(metric.mention_rate)}</b>
            </span>
            <span>
              自然发现率 <b>{rate(metric.natural_discovery_rate)}</b>
              <small>无品牌问题 {metric.unbranded_samples} 条</small>
            </span>
          </div>
        </Section>
        <Section
          title="最近监测动态"
          icon={<Clock3 size={20} />}
          action={<More onClick={() => navigate("records")}>全部记录</More>}
        >
          {data.recent_batches.length ? (
            <ol className="activity-list">
              {data.recent_batches.slice(0, 5).map((b) => (
                <li key={b.id}>
                  <i className={`activity-dot ${b.status}`} />
                  <div>
                    <time>{date(b.created_at)}</time>
                    <button className="row-link" onClick={() => onBatch(b.id)}>
                      {b.platforms.join(" / ") || "监测批次"}
                    </button>
                    <p>
                      完成 {b.completed} / {b.planned} · 失败 {b.failed}
                    </p>
                  </div>
                  <Badge value={b.status} />
                </li>
              ))}
            </ol>
          ) : (
            <Empty title="尚未运行监测">
              开始监测后，这里会显示批次进度与结果。
            </Empty>
          )}
        </Section>
      </div>
    </>
  );
}
