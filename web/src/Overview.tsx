import {
  AlertCircle,
  ArrowRight,
  BarChart3,
  Clock3,
  Lightbulb,
  ListTodo,
  RefreshCw,
} from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { useResource } from "./hooks";
import { StartupHelp } from "./StartupHelp";
import { BrandDiscoveryOverview } from "./BrandDiscoveryOverview";
import { api, message, query } from "./api";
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
  DiscoveryCohort,
  DiscoveryComparisonMetric,
  DiscoveryDataQuality,
  DiscoveryMetric,
  DiscoveryMetricsResponse,
  DiscoveryStatus,
  DiscoveryWindowComparison,
  DiscoveryWindowListResponse,
  DiscoveryWindowOption,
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

const discoveryStatusLabel: Record<DiscoveryStatus, string> = {
  not_published: "题集尚未发布",
  not_comparable: "数据暂不可比较",
  insufficient_data: "有效样本不足",
  ready: "样本可比较",
};

const discoveryReasonLabel: Record<string, string> = {
  fixed_question_set_not_published: "固定题集尚未发布",
  exploration_queue_not_published: "探索题队列尚未发布",
  no_observations_in_scope: "所选范围内没有观测",
  multiple_cohorts: "数据分属多个采集队列，已分别展示",
  question_version_missing: "缺少问题版本",
  geo_core_version_missing: "缺少固定题集版本",
  platform_missing: "缺少平台信息",
  channel_missing: "缺少采集通道信息",
  config_fingerprint_missing: "缺少采集配置标识",
  alias_version_missing: "缺少品牌别名版本",
  sqlite_question_mapping_missing: "历史问题未映射到固定题集",
};

function discoveryReason(code: string) {
  return discoveryReasonLabel[code] || code.replaceAll("_", " ");
}

function DiscoveryStatusLine({
  status,
  quality,
}: {
  status: DiscoveryStatus;
  quality: DiscoveryDataQuality;
}) {
  return (
    <div className="discovery-status-line" aria-label="发现指标数据状态">
      <span className={`discovery-status-pill status-${status}`}>
        {discoveryStatusLabel[status]}
      </span>
      <span>有效队列 <b>{quality.valid_cohort_count} / {quality.cohort_count}</b></span>
      {quality.reason_codes.length > 0 && (
        <details className="discovery-quality-details">
          <summary>查看数据说明（{quality.reason_codes.length}）</summary>
          <ul>
            {quality.reason_codes.map((reason) => (
              <li key={reason}>{discoveryReason(reason)}</li>
            ))}
          </ul>
        </details>
      )}
    </div>
  );
}

function DiscoveryMetricCard({
  title,
  metric,
}: {
  title: string;
  metric?: DiscoveryMetric | null;
}) {
  const value = metric?.denominator
    ? metric.rate === null
      ? "—"
      : `${(metric.rate * 100).toFixed(1)}%`
    : "—";
  return (
    <article className="discovery-metric">
      <span className="discovery-metric-title">{title}</span>
      <strong className="discovery-metric-value">{value}</strong>
      <span className="discovery-metric-sample">
        {metric == null
          ? "暂无指标数据"
          : metric.denominator === 0
            ? "暂无有效样本"
            : `${metric.numerator} / ${metric.denominator} 个有效样本`}
      </span>
    </article>
  );
}

