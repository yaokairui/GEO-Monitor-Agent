import { ArrowRight, BarChart3 } from "lucide-react";
import { query } from "./api";
import { useResource } from "./hooks";
import type {
  Brand,
  DiscoveryDataQuality,
  DiscoveryMetricsResponse,
  DiscoveryStatus,
} from "./types";
import { BrandName, Empty, ErrorNotice, Loading, Section } from "./ui";

const statusLabels: Record<DiscoveryStatus, string> = {
  not_published: "尚未发布",
  not_comparable: "数据暂不可比较",
  insufficient_data: "有效样本不足",
  ready: "已有有效样本",
};

function DiscoveryPreparationStatus({
  title,
  status,
  quality,
}: {
  title: "固定题集" | "探索题";
  status: DiscoveryStatus;
  quality: DiscoveryDataQuality;
}) {
  let nextStep: string;
  switch (status) {
    case "not_published":
      nextStep =
        title === "固定题集"
          ? "查看固定题集准备步骤。"
          : "查看探索队列准备步骤。";
      break;
    case "not_comparable":
      nextStep = "核对样本排除原因与采集条件。";
      break;
    case "insufficient_data":
      nextStep = "查看采样准备，补充有效样本。";
      break;
    case "ready":
      nextStep = quality.comparable
        ? "查看发现表现与原始证据。"
        : "按队列查看发现表现，分别核对证据。";
      break;
  }

  return (
    <div className="discovery-brand-status">
      <div className="discovery-brand-status-heading">
        <strong>{title}</strong>
        <span className={`discovery-status-pill status-${status}`}>
          {statusLabels[status]}
        </span>
      </div>
      {status !== "not_published" && (
        <span className="discovery-brand-queue-count">
          有效队列 {quality.valid_cohort_count} / {quality.cohort_count}
        </span>
      )}
      <p className="discovery-brand-next">{nextStep}</p>
    </div>
  );
}

function BrandDiscoveryRow({
  brand,
  refresh,
  onSelectBrand,
}: {
  brand: Brand;
  refresh: number;
  onSelectBrand: (brandId: string) => void;
}) {
  const { data, loading, error, retry } = useResource<DiscoveryMetricsResponse>(
    `/discovery/metrics${query({ brand_id: brand.id })}`,
    refresh,
  );
  const responseError =
    error ||
    (!loading &&
      (!data
        ? "服务未返回品牌发现状态，请重试。"
        : data.brand_id !== brand.id
          ? "返回数据与当前品牌不一致，请重试。"
          : ""));

  return (
    <li className="discovery-brand-row">
      <div className="discovery-brand-name">
        <BrandName id={brand.id} brands={[brand]} />
      </div>
      {loading ? (
        <div
          className="discovery-brand-feedback"
          aria-label={`${brand.name}发现状态加载中`}
        >
          <Loading />
        </div>
      ) : responseError ? (
        <div className="discovery-brand-feedback">
          <ErrorNotice retry={retry}>{responseError}</ErrorNotice>
        </div>
      ) : data ? (
        <>
          <DiscoveryPreparationStatus
            title="固定题集"
            status={data.status}
            quality={data.data_quality}
          />
          <DiscoveryPreparationStatus
            title="探索题"
            status={data.exploration.status}
            quality={data.exploration.data_quality}
          />
        </>
      ) : null}
      <button
        className="button secondary"
        onClick={() => onSelectBrand(brand.id)}
        aria-label={`查看${brand.name}发现详情`}
      >
        查看品牌
        <ArrowRight size={15} />
      </button>
    </li>
  );
}

export function BrandDiscoveryOverview({
  brands,
  refresh,
  onSelectBrand,
}: {
  brands: Brand[];
  refresh: number;
  onSelectBrand: (brandId: string) => void;
}) {
  return (
    <Section
      title="各品牌发现状态"
      icon={<BarChart3 size={20} />}
      className="discovery-panel discovery-brand-overview"
    >
      <p className="discovery-intro">
        分别查看各品牌的题集准备与采样状态，进入品牌后核对发现表现。
      </p>
      {brands.length ? (
        <ul className="discovery-brand-list">
          {brands.map((brand) => (
            <BrandDiscoveryRow
              key={brand.id}
              brand={brand}
              refresh={refresh}
              onSelectBrand={onSelectBrand}
            />
          ))}
        </ul>
      ) : (
        <Empty title="尚无可查看的品牌">
          添加品牌资料后，这里会分别显示固定题集与探索题状态。
        </Empty>
      )}
    </Section>
  );
}
