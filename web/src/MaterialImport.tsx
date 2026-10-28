import { useRef, useState } from "react";
import { Check, FolderOpen, Globe, Sparkles, X } from "lucide-react";
import { api, message, query, safeUrl } from "./api";
import { useResource } from "./hooks";
import { date, Empty, ErrorNotice, Loading, Modal, Section } from "./ui";
import type { Brand } from "./types";
import type { MaterialBatch, MaterialCandidate, MaterialLocation, MaterialModelConfig, MaterialSegment } from "./materialImportTypes";

function locationLabel(location?: MaterialLocation) {
  if (!location) return "";
  return [location.page_start ? `第 ${location.page_start}–${location.page_end || location.page_start} 页` : "", location.line_start ? `第 ${location.line_start}–${location.line_end || location.line_start} 行` : "", location.url || ""].filter(Boolean).join(" · ");
}
function segmentsOf(batch: MaterialBatch): MaterialSegment[] {
  return batch.files.filter((file) => file.text && ["parsed", "duplicate"].includes(file.status)).flatMap((file) => file.segments || [{ id: file.id, path: file.path, text: file.text || "", location: file.location }]);
}

function readBase64(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result).split(",")[1] || "");
    reader.onerror = () => reject(new Error(`无法读取 ${file.name}，请检查文件权限。`));
    reader.onabort = () => reject(new Error(`读取 ${file.name} 已取消。`));
    reader.readAsDataURL(file);
  });
}
const stateLabels: Record<string, string> = { pending: "待审核", accepted: "已接受", rejected: "已拒绝", parsed: "已解析", skipped: "已跳过", failed: "失败", error: "读取失败", completed: "已完成", partial: "部分完成", not_requested: "未请求", ready: "可用", running: "分析中", disabled: "未启用", credentials_missing: "缺少模型凭据", provider_missing: "未选择模型提供方", input_rejected: "超出分析范围", invalid_output: "结果未通过校验", needs_brand_confirmation: "品牌归属待确认", duplicate: "重复 · 已保留原记录" };
const stateLabel = (status: string) => stateLabels[status] || status;
export function MaterialImport({ demo, brandId, brands, refresh, onRefresh }: {
  demo: boolean; brandId: string; brands: Brand[]; refresh: number; onRefresh: () => void;
}) {
  const [mode, setMode] = useState<"website" | "local" | null>(null);
  const [selectedBrand, setSelectedBrand] = useState(brandId || brands[0]?.id || "");
  const [url, setUrl] = useState("");
  const [files, setFiles] = useState<File[]>([]);
  const [batch, setBatch] = useState<MaterialBatch | null>(null);
  const [selected, setSelected] = useState<string[]>([]);
  const [selectedSources, setSelectedSources] = useState<string[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [confirmUpdates, setConfirmUpdates] = useState(false);
  const [confirmAI, setConfirmAI] = useState(false);
  const [localRefresh, setLocalRefresh] = useState(0);
  const directoryRef = useRef<HTMLInputElement>(null);
  const history = useResource<MaterialBatch[]>(`/material-imports${query({ brand_id: brandId })}`, refresh + localRefresh);
  const modelConfig = useResource<MaterialModelConfig>("/material-imports/model-config", refresh);
  const segments = batch ? segmentsOf(batch) : [];
  const inputChars = segments.filter((item) => selectedSources.includes(item.id)).reduce((sum, item) => sum + item.text.length, 0);
  const oversized = selectedSources.length > 10 || inputChars > 24000;
  function receive(result: MaterialBatch) {
    setBatch(result); setSelected([]); setConfirmUpdates(false); setConfirmAI(false);
    let size = 0;
    setSelectedSources(segmentsOf(result).filter((segment, index) => { size += segment.text.length; return index < 10 && size <= 24000; }).map((segment) => segment.id));
    setLocalRefresh((value) => value + 1);
  }
  function open(value: "website" | "local") {
    setMode(value); setBatch(null); setError(""); setFiles([]); setUrl("");
    setSelectedBrand(brandId || brands[0]?.id || "");
  }
  async function submit(event: React.FormEvent) {
    event.preventDefault(); if (busy || demo) return;
    setBusy(true); setError("");
    try {
      if (!selectedBrand) throw new Error("请先选择资料所属品牌。");
      if (mode === "website") {
        receive(await api<MaterialBatch>("/material-imports/website", { brand_id: selectedBrand, url: url.trim() }));
      } else {
        if (!files.length) throw new Error("请先选择资料文件夹。");
        // Limits are enforced again by the backend; read only explicitly selected files.
        if (files.length > 100) throw new Error("每批最多 100 个文件，请分批选择。");
        if (files.some((file) => file.size > 10 * 1024 * 1024)) throw new Error("单个文件不能超过 10 MB，请缩小资料后重试。");
        if (files.reduce((total, file) => total + file.size, 0) > 25 * 1024 * 1024) throw new Error("整批文件不能超过 25 MB，请分批导入。");
        const payload = [];
        for (const file of files) payload.push({ path: file.webkitRelativePath || file.name, content_base64: await readBase64(file) });
        receive(await api<MaterialBatch>("/material-imports/local", { brand_id: selectedBrand, files: payload }));
      }
    } catch (reason) { setError(message(reason)); } finally { setBusy(false); }
  }
  async function load(id: string) {
    setBusy(true); setError("");
    try { const result = await api<MaterialBatch>(`/material-imports/${encodeURIComponent(id)}`); receive(result); setMode(result.source === "website" ? "website" : "local"); }
    catch (reason) { setError(message(reason)); } finally { setBusy(false); }
  }
  const candidates = batch ? [...batch.asset_candidates.map((value) => ({ value, type: "asset" })), ...batch.fact_candidates.map((value) => ({ value, type: "fact" }))] : [];
  const pending = candidates.filter(({ value }) => value.status === "pending");
  async function review(decision: "accept" | "reject") {
    if (!batch || busy || !selected.length || demo) return;
    setBusy(true); setError("");
    try {
      receive(await api<MaterialBatch>(`/material-imports/${encodeURIComponent(batch.id)}/review`, {
        asset_ids: candidates.filter(({ value, type }) => type === "asset" && selected.includes(value.id)).map(({ value }) => value.id),
        fact_ids: candidates.filter(({ value, type }) => type === "fact" && selected.includes(value.id)).map(({ value }) => value.id),
        decision, confirm_updates: confirmUpdates,
      }));
      onRefresh();
    } catch (reason) { setError(message(reason)); } finally { setBusy(false); }
  }
  async function analyze() {
    if (!batch || !selectedSources.length || busy || demo) return;
    setBusy(true); setError("");
    try { receive(await api<MaterialBatch>(`/material-imports/${encodeURIComponent(batch.id)}/analyze`, { confirm: true, source_ids: selectedSources })); }
    catch (reason) { setError(message(reason)); } finally { setBusy(false); }
  }
  function candidateDetails(candidate: MaterialCandidate) {
    return <>
      <p className="muted small">来源：{candidate.source_path || candidate.url || "请查看本批次来源"}{locationLabel(candidate.location) ? ` · ${locationLabel(candidate.location)}` : ""}</p>
      {candidate.classification === "needs_confirmation" && candidate.status === "pending" && <p className="notice info">资料类型待确认：只有确认它是文章或稿件时才按内容入库；企业资料可拒绝此内容候选，改用事实提取。</p>}
      {safeUrl(candidate.url) && <a href={safeUrl(candidate.url)} target="_blank" rel="noreferrer">查看公开页面</a>}
      {candidate.source_excerpt && <blockquote className="material-excerpt">{candidate.source_excerpt}</blockquote>}
      {candidate.existing_asset_id && <div className="notice warning">已有内容：{candidate.existing_asset_id}。接受更新需要下方单独确认；不会直接覆盖。</div>}
      {candidate.previous_body && <details><summary>查看原有正文</summary><p className="asset-body">{candidate.previous_body}</p></details>}
      {candidate.body && <details><summary>查看本次正文</summary><p className="asset-body">{candidate.body}</p></details>}
    </>;
  }
  return <>
    <Section title="批量导入品牌资料" icon={<FolderOpen size={20} />} action={<div className="button-row">
      <button className="button primary compact" disabled={demo || busy} onClick={() => open("website")}><Globe size={15} />导入官网内容</button>
      <button className="button secondary compact" disabled={demo || busy} onClick={() => open("local")}><FolderOpen size={15} />导入本地资料</button>
    </div>}>
      <p className="muted small">官网自动发现公开页面；本地资料只读取你选择的文件夹。先预览和去重，确认后才加入内容索引与待核实事实。</p>
      {error && !mode && <ErrorNotice>{error}</ErrorNotice>}
      <details className="asset-details"><summary>查看导入历史{history.data?.length ? `（${history.data.length} 批）` : ""}</summary>
        {history.loading ? <Loading /> : history.error ? <ErrorNotice retry={history.retry}>{history.error}</ErrorNotice> : history.data?.length ? <div className="material-history">{history.data.map((item) => <button className="button secondary" key={item.id} disabled={busy} onClick={() => void load(item.id)}>{item.source === "website" ? "官网内容" : "本地资料"} · {brands.find((brand) => brand.id === item.brand_id)?.name || item.brand_id} · {date(item.created_at || "")} · {stateLabel(item.status)}</button>)}</div> : <p className="muted small">暂无导入记录。</p>}
      </details>
    </Section>
    {mode && <Modal wide title={mode === "website" ? "导入官网内容" : "导入本地资料"} onClose={() => { if (!busy) { setMode(null); setError(""); } }}>
      {!batch ? <form className="detail-form" onSubmit={submit}>
        <label>所属品牌<select required value={selectedBrand} onChange={(event) => setSelectedBrand(event.target.value)}>{brands.map((brand) => <option key={brand.id} value={brand.id}>{brand.name}</option>)}</select></label>
        {mode === "website" ? <><label>官网网址<input required value={url} onChange={(event) => setUrl(event.target.value)} placeholder="例如 example.com，无需填写 https://" /></label><p className="muted small">读取公开网页和站点地图，只检查同源页面。扫描完成后逐页预览，由你选择入库；不会修改官网或调用模型。</p></> : <>
          <label>选择品牌资料文件夹<input ref={directoryRef} type="file" multiple {...{ webkitdirectory: "", directory: "" }} onChange={(event) => setFiles(Array.from(event.target.files || []))} /></label>
          <p className="muted small">包含所选文件夹的子文件。支持 MD、TXT、PDF、Word（DOCX）；扫描版 PDF、旧版 DOC、图片及其他格式会列出跳过原因。单文件最多 10 MB、整批 25 MB、100 个文件。浏览器如不支持目录选择，请使用 Chrome 或 Edge。</p>
          {!!files.length && <details className="asset-details"><summary>已选择 {files.length} 个文件 · {(files.reduce((total, file) => total + file.size, 0) / 1024 / 1024).toFixed(1)} MB</summary><ul>{files.map((file, index) => <li key={`${file.name}-${index}`}>{file.webkitRelativePath || file.name}</li>)}</ul></details>}
          <p className="notice info">本次先在本机解析，原文件保持不变。AI 提取是之后单独确认的操作。</p>
        </>}
        {error && <ErrorNotice>{error}</ErrorNotice>}
        <div className="modal-footer"><button type="button" className="button secondary" disabled={busy} onClick={() => setMode(null)}>取消</button><button className="button primary" disabled={busy || demo}>{busy ? "正在解析，请稍候…" : "解析并预览"}</button></div>
      </form> : <div className="material-review">
        <p>{brands.find((brand) => brand.id === batch.brand_id)?.name || batch.brand_id} · {stateLabel(batch.status)} · {batch.files.length} 项来源 · {batch.asset_candidates.length} 个内容候选 · {batch.fact_candidates.length} 个事实候选</p>
        <p className="muted small">文章不会因文件存在被认定为已发布；接受的事实仍是草稿，需另外核实后才能作为已核验依据。</p>
        {batch.errors?.length > 0 && <details className="notice warning" open><summary>有 {batch.errors.length} 项异常或跳过</summary><ul>{batch.errors.map((item, index) => <li key={index}>{item}</li>)}</ul></details>}
        <details className="asset-details"><summary>查看来源文件及解析结果，选择 AI 分析段落</summary><div className="candidate-list">{batch.files.map((file) => <details className="fact-candidate" key={file.id}><summary>{file.path} · {stateLabel(file.status)}</summary>{file.error && <p className="notice warning">{file.error}</p>}<p>{locationLabel(file.location)}</p>{file.text && <><details><summary>查看完整解析正文</summary><p className="asset-body material-source-body">{file.text}</p></details>{["parsed", "duplicate"].includes(file.status) && (file.segments || [{ id: file.id, path: file.path, text: file.text, location: file.location }]).map((segment, index) => <label key={segment.id} className="material-choice"><input type="checkbox" disabled={busy} checked={selectedSources.includes(segment.id)} onChange={(event) => setSelectedSources((ids) => event.target.checked ? [...ids, segment.id] : ids.filter((id) => id !== segment.id))} />段落 {index + 1} · {locationLabel(segment.location)} · {segment.text.length.toLocaleString()} 字符</label>)}</>}</details>)}</div></details>
        {batch.source !== "website" && <div className="material-ai"><button className="button secondary" disabled={busy || demo || !selectedSources.length || oversized || modelConfig.data?.status !== "ready"} onClick={() => setConfirmAI((value) => !value)}><Sparkles size={16} />使用已配置模型提取事实</button>
          <p className="muted small">已选 {selectedSources.length} 段、{inputChars.toLocaleString()} 字符；每次最多 10 段、24,000 字符，只发送一次请求。可展开来源调整段落。</p>
          {oversized && <p className="notice warning">所选资料超过单次分析上限，请减少段落。</p>}
          {modelConfig.error ? <ErrorNotice retry={modelConfig.retry}>{modelConfig.error}</ErrorNotice> : <p className="muted small">当前模型：{modelConfig.data?.model || "尚未配置"} · {stateLabel(modelConfig.data?.status || "加载中")}</p>}
          {confirmAI && <div className="notice warning material-ai-confirm"><p>将把选中的 {selectedSources.length} 段资料正文发送给 {modelConfig.data?.provider} / {modelConfig.data?.model}。这可能产生费用；结果仍需审核。</p><p>输入约 {inputChars.toLocaleString()} 字符；输出最多 3,000 Token。{modelConfig.data?.input_usd_per_1m_tokens == null || modelConfig.data?.output_usd_per_1m_tokens == null ? "本机未配置单价，无法预估金额，以提供方账单为准。" : `按已配置单价估算，本次粗略估算约 $${(((inputChars + 5000) * modelConfig.data.input_usd_per_1m_tokens + 3000 * modelConfig.data.output_usd_per_1m_tokens) / 1000000).toFixed(4)}；实际以返回用量为准。`}</p><div className="button-row"><button className="button primary compact" disabled={busy || oversized} onClick={() => void analyze()}>确认发送并提取</button><button className="button secondary compact" onClick={() => setConfirmAI(false)}>暂不使用</button></div></div>}
          {batch.analysis && <p role="status" className="field-help">AI：{stateLabel(batch.analysis.status || "未调用")} · {batch.analysis.model || "—"} · 输入 Token {batch.analysis.input_tokens ?? "—"} / 输出 Token {batch.analysis.output_tokens ?? "—"} · 费用 {batch.analysis.cost_usd == null ? "未提供" : `$${batch.analysis.cost_usd}`}{batch.analysis.error ? ` · ${batch.analysis.error}` : ""}</p>}
        </div>}
        {candidates.length ? <><div className="material-toolbar"><label className="material-choice"><input type="checkbox" checked={pending.length > 0 && pending.every(({ value }) => selected.includes(value.id))} disabled={busy || !pending.length} onChange={(event) => setSelected(event.target.checked ? pending.map(({ value }) => value.id) : [])} />选择全部待审核项</label><span className="muted small">已选择 {selected.length} 项</span></div>
          <div className="candidate-list">{candidates.map(({ value, type }) => <div className="fact-candidate" key={`${type}-${value.id}`}><div className="material-candidate-heading"><input aria-label={`选择${value.title || value.claim || value.id}`} type="checkbox" checked={selected.includes(value.id)} disabled={busy || value.status !== "pending"} onChange={(event) => setSelected((ids) => event.target.checked ? [...ids, value.id] : ids.filter((id) => id !== value.id))} /><details><summary><span className="muted small">{type === "asset" ? "内容" : "事实"} · {stateLabel(value.status)}{value.existing_asset_id ? " · 已有内容变化" : ""}</span><strong>{value.title || value.claim || value.subject || "待确认资料"}</strong></summary>{candidateDetails(value)}</details></div></div>)}</div>
          {candidates.some(({ value }) => selected.includes(value.id) && value.existing_asset_id) && <label className="material-choice notice warning"><input type="checkbox" checked={confirmUpdates} onChange={(event) => setConfirmUpdates(event.target.checked)} />我已查看变化，确认更新所选已有内容</label>}
        </> : <Empty title="没有可直接入库的候选">请查看逐项解析说明；本地资料可选择正文后主动使用 AI 提取事实。</Empty>}
        {error && <ErrorNotice>{error}</ErrorNotice>}
        <div className="modal-footer"><button className="button secondary" disabled={busy} onClick={() => setMode(null)}>关闭</button><button className="button secondary" disabled={busy || !selected.length} onClick={() => void review("reject")}><X size={15} />拒绝所选</button><button className="button primary" disabled={busy || !selected.length} onClick={() => void review("accept")}><Check size={15} />{busy ? "处理中…" : "确认所选入库"}</button></div>
      </div>}
    </Modal>}
  </>;
}