function DiscoveryCohortDetails({
  cohort,
  exploration = false,
}: {
  cohort: DiscoveryCohort;
  exploration?: boolean;
}) {
  const metrics = cohort.metrics;
  const cohortStatus = exploration
    ? cohort.exploration?.status || "insufficient_data"
    : metrics?.combined_fixed_baseline?.status || "insufficient_data";
  const controls = cohort.independent_by_type.filter(
    (item) => item.question_type === "branded_control",
  );
  const queueLabel = exploration ? "探索队列版本" : "固定题集版本";
  return (
    <article className="discovery-cohort" aria-label={`采集队列 ${cohort.cohort_id}`}>
      <div className="discovery-cohort-heading">
        <strong>采集队列 {cohort.cohort_id}</strong>
        <span className={`discovery-status-pill status-${cohortStatus}`}>
          {discoveryStatusLabel[cohortStatus]}
        </span>
      </div>
      <details className="discovery-cohort-scope">
        <summary>查看采集范围与版本</summary>
        <div className="discovery-scope-grid">
          <span>平台 <b>{cohort.platforms.join("、") || "未知"}</b></span>
          <span>通道 <b>{cohort.channel || "未知"}</b></span>
          <span>{queueLabel} <b>{cohort.queue_id} · {cohort.queue_version}</b></span>
          <span>别名版本 <b>{cohort.alias_version || "未知"}</b></span>
          <span className="discovery-config">采集配置 <code>{cohort.effective_config_fingerprint}</code></span>
        </div>
      </details>
      {exploration ? (
        <DiscoveryMetricCard
          title="探索题提及率"
          metric={cohort.exploration ? {
            question_type: cohort.exploration.question_type,
            status: cohort.exploration.status,
            rate: cohort.exploration.rate,
            numerator: cohort.exploration.mentioned,
            denominator: cohort.exploration.valid,
          } : null}
        />
      ) : (
        <div className="summary-grid">
          <DiscoveryMetricCard title="固定基线提及率" metric={metrics?.combined_fixed_baseline} />
          <DiscoveryMetricCard title="未提示自然发现率" metric={metrics?.unprompted_natural_discovery} />
          <DiscoveryMetricCard title="品牌提示基准率" metric={metrics?.branded_baseline} />
        </div>
      )}
      {controls.length > 0 && (
        <div className="sample-stats">
          <span>品牌提示控制题</span>
          {controls.map((control) => (
            <span key={control.question_type}>
              {control.mentioned} / {control.valid} 个有效样本
            </span>
          ))}
        </div>
      )}
    </article>
  );
}

function DiscoveryMetricsPanel({
  data,
  loading,
  error,
  retry,
  demo,
}: {
  data: DiscoveryMetricsResponse | null;
  loading: boolean;
  error: string;
  retry: () => void;
  demo?: boolean;
}) {
  if (loading) {
    return (
      <Section title="品牌发现表现" icon={<BarChart3 size={20} />} className="discovery-panel">
        <Loading />
      </Section>
    );
  }
  if (error) {
    return (
      <Section title="品牌发现表现" icon={<BarChart3 size={20} />} className="discovery-panel">
        <ErrorNotice retry={retry}>{error}</ErrorNotice>
      </Section>
    );
  }
  if (!data) return null;
  const metrics = data.metrics;
  return (
    <>
      <Section title="固定题集基线" icon={<BarChart3 size={20} />} className="discovery-panel">
        <p className="discovery-intro">关注品牌是否出现在用户真实需求问题的回答中。</p>
        <DiscoveryStatusLine status={data.status} quality={data.data_quality} />
        {data.status === "not_published" && (
          <>
            <p className="muted">固定基线尚未发布，当前不计算基线率。</p>
            <StartupHelp topic="fixed" demo={demo} />
          </>
        )}
        {metrics && data.status !== "not_published" && data.cohorts.length === 0 && (
          <div className="summary-grid">
            <DiscoveryMetricCard title="固定基线提及率" metric={metrics.combined_fixed_baseline} />
            <DiscoveryMetricCard title="未提示自然发现率" metric={metrics.unprompted_natural_discovery} />
            <DiscoveryMetricCard title="品牌提示基准率" metric={metrics.branded_baseline} />
          </div>
        )}
        {data.cohorts.map((cohort) => (
          <DiscoveryCohortDetails key={cohort.cohort_id} cohort={cohort} />
        ))}
        {data.cohorts.length === 0 && data.status !== "not_published" && (
          <Empty title="暂无可展示的固定基线队列" />
        )}
      </Section>
      <Section title="探索题与控制题" icon={<Lightbulb size={20} />} className="discovery-panel">
        <DiscoveryStatusLine
          status={data.exploration.status}
          quality={data.exploration.data_quality}
        />
        {data.exploration.published_queues.length > 0 && (
          <p className="muted">
            已发布探索队列：{data.exploration.published_queues.map((queue) => `${queue.queue_id} ${queue.queue_version}`).join("、")}
          </p>
        )}
        {data.exploration.metric && data.exploration.status !== "not_published" && data.exploration.cohorts.length === 0 && (
          <DiscoveryMetricCard title="探索题提及率" metric={data.exploration.metric} />
        )}
        {data.exploration.cohorts.map((cohort) => (
          <DiscoveryCohortDetails
            key={cohort.cohort_id}
            cohort={cohort}
            exploration
          />
        ))}
        {data.exploration.cohorts.length === 0 && (data.exploration.status === "not_published" || !data.exploration.metric) && (
          data.exploration.status === "not_published" ? (
            <>
              <div className="overview-compact-empty">
                <h3>探索题队列尚未发布</h3>
                <p>发布探索队列后，这里才会按队列版本展示探索题表现。</p>
              </div>
              <StartupHelp topic="exploration" demo={demo} />
            </>
          ) : <Empty title="暂无探索题样本" />
        )}
        {data.exploration.unassigned_exclusions.length > 0 && (
          <p className="muted">
            未归入队列的排除记录：{data.exploration.unassigned_exclusions.map(({ reason, count }) => `${discoveryReason(reason)} ${count} 条`).join("；")}
          </p>
        )}
      </Section>
    </>
  );
}

