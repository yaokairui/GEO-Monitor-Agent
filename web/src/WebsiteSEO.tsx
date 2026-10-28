import { useState } from "react";
import { ArrowRight, Globe2, Search, ShieldCheck } from "lucide-react";
import { api, message, query } from "./api";
import { useResource } from "./hooks";
import { Badge, Empty, ErrorNotice, Loading, Section } from "./ui";
import type { Brand } from "./types";

type Finding = { category: "seo" | "geo"; severity: string; title: string; url: string; recommendation: string };
type Page = { url: string; title: string; description: string; h1_count: number; structured_data: boolean; word_count: number };
type Scan = { id: string; brand_id: string; url: string; scores: { seo: number; geo: number }; findings: Finding[]; pages: Page[]; errors: string[]; pages_checked: number; sitemap_urls: number; created_at: string };

export function WebsiteSEO({ brandId, brands, onTask, notify }: { brandId: string; brands: Brand[]; onTask: (id: string) => void; notify: (text: string) => void }) {
  const [refresh, setRefresh] = useState(0);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [url, setUrl] = useState("");
  const [scan, setScan] = useState<Scan | null>(null);
  const rows = useResource<Scan[]>(`/website-seo/scans${query({ brand_id: brandId })}`, refresh);
  async function inspect(e: React.FormEvent) {
    e.preventDefault();
    if (busy) return;
    setBusy(true); setError(""); setScan(null);
    try {
      const result = await api<Scan>("/website-seo/scans", { brand_id: brandId || "hepu", url });
      setScan(result); setRefresh((v) => v + 1);
      notify(`官网检查完成：读取 ${result.pages_checked} 个页面`);
    } catch (e) { setError(message(e)); }
    finally { setBusy(false); }
  }
  async function createTask(finding_index: number) {
    if (!scan) return;
    try {
      const task = await api<{ id: string }>(`/website-seo/scans/${encodeURIComponent(scan.id)}/task`, { finding_index });
      notify("已加入任务管理，状态为待审核"); onTask(task.id);
    } catch (e) { setError(message(e)); }
  }
  const selected = brands.find((brand) => brand.id === brandId);
  return <div className="page-stack website-seo-page">
    <div className="page-heading"><div><span className="eyebrow"><Globe2 size={14} /> 官网优化 · 独立工作区</span><h1>官网 SEO / GEO 检查</h1><p>读取公开网页和 sitemap，检查页面结构与可引用信息。只生成建议，不会修改官网。</p></div></div>
    <Section title="导入官网并开始检查" icon={<Search size={18} />}>
      <form className="website-scan-form" onSubmit={inspect}>
        <label>官网网址<input type="text" inputMode="url" autoCapitalize="none" spellCheck={false} required value={url} onChange={(e) => setUrl(e.target.value)} placeholder="www.example.com" /></label>
        <button className="button primary" disabled={busy}>{busy ? "正在读取公开页面…" : "扫描站点"}<ArrowRight size={16} /></button>
      </form>
      <div className="website-url-help">直接输入主域名即可，未填写协议时默认使用 HTTPS。</div>
      <div className="website-readonly-note"><ShieldCheck size={16} />仅访问公网 HTTP(S) 页面；遵循同站点范围，最多检查 50 个页面、20 个站点地图，单次最多 30 秒和 10 MB。检查结果转成任务后仍须人工审核。</div>
      <div className="website-score-note">规则初筛参考：SEO 分看页面标题、摘要、规范链接和主标题；GEO 分看结构化数据是否有效及可见正文信息量。不代表搜索排名或 AI 引用结果。</div>
      {!brandId && <p className="field-help">未选择品牌时，扫描结果归入「{brands.find((b) => b.id === "hepu")?.name || "赫璞 HEPU"}」。可先从顶部选择品牌。</p>}
      {error && <ErrorNotice>{error}</ErrorNotice>}
    </Section>
    {scan && <>
      <Section title="本次检查" icon={<Globe2 size={18} />}>
        <div className="scan-summary"><div><span>官网</span><strong>{scan.url}</strong></div><div className="score-card"><span>SEO 基础项</span><strong>{scan.scores.seo}</strong></div><div className="score-card"><span>GEO 页面信号</span><strong>{scan.scores.geo}</strong></div><div className="scan-counts"><b>{scan.pages_checked}</b> 页面已读 · 站点地图发现 <b>{scan.sitemap_urls}</b> 个页面地址</div></div>
        {scan.errors.length > 0 && <div className="notice warning"><span>{scan.errors.slice(0, 3).join("；")}</span></div>}
        <div className="finding-list">{scan.findings.length ? scan.findings.map((finding, index) => <article className="finding-card" key={`${finding.url}-${finding.title}`}><div className="finding-top"><span className={`finding-kind ${finding.category}`}>{finding.category.toUpperCase()}</span><Badge value={finding.severity} /><h3>{finding.title}</h3></div><p>{finding.recommendation}</p><a href={finding.url} target="_blank" rel="noreferrer">{finding.url}</a><button className="button secondary" onClick={() => void createTask(index)}>转为待审核任务</button></article>) : <p className="muted">本轮未发现已实现规则覆盖的问题。</p>}</div>
      </Section>
      <Section title="页面明细"><div className="table-wrap"><table><thead><tr><th>页面</th><th>标题</th><th>描述</th><th>H1</th><th>有效结构化数据</th><th>正文汉字 / 英文词数</th></tr></thead><tbody>{scan.pages.map((page) => <tr key={page.url}><td><a href={page.url} target="_blank" rel="noreferrer">{new URL(page.url).pathname || "/"}</a></td><td>{page.title || "缺失"}</td><td>{page.description || "缺失"}</td><td>{page.h1_count}</td><td>{page.structured_data ? "有" : "无"}</td><td>{page.word_count}</td></tr>)}</tbody></table></div></Section>
    </>}
    <Section title="历史扫描" icon={<Globe2 size={18} />}>
      {rows.loading ? <Loading /> : rows.error ? <ErrorNotice retry={rows.retry}>{rows.error}</ErrorNotice> : !rows.data?.length ? <Empty title="还没有官网扫描" /> : <div className="scan-history">{rows.data.map((item) => <button key={item.id} onClick={() => setScan(item)}><span><strong>{item.url}</strong><small>{selected?.name || brands.find((b) => b.id === item.brand_id)?.name || item.brand_id} · {new Date(item.created_at).toLocaleString("zh-CN")}</small></span><span>SEO {item.scores.seo} · GEO {item.scores.geo}</span></button>)}</div>}
    </Section>
  </div>;
}
