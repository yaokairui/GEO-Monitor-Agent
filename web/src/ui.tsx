import { useEffect, useRef } from "react";
import type { ReactNode } from "react";
import { AlertCircle, ArrowRight, Inbox, X } from "lucide-react";
import { safeUrl } from "./api";
import type { Brand, Evidence } from "./types";
const labels: Record<string, string> = {
  candidate: "搜索候选",
  not_applicable: "不适用",
  not_synced: "未同步",
  answer: "原始回答",
  asset: "内容资产",
  verified_fact: "已核实品牌事实",
  resolved: "已解决",
  superseded: "已失效",
  competitor_diagnosis: "竞品对照诊断",
  no_action: "无需行动",
  create_article: "创作内容",
  update_article: "更新已有内容",
  improve_product: "补全产品资料",
  optimize_faq: "完善常见问答",
  optimize_website: "优化官网 SEO / GEO",
  supplement_sources: "核验或补充来源资料",
  verify_credentials: "核验主体与资质",
  continue_observing: "继续观察并复测",
  active: "已入库",
  archived: "已归档",
  published: "已发布",
  high: "高",
  medium: "中",
  low: "低",
  pending_review: "待审核",
  approved: "已批准",
  in_progress: "执行中",
  awaiting_acceptance: "待验收",
  awaiting_retest: "待复测",
  closed: "已闭环",
  deferred: "已暂缓",
  rejected: "已拒绝",
  blocked: "事实阻塞",
  pending: "待处理",
  open: "待处理",
  queued: "等待执行",
  running: "运行中",
  completed: "已完成",
  partial: "部分完成",
  failed: "失败",
  interrupted: "已中断",
  verified: "已核实",
  draft: "草稿",
  article: "文章",
  video: "视频",
  product: "产品",
  faq: "问答",
  web: "网页",
  api: "API",
  mixed: "混合",
  synced: "已同步",
  not_requested: "未请求同步",
  not_attempted: "尚未执行同步",
  success: "成功",
  skipped: "未同步",
  unknown: "未知",
  ownership_unknown: "归属未确认",
  owned: "自有信源",
  third_party: "第三方信源",
  confirmed_citation: "确认引用",
  citation: "引用链接",
  search_candidate: "搜索候选",
  body_link: "正文链接",
  unverified: "未经核实",
};
export const label = (value?: string) =>
  value ? labels[value] || value : "未知";
export const date = (value?: string) => {
  if (!value) return "尚未监测";
  const parsed = new Date(value);
  return Number.isNaN(parsed.getTime())
    ? value
    : parsed.toLocaleString("zh-CN", {
        month: "2-digit",
        day: "2-digit",
        hour: "2-digit",
        minute: "2-digit",
        hour12: false,
      });
};
export function Badge({ value }: { value?: string }) {
  return (
    <span className={`badge state-${value || "unknown"}`}>{label(value)}</span>
  );
}
export function BrandName({ id, brands }: { id: string; brands: Brand[] }) {
  const brand = brands.find((b) => b.id === id);
  return (
    <span className="brand-name">
      <i style={{ background: brand?.color || "var(--muted)" }} />
      {brand?.name || id}
    </span>
  );
}
export function Empty({
  title = "还没有监测数据",
  children,
  action,
}: {
  title?: string;
  children?: ReactNode;
  action?: ReactNode;
}) {
  return (
    <div className="empty">
      <Inbox size={28} />
      <h3>{title}</h3>
      <p>{children || "从右上角开始一次监测，真实结果会保存在这里。"}</p>
      {action}
    </div>
  );
}
export function ErrorNotice({
  children,
  retry,
}: {
  children: ReactNode;
  retry?: () => void;
}) {
  return (
    <div role="alert" className="notice error">
      <AlertCircle size={18} />
      <span>{children}</span>
      {retry && (
        <button className="text-button" onClick={retry}>
          重试
        </button>
      )}
    </div>
  );
}
export function Section({
  title,
  icon,
  action,
  children,
  className = "",
}: {
  title: string;
  icon?: ReactNode;
  action?: ReactNode;
  children: ReactNode;
  className?: string;
}) {
  return (
    <section className={`panel ${className}`}>
      <div className="section-heading">
        <h2>
          {icon}
          {title}
        </h2>
        {action}
      </div>
      {children}
    </section>
  );
}
export function More({
  children,
  onClick,
}: {
  children: ReactNode;
  onClick: () => void;
}) {
  return (
    <button className="text-button" onClick={onClick}>
      {children}
      <ArrowRight size={15} />
    </button>
  );
}
export function Modal({
  title,
  children,
  onClose,
  wide = false,
}: {
  title: string;
  children: ReactNode;
  onClose: () => void;
  wide?: boolean;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const dialog = ref.current;
    const previous = document.activeElement as HTMLElement | null;
    dialog?.showModal();
    document.body.style.overflow = "hidden";
    return () => {
      dialog?.close();
      document.body.style.overflow = "";
      previous?.focus();
    };
  }, []);
  return (
    <dialog
      ref={ref}
      className={wide ? "modal wide" : "modal"}
      aria-label={title}
      onCancel={(e) => {
        e.preventDefault();
        onClose();
      }}
      onClick={(e) => {
        if (e.target === ref.current) {
          const r = ref.current.getBoundingClientRect();
          if (
            e.clientX < r.left ||
            e.clientX > r.right ||
            e.clientY < r.top ||
            e.clientY > r.bottom
          )
            onClose();
        }
      }}
    >
      <div className="modal-heading">
        <h2>{title}</h2>
        <button className="icon-button" aria-label="关闭弹窗" onClick={onClose}>
          <X size={21} />
        </button>
      </div>
      {children}
    </dialog>
  );
}
export function EvidenceList({ items }: { items?: Evidence[] }) {
  return items?.length ? (
    <div className="evidence-list">
      {items.map((e, i) => (
        <article key={e.id || i} className="evidence">
          <div>
            <Badge value={e.kind || e.type} />
            {e.verification_status && <Badge value={e.verification_status} />}
            {e.url && <Badge value={e.source_ownership === "unknown" ? "ownership_unknown" : e.source_ownership || "ownership_unknown"} />}
          </div>
          <p>
            {safeUrl(e.url) ? (
              <a href={safeUrl(e.url)} target="_blank" rel="noreferrer">
                {e.title || e.url}
              </a>
            ) : (
              e.title ||
              (e.type === "answer"
                ? "监测回答片段"
                : e.claim || "未提供来源链接")
            )}
          </p>
          {e.quote && <blockquote>来源原文：{e.quote}</blockquote>}
          {e.url && e.source_ownership === "owned" && e.verification_status !== "verified" && <small className="muted">来源归属已确认；它是否支持本次回答仍待核对。</small>}
          {e.url && (!e.source_ownership || e.source_ownership === "unknown") && <small className="muted">尚未匹配到已登记的品牌内容；这不表示链接没有抓到或无法访问。</small>}
          {e.answer_quote && (
            <blockquote>回答引用片段：{e.answer_quote}</blockquote>
          )}
          {e.reported_claim && (
            <blockquote>回答标记：{e.reported_claim}</blockquote>
          )}
        </article>
      ))}
    </div>
  ) : (
    <p className="muted">没有可核实的来源记录。未提取来源不等于没有引用。</p>
  );
}
export function Loading() {
  return (
    <div aria-label="正在加载" role="status" className="loading">
      <div />
      <div />
      <div />
    </div>
  );
}