function BrandDiscoveryMetricsPanel({
  brandId,
  refresh,
  demo,
}: {
  brandId: string;
  refresh: number;
  demo?: boolean;
}) {
  const discovery = useResource<DiscoveryMetricsResponse>(
    `/discovery/metrics${query({ brand_id: brandId })}`,
    refresh,
  );

  return (
    <DiscoveryMetricsPanel
      data={discovery.data}
      loading={discovery.loading}
      error={discovery.error}
      retry={discovery.retry}
      demo={demo}
    />
  );
}

const comparisonMetricLabels: Record<string, string> = {
  combined_fixed_baseline: "固定基线提及率",
  unprompted_natural_discovery: "未提示自然发现率",
  branded_baseline: "品牌提示基准率",
};

const comparisonTypeLabels: Record<string, string> = {
  unprompted_baseline: "未提示基线题",
  branded_baseline: "品牌提示基准题",
  branded_control: "品牌提示控制题",
};

function formatWindowDate(value: string) {
  const date = new Date(value);
  return Number.isNaN(date.valueOf())
    ? value
    : date.toLocaleString("zh-CN", { timeZone: "UTC", hour12: false }) + " UTC";
}

function percent(rate: number | null | undefined) {
  return rate === null || rate === undefined ? "—" : `${(rate * 100).toFixed(1)}%`;
}

function WindowCoverage({ window }: { window: DiscoveryWindowOption }) {
  const coverage = window.coverage;
  return (
    <div className="discovery-window-summary">
      <span>{formatWindowDate(window.start_at)} — {formatWindowDate(window.end_at)}</span>
      <span>批次 {window.batch_id}</span>
      <span>成功 {coverage.successful_slots} / {coverage.expected_slots}</span>
      <span>{coverage.coverage_complete ? "覆盖完整" : "覆盖不完整"}</span>
      <span>失败 {coverage.failed_slots} · 缺失 {coverage.missing_slots} · 重复 {coverage.duplicate_slots}</span>
      <span>未知 {coverage.unknown_slots} · 未安排 {coverage.unscheduled_slots} · 未完成 {coverage.incomplete_slots}</span>
      <span>固定题集 {window.geo_core_version || "未知"}</span>
    </div>
  );
}

function ComparisonMetricRow({
  name,
  metric,
}: {
  name: string;
  metric: DiscoveryComparisonMetric;
}) {
  const delta = metric.delta_percentage_points;
  return (
    <tr>
      <th scope="row">{comparisonMetricLabels[name] || name}</th>
      <td>{percent(metric.before.rate)} <small>{metric.before.numerator} / {metric.before.denominator}</small></td>
      <td>{percent(metric.after.rate)} <small>{metric.after.numerator} / {metric.after.denominator}</small></td>
      <td>{delta === null ? "暂无法计算" : `${delta > 0 ? "+" : ""}${delta.toFixed(1)} 个百分点`}</td>
    </tr>
  );
}

