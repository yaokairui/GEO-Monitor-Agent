import { useState } from "react";
import { ArrowRight, RefreshCw, Sparkles } from "lucide-react";
import { ApiError, api, message, query } from "./api";
import { useResource } from "./hooks";
import type {
  Brand,
  DiscoveryOpportunitiesResponse,
  DiscoveryOpportunity,
  UnitListResponse,
} from "./types";
import { Badge, BrandName, Empty, ErrorNotice, Loading, Section } from "./ui";

const actionLabels: Record<string, string> = {
  continue_observing: "继续观察并复测",
  update_article: "更新已有文章",
  optimize_faq: "完善常见问答",
  verify_credentials: "核验事实凭证",
  supplement_sources: "补充来源证据",
};

function evidenceLine(evidence: Record<string, unknown> = {}) {
  const numerator = evidence.numerator ?? evidence.mention_count;
  const denominator = evidence.denominator;
  if (typeof numerator === "number" && typeof denominator === "number") {
    return `有效样本 ${numerator} / ${denominator}`;
  }
  if (typeof evidence.verification_status === "string") {
    return `来源核验：${evidence.verification_status}`;
  }
  return "证据已关联原始监测记录";
}

function OpportunityCard({
  opportunity,
  units,
  brandId,
  onCreated,
  onStale,
  notify,
}: {
  opportunity: DiscoveryOpportunity;
  units: UnitListResponse["items"];
  brandId: string;
  onCreated: () => void;
  onStale: () => void;
  notify: (text: string) => void;
}) {
  const actions = opportunity.allowed_action_types || [];
  const [action, setAction] = useState(actions[0] || "");
  const [unitId, setUnitId] = useState("");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const scope = opportunity.scope || {};
  const availableUnits = units.filter(
    (unit) => !["completed", "archived"].includes(unit.status),
  );

  async function adopt() {
    if (!action || !opportunity.projection_digest) return;
    setSaving(true);
    setError("");
    try {
      await api(
        `/discovery/opportunities/${encodeURIComponent(opportunity.id)}/task${query({ brand_id: brandId })}`,
        {
          action_type: action,
          expected_projection_digest: opportunity.projection_digest,
          ...(unitId ? { optimization_unit_id: unitId } : {}),
        },
      );
      notify(
        unitId
          ? "已创建并关联优化单元的待审核任务"
          : "已创建待审核任务",
      );
      onCreated();
    } catch (cause) {
      if (cause instanceof ApiError && cause.status === 409) {
        setError("机会依据已更新，请刷新后重新确认。");
        onStale();
      } else {
        setError(message(cause));
      }
    } finally {
      setSaving(false);
    }
  }

  return (
    <article className="growth-opportunity">
      <div className="growth-opportunity-topline">
        <span className="growth-opportunity-kind">{opportunity.type}</span>
        {opportunity.priority && <Badge value={opportunity.priority} />}
      </div>
      <h3>{opportunity.title}</h3>
      <div className="growth-opportunity-evidence">
        <span>{evidenceLine(opportunity.evidence)}</span>
        {typeof scope.platform === "string" && <span>{scope.platform}</span>}
        {typeof scope.channel === "string" && <span>{scope.channel}</span>}
      </div>
      <div className="growth-opportunity-controls">
        <label className="inline-field">
          <span>行动类型</span>
          <select
            value={action}
            onChange={(event) => setAction(event.target.value)}
            disabled={!actions.length || saving}
          >
            {actions.length ? (
              actions.map((value) => (
                <option key={value} value={value}>
                  {actionLabels[value] || value}
                </option>
              ))
            ) : (
              <option value="">当前不可采纳</option>
            )}
          </select>
        </label>
        <label className="inline-field">
          <span>关联优化单元</span>
          <select
            value={unitId}
            onChange={(event) => setUnitId(event.target.value)}
            disabled={saving}
          >
            <option value="">稍后关联</option>
            {availableUnits.map((unit) => (
              <option key={unit.id} value={unit.id}>
                {unit.code} · {unit.title}
              </option>
            ))}
          </select>
        </label>
        <button
          className="button primary"
          type="button"
          onClick={adopt}
          disabled={!actions.length || saving}
        >
          {saving ? "创建中" : "创建任务"}
          {!saving && <ArrowRight size={15} />}
        </button>
      </div>
      {error && <p className="growth-opportunity-error" role="alert">{error}</p>}
    </article>
  );
}

export function GrowthOpportunities({
  brandId,
  brands,
  refresh,
  onRefresh,
  notify,
  onSelectBrand,
}: {
  brandId: string;
  brands: Brand[];
  refresh: number;
  onRefresh: () => void;
  notify: (text: string) => void;
  onSelectBrand: (brandId: string) => void;
}) {
  const opportunitiesPath = brandId
    ? `/discovery/opportunities${query({ brand_id: brandId })}`
    : "";
  const unitsPath = brandId
    ? `/optimization-units${query({ brand_id: brandId })}`
    : "";
  const opportunityResource = useResource<DiscoveryOpportunitiesResponse>(
    opportunitiesPath,
    refresh,
  );
  const unitResource = useResource<UnitListResponse>(unitsPath, refresh);
  const opportunities = [
    ...(opportunityResource.data?.opportunities || []),
    ...(opportunityResource.data?.competitor_analysis?.opportunities || []),
  ];
  const units = unitResource.data?.items || [];
  const loading = opportunityResource.loading || unitResource.loading;
  const error = opportunityResource.error || unitResource.error;
  const retry = () => {
    opportunityResource.retry();
    unitResource.retry();
  };

  return (
    <div className="page-content growth-opportunities-page">
      <Section
        title="增长机会"
        icon={<Sparkles size={20} />}
        action={
          brandId ? (
            <button className="text-button" onClick={retry}>
              <RefreshCw size={14} /> 刷新
            </button>
          ) : null
        }
      >
        {!brandId ? (
          <label className="inline-field growth-brand-picker">
            <span>品牌</span>
            <select
              value=""
              onChange={(event) => onSelectBrand(event.target.value)}
            >
              <option value="">选择品牌</option>
              {brands.map((brand) => (
                <option key={brand.id} value={brand.id}>{brand.name}</option>
              ))}
            </select>
          </label>
        ) : loading ? (
          <Loading />
        ) : error ? (
          <ErrorNotice retry={retry}>{error}</ErrorNotice>
        ) : !opportunities.length ? (
          <Empty title="当前没有可用机会">
            <BrandName id={brandId} brands={brands} />
          </Empty>
        ) : (
          <div className="growth-opportunity-list">
            {opportunities.map((opportunity) => (
              <OpportunityCard
                key={`${opportunity.type}:${opportunity.id}`}
                opportunity={opportunity}
                units={units}
                brandId={brandId}
                onCreated={() => {
                  onRefresh();
                  retry();
                }}
                onStale={retry}
                notify={notify}
              />
            ))}
          </div>
        )}
      </Section>
    </div>
  );
}