function DiscoveryWindowComparisonPanel({
  brandId,
  brands,
}: {
  brandId: string;
  brands: Brand[];
}) {
  const [windows, setWindows] = useState<DiscoveryWindowOption[]>([]);
  const [windowsBrandId, setWindowsBrandId] = useState("");
  const [windowsLoading, setWindowsLoading] = useState(false);
  const [windowsError, setWindowsError] = useState("");
  const [windowsRetry, setWindowsRetry] = useState(0);
  const [beforeId, setBeforeId] = useState("");
  const [afterId, setAfterId] = useState("");
  const [comparison, setComparison] = useState<DiscoveryWindowComparison | null>(null);
  const [comparisonBrandId, setComparisonBrandId] = useState("");
  const [comparisonError, setComparisonError] = useState("");
  const [comparisonLoading, setComparisonLoading] = useState(false);
  const compareController = useRef<AbortController | null>(null);
  const requestVersion = useRef(0);

  useEffect(() => {
    const controller = new AbortController();
    requestVersion.current += 1;
    compareController.current?.abort();
    setBeforeId("");
    setAfterId("");
    setComparison(null);
    setComparisonBrandId("");
    setComparisonError("");
    setComparisonLoading(false);
    setWindows([]);
    setWindowsBrandId("");
    setWindowsError("");
    if (!brandId) {
      setWindowsLoading(false);
      return () => controller.abort();
    }
    setWindowsLoading(true);
    api<DiscoveryWindowListResponse>(
      `/discovery/windows${query({ brand_id: brandId })}`,
      undefined,
      controller.signal,
    )
      .then((result) => {
        if (result.brand_id !== brandId) throw new Error("服务返回了其他品牌的窗口。");
        if (!Array.isArray(result.items)) throw new Error("服务返回的窗口列表格式无效。");
        setWindows(result.items);
        setWindowsBrandId(brandId);
      })
      .catch((error) => {
        if (!controller.signal.aborted) setWindowsError(message(error));
      })
      .finally(() => {
        if (!controller.signal.aborted) setWindowsLoading(false);
      });
    return () => controller.abort();
  }, [brandId, windowsRetry]);

  useEffect(() => () => compareController.current?.abort(), []);

  const windowsCurrent = windowsBrandId === brandId;
  const selectedBefore = windows.find((window) => window.id === beforeId);
  const selectedAfter = windows.find((window) => window.id === afterId);
  const canCompare = Boolean(
    brandId && selectedBefore && selectedAfter && beforeId !== afterId && !comparisonLoading,
  );

  function changeSelection(side: "before" | "after", value: string) {
    requestVersion.current += 1;
    compareController.current?.abort();
    setComparisonLoading(false);
    setComparison(null);
    setComparisonBrandId("");
    setComparisonError("");
    if (side === "before") setBeforeId(value);
    else setAfterId(value);
  }

  async function compareWindows() {
    if (!canCompare || !selectedBefore || !selectedAfter) return;
    const version = ++requestVersion.current;
    compareController.current?.abort();
    const controller = new AbortController();
    compareController.current = controller;
    setComparisonLoading(true);
    setComparisonError("");
    setComparison(null);
    setComparisonBrandId("");
    try {
      const result = await api<DiscoveryWindowComparison>(
        `/discovery/windows/compare${query({ before_window_id: beforeId, after_window_id: afterId })}`,
        undefined,
        controller.signal,
      );
      if (version !== requestVersion.current) return;
      if (result.brand_id && result.brand_id !== brandId) {
        throw new Error("比较结果品牌与当前选择不一致。");
      }
      setComparison(result);
      setComparisonBrandId(brandId);
    } catch (error) {
      if (!controller.signal.aborted && version === requestVersion.current) {
        setComparisonError(message(error));
      }
    } finally {
      if (version === requestVersion.current) setComparisonLoading(false);
    }
  }

  const currentComparison = comparisonBrandId === brandId ? comparison : null;
  const beforeWindowResult = currentComparison?.before;
  const afterWindowResult = currentComparison?.after;
  const selectedBrand = brands.find((brand) => brand.id === brandId);
  const noWindows = !windowsLoading && !windowsError && windowsCurrent && windows.length === 0;

  return (
    <Section title="完整队列前后比较" icon={<BarChart3 size={20} />} className="discovery-panel discovery-window-panel">
      <p className="discovery-intro">选择同一品牌的两个已关闭采样窗口，查看固定需求题集的描述性变化。</p>
      <p className="discovery-comparison-disclaimer">比较仅反映两个采样窗口的描述性差异，不能证明某项行动导致了变化。</p>
      {!brandId ? (
        <p className="muted">请先选择一个品牌。</p>
      ) : noWindows ? (
        <div className="overview-compact-empty">
          <h3>暂无已关闭窗口</h3>
          <p>需要同一品牌至少两个已关闭采样窗口，才能进行前后比较。</p>
        </div>
      ) : (
        <>
          <div className="discovery-window-selectors">
            {(["before", "after"] as const).map((side) => {
              const value = side === "before" ? beforeId : afterId;
              const otherValue = side === "before" ? afterId : beforeId;
              const title = side === "before" ? "前置窗口" : "后置窗口";
              return (
                <label className="discovery-window-field" key={side}>
                  <span>{title}</span>
                  <select
                    aria-label={title}
                    value={value}
                    disabled={windowsLoading || !windowsCurrent || Boolean(windowsError)}
                    onChange={(event) => changeSelection(side, event.target.value)}
                  >
                    <option value="">选择已关闭窗口</option>
                    {windowsCurrent && windows.map((window) => (
                      <option key={window.id} value={window.id} disabled={window.id === otherValue}>
                        {formatWindowDate(window.start_at)} — {formatWindowDate(window.end_at)} · 成功 {window.coverage.successful_slots}/{window.coverage.expected_slots} · {window.geo_core_version || "题集未知"}
                      </option>
                    ))}
                  </select>
                  {value && (side === "before" ? selectedBefore : selectedAfter) && (
                    <WindowCoverage window={(side === "before" ? selectedBefore : selectedAfter)!} />
                  )}
                </label>
              );
            })}
          </div>
          {windowsLoading && <Loading />}
          {windowsError && (
            <ErrorNotice retry={() => setWindowsRetry((value) => value + 1)}>{windowsError}</ErrorNotice>
          )}
          {windowsCurrent && windows.length > 0 && (
            <p className="muted small">品牌：{selectedBrand?.name || brandId}。覆盖不完整的窗口仍可选作诊断；服务端会判断它们是否满足比较条件。</p>
          )}
          {windowsCurrent && windows.length === 1 && (
            <p className="muted">还需完成另一个采样窗口，才能选择前后窗口进行比较。</p>
          )}
          <button className="button primary" disabled={!canCompare} onClick={compareWindows}>
            {comparisonLoading ? "正在比较…" : "比较两个窗口"}
          </button>
          {comparisonError && <p className="error-text" role="alert">{comparisonError}</p>}
          {currentComparison && (
            <div className="discovery-window-result" aria-live="polite">
              <div className={`discovery-status-pill status-${currentComparison.status}`}>
                {discoveryStatusLabel[currentComparison.status] || currentComparison.status}
              </div>
              {currentComparison.reason_codes.length > 0 && (
                <ul className="discovery-window-reasons">
                  {currentComparison.reason_codes.map((reason) => <li key={reason}>{discoveryReason(reason)}</li>)}
                </ul>
              )}
              {(beforeWindowResult || afterWindowResult) && (
                <div className="discovery-window-periods">
                  {beforeWindowResult && <p>前置窗口：{formatWindowDate(beforeWindowResult.start_at)} — {formatWindowDate(beforeWindowResult.end_at)}</p>}
                  {afterWindowResult && <p>后置窗口：{formatWindowDate(afterWindowResult.start_at)} — {formatWindowDate(afterWindowResult.end_at)}</p>}
                  {beforeWindowResult?.coverage_snapshot && <WindowCoverage window={{ ...selectedBefore!, coverage: beforeWindowResult.coverage_snapshot }} />}
                  {afterWindowResult?.coverage_snapshot && <WindowCoverage window={{ ...selectedAfter!, coverage: afterWindowResult.coverage_snapshot }} />}
                </div>
              )}
              {currentComparison.metrics && (
                <div className="table-wrap">
                  <table className="discovery-comparison-table">
                    <thead><tr><th>指标</th><th>前置</th><th>后置</th><th>差值</th></tr></thead>
                    <tbody>
                      {Object.entries(currentComparison.metrics).map(([name, metric]) => (
                        <ComparisonMetricRow key={name} name={name} metric={metric} />
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
              {currentComparison.independent_by_type && (
                <div className="discovery-type-breakdown">
                  <h3>题型独立统计</h3>
                  {Object.entries(currentComparison.independent_by_type).map(([type, stats]) => (
                    <div className="discovery-type-row" key={type}>
                      <strong>{comparisonTypeLabels[type] || type}</strong>
                      <span>前置 {stats.before.numerator}/{stats.before.denominator} · {percent(stats.before.rate)}</span>
                      <span>后置 {stats.after.numerator}/{stats.after.denominator} · {percent(stats.after.rate)}</span>
                    </div>
                  ))}
                </div>
              )}
              {(currentComparison.cohorts || []).some((cohort) => cohort.before?.pair_validation || cohort.after?.pair_validation) && (
                <details className="discovery-pair-diagnostics">
                  <summary>控制题配对诊断</summary>
                  {(currentComparison.cohorts || []).map((cohort) => (
                    <div key={cohort.cohort_id}>
                      <strong>采集队列 {cohort.cohort_id}</strong>
                      {(["before", "after"] as const).map((period) => {
                        const validation = cohort[period]?.pair_validation;
                        if (!validation) return null;
                        const validCount = typeof validation.valid_pair_count === "number" ? validation.valid_pair_count : 0;
                        const pairIssues = Array.isArray(validation.pair_issues) ? validation.pair_issues : [];
                        const memberIssues = Array.isArray(validation.member_issues) ? validation.member_issues : [];
                        return <p key={period}>{period === "before" ? "前置" : "后置"}：有效配对 {validCount}，配对问题 {pairIssues.length}，成员问题 {memberIssues.length}</p>;
                      })}
                    </div>
                  ))}
                </details>
              )}
            </div>
          )}
        </>
      )}
    </Section>
  );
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
  onSelectBrand,
  demo,
}: {
  brandId: string;
  brands: Brand[];
  refresh: number;
  navigate: (page: string) => void;
  onIssue: (id: string) => void;
  onIssueGroup: (ids: string[]) => void;
  onBatch: (id: string) => void;
  onMonitor: () => void;
  onSelectBrand: (brandId: string) => void;
  demo?: boolean;
}) {
  const { data, loading, error, retry } = useResource<OverviewData>(
    `/overview${query({ brand_id: brandId })}`,
    refresh,
  );
  const plans = useResource<ContentStrategyIdea[]>(
    `/content-strategy${query({ brand_id: brandId })}`,
    refresh,
  );
  const discoveryPanel = (
    <>
      {brandId ? (
        <BrandDiscoveryMetricsPanel brandId={brandId} refresh={refresh} demo={demo} />
      ) : (
        <BrandDiscoveryOverview brands={brands} refresh={refresh} onSelectBrand={onSelectBrand} />
      )}
      {brandId && <DiscoveryWindowComparisonPanel key={brandId} brandId={brandId} brands={brands} />}
    </>
  );
  if (loading) return <div className="overview-page">{discoveryPanel}<Loading /></div>;
  if (error) return <div className="overview-page">{discoveryPanel}<ErrorNotice retry={retry}>{error}</ErrorNotice></div>;
  if (!data) return <div className="overview-page">{discoveryPanel}</div>;
  const metric = data.metrics;
  const visiblePlans = plans.data?.filter((idea) => idea.review_state !== "rejected") || [];
  const hasWorkload = metric.pending_issues > 0 || metric.suggested_actions > 0 || metric.pending_retests > 0;
  const plansKnownEmpty = !plans.loading && !plans.error && plans.data !== null && visiblePlans.length === 0;
  const noPendingWork = data.issues.length === 0 && !hasWorkload && plansKnownEmpty;
  const rate = (v: number | null) =>
    v === null || v === undefined
      ? "—"
      : `${(v <= 1 ? v * 100 : v).toFixed(1)}%`;
  return (
    <div className="overview-page">
      <section className="hero panel overview-hero">
        <div className="eyebrow">品牌发现信号台</div>
        <h1>
          {brandId
            ? `${brands.find((b) => b.id === brandId)?.name || "品牌"} GEO 运营简报`
            : "品牌发现概览"}
        </h1>
        <p>{brandId ? "先看品牌在哪些需求中被发现，再核对样本和下一步行动。" : "先看各品牌的准备与采样状态，再选择品牌查看发现表现与证据。"}</p>
        {(hasWorkload || metric.valid_samples > 0 || data.recent_batches.length > 0) && <div className="hero-actions">
          <button className="button primary" onClick={onMonitor}><RefreshCw size={15} />开始新监测</button>
          {hasWorkload && <button className="button secondary" onClick={() => navigate(metric.suggested_actions || (!metric.pending_issues && metric.pending_retests) ? "tasks" : "issues")}>
            {metric.suggested_actions ? "审核待办任务" : metric.pending_issues ? "核对诊断问题" : "查看待复测任务"}<ArrowRight size={15} />
          </button>}
          {hasWorkload && <span className="next-action-hint">{metric.suggested_actions ? `${metric.suggested_actions} 项待人工审核` : metric.pending_issues ? `${metric.pending_issues} 类问题待核对` : `${metric.pending_retests} 项待复测`}</span>}
        </div>}

      </section>
      {discoveryPanel}
      {(data.issues.length > 0 || metric.pending_issues > 0) && <Section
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
      </Section>}
      {(plans.loading || plans.error || plans.data === null || visiblePlans.length > 0) && <Section
        title="今日运营计划"
        icon={<Lightbulb size={20} />}
        action={<More onClick={() => navigate("content")}>进入内容策略</More>}
      >
        {plans.loading ? <Loading /> : plans.error ? <ErrorNotice retry={plans.retry}>{plans.error}</ErrorNotice> : plans.data === null ? <ErrorNotice retry={plans.retry}>内容方案尚未返回，请重试。</ErrorNotice> : (
          <div className="today-plan-list">
            {visiblePlans.slice(0, 3).map((idea) => (
              <button className="today-plan-row" key={idea.id} onClick={() => navigate("content")}>
                <span className="today-plan-priority"><Badge value={idea.priority} /></span>
                <span className="today-plan-main"><strong>{idea.title}</strong><small>{idea.rationale}</small></span>
                <span className="today-plan-action">{idea.action_type.replaceAll("_", " ")}</span>
                <ArrowRight size={17} />
              </button>
            ))}
          </div>
        )}
      </Section>}
      {noPendingWork && <section className="overview-idle" aria-label="运营待办状态">
        <h2>暂无问题、方案或复测提醒</h2>
        <p>需要处理的新事项会在这里显示；其他任务进度可在任务管理查看。</p>
        <div className="overview-idle-actions">
          <More onClick={() => navigate("brands")}>完善品牌资料</More>
          <More onClick={() => navigate("tasks")}>查看任务管理</More>
          <More onClick={() => navigate("records")}>查看监测记录</More>
        </div>
      </section>}
      {hasWorkload && <section className="overview-workload" aria-label="其他运营待办">
        <h2>其他运营待办</h2>
        <div className="summary-grid overview-workload-grid">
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
          ].filter((m) => m.value > 0).map((m) => (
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
      </section>}
      <div className="overview-bottom">
        <details className="overview-history">
          <summary>历史监测趋势（旧口径）<span>{metric.valid_samples} 个有效历史样本</span></summary>
          <div className="overview-history-body">
          <p className="overview-legacy-note">仅供回看历史监测样本，不与上方固定需求题集指标直接比较。</p>
          <TrendChart trend={data.trend} brands={brands} note={data.trend_note} />
          <div className="sample-stats">
            <span>
              历史样本数 <b>{metric.valid_samples}</b>
            </span>
            <span>
              历史品牌提及率 <b>{rate(metric.mention_rate)}</b>
            </span>
            <span>
              历史自然发现率 <b>{rate(metric.natural_discovery_rate)}</b>
              <small>无品牌问题 {metric.unbranded_samples} 条</small>
            </span>
          </div>
          </div>
        </details>
        {data.recent_batches.length > 0 && <Section
          title="最近监测动态"
          icon={<Clock3 size={20} />}
          action={<More onClick={() => navigate("records")}>全部记录</More>}
        >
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
        </Section>}
      </div>
    </div>
  );
}
