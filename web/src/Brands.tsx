import { useState } from "react";
import { BookOpen, Check, FileCheck2, FolderOpen, Pencil, Plus, RefreshCw, X } from "lucide-react";
import { api, message, query, safeUrl } from "./api";
import { useResource } from "./hooks";
import { HistoryImport } from "./HistoryImport";
import { MaterialImport } from "./MaterialImport";
import {
  Badge,
  BrandName,
  Empty,
  ErrorNotice,
  Loading,
  label,
  Modal,
  Section,
} from "./ui";
import type { Asset, Brand, Fact, FactCandidate } from "./types";
type Editor =
  { kind: "facts"; value?: Fact } | { kind: "assets"; value?: Asset };
function BrandEditor({
  editor,
  brands,
  brandId,
  onClose,
  onSaved,
}: {
  editor: Editor;
  brands: Brand[];
  brandId: string;
  onClose: () => void;
  onSaved: () => void;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const value = editor.value;
  const isFact = editor.kind === "facts";
  async function save(e: React.FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (busy) return;
    const form = new FormData(e.currentTarget);
    const payload: Record<string, unknown> = Object.fromEntries(
      [...form.entries()].map(([k, v]) => [k, String(v)]),
    );
    if (isFact && !String(payload.source_url || "").trim() && !String(payload.source_note || "").trim()) {
      setError("请填写来源链接或来源说明，方便之后核实。");
      return;
    }
    if (editor.kind === "assets") {
      if (!String(payload.url || "").trim() && !String(payload.body || "").trim()) {
        setError("请填写内容链接或正文，方便核对内容覆盖情况。");
        return;
      }
      for (const key of ["user_questions", "key_information", "reviewed_fact_ids"]) {
        payload[key] = String(payload[key] || "").split("\n").map((item) => item.trim()).filter(Boolean);
      }
      try {
        const publications = String(payload.publications || "[]").trim();
        payload.publications = publications ? JSON.parse(publications) : [];
      } catch {
        setError("发布记录须为有效 JSON 数组。");
        return;
      }
      payload.geo_citable = payload.geo_citable === "" ? null : payload.geo_citable === "true";
    }
    setBusy(true);
    setError("");
    try {
      await api(
        `/${editor.kind}${value ? `/${encodeURIComponent(value.id)}/update` : ""}`,
        payload,
      );
      onSaved();
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(false);
    }
  }
  return (
    <Modal
      title={`${value ? "编辑" : "新增"}${isFact ? "品牌事实" : "内容索引"}`}
      onClose={() => {
        if (!busy) onClose();
      }}
    >
      <form className="detail-form" onSubmit={save}>
        <label>
          所属品牌
          <select
            name="brand_id"
            required
            defaultValue={value?.brand_id || brandId || brands[0]?.id}
            disabled={!!value}
          >
            {brands.map((b) => (
              <option value={b.id} key={b.id}>
                {b.name}
              </option>
            ))}
          </select>
          {value && (
            <input type="hidden" name="brand_id" value={value.brand_id} />
          )}
        </label>
        {isFact ? (
          <>
            <label>
              事实陈述
              <textarea
                required
                name="claim"
                defaultValue={(value as Fact)?.claim || ""}
                placeholder="准确描述可核实事实，不跨品牌借用主体或资质"
              />
            </label>
            <label>
              来源链接
              <input
                type="url"
                name="source_url"
                defaultValue={(value as Fact)?.source_url || ""}
                placeholder="https://"
              />
            </label>
            <label>
              来源说明
              <textarea
                name="source_note"
                defaultValue={(value as Fact)?.source_note || ""}
                placeholder="文档名称、证据位置、核验方法"
              />
            </label>
            <details className="editor-advanced"><summary>更多信息：主体、核验状态与有效期</summary>
            <label>
              事实主体
              <input
                name="subject"
                defaultValue={(value as Fact)?.subject || ""}
                placeholder="例如：公司、产品或具体资质主体"
              />
            </label>
            <div className="two-col">
              <label>
                事实状态
                <select name="status" defaultValue={value?.status || "draft"}>
                  <option value="draft">草稿 · 待核实</option>
                  <option value="verified">已核实</option>
                </select>
              </label>
              <label>
                有效期截止
                <input
                  type="date"
                  name="valid_until"
                  defaultValue={
                    (value as Fact)?.valid_until?.slice(0, 10) || ""
                  }
                />
              </label>
            </div>
            </details>
            {value && (
              <div className="notice warning">
                修改事实会使依赖该事实的已批准内容任务重新进入事实阻塞，并要求重新审核。
              </div>
            )}
          </>
        ) : (
          <>
            <label>
              内容标题
              <input
                required
                name="title"
                defaultValue={(value as Asset)?.title || ""}
              />
            </label>
            <label>
              内容链接
              <input
                type="url"
                name="url"
                defaultValue={(value as Asset)?.url || ""}
                placeholder="https://"
              />
            </label>
            <label>
              内容摘要或正文
              <textarea
                name="body"
                className="large-textarea"
                defaultValue={(value as Asset)?.body || ""}
                placeholder="用于核对已有内容覆盖情况"
              />
            </label>
            <details className="editor-advanced"><summary>更多信息：主题、版本、来源归属与发布记录</summary>
            <label>
              来源归属
              <select name="source_ownership" defaultValue={(value as Asset)?.source_ownership || "unknown"}>
                <option value="unknown">待确认</option>
                <option value="owned">本品牌自有信源</option>
                <option value="third_party">第三方信源</option>
              </select>
              <span className="field-help">仅登记这条内容链接；不会把整个平台的其他内容都算作本品牌信源。</span>
            </label>
            <div className="two-col">
              <label>
                主题
                <input name="topic" defaultValue={(value as Asset)?.topic || ""} placeholder="文章主要回答的主题" />
              </label>
              <label>
                内容版本
                <input name="content_version" defaultValue={(value as Asset)?.content_version || ""} placeholder="例如 v2 或 2026-10 修订" />
              </label>
            </div>
            <label>
              版本组
              <input name="version_group" defaultValue={(value as Asset)?.version_group || ""} placeholder="同一主题的文章版本使用相同标识" />
            </label>
            <div className="two-col">
              <label>
                覆盖的用户问题（每行一项）
                <textarea name="user_questions" defaultValue={(value as Asset)?.user_questions?.join("\n") || ""} />
              </label>
              <label>
                核心信息（每行一项）
                <textarea name="key_information" defaultValue={(value as Asset)?.key_information?.join("\n") || ""} />
              </label>
            </div>
            <div className="two-col">
              <label>
                已核实资料 ID（每行一项）
                <textarea name="reviewed_fact_ids" defaultValue={(value as Asset)?.reviewed_fact_ids?.join("\n") || ""} />
              </label>
              <label>
                是否适合作为 GEO 引用
                <select name="geo_citable" defaultValue={(value as Asset)?.geo_citable == null ? "" : String((value as Asset).geo_citable)}>
                  <option value="">待核实</option><option value="true">是</option><option value="false">否</option>
                </select>
              </label>
            </div>
            <label>
              多平台发布记录（JSON 数组）
              <textarea className="large-textarea" name="publications" defaultValue={JSON.stringify((value as Asset)?.publications || [], null, 2)} placeholder={'[{"platform":"官网","url":"https://...","published_at":"2026-10-01","status":"published"}]'} />
            </label>
            <div className="two-col">
              <label>
                内容类型
                <select
                  name="kind"
                  defaultValue={(value as Asset)?.kind || "article"}
                >
                  <option value="article">文章</option>
                  <option value="video">视频</option>
                  <option value="product">产品资料</option>
                  <option value="faq">常见问答</option>
                </select>
              </label>
              <label>
                内容状态
                <select name="status" defaultValue={value?.status || "draft"}>
                  <option value="draft">草稿</option>
                  <option value="active">已入库</option>
                  <option value="archived">已归档</option>
                </select>
              </label>
            </div>            </details>
          </>
        )}
        {error && <ErrorNotice>{error}</ErrorNotice>}
        <div className="modal-footer">
          <button
            type="button"
            disabled={busy}
            className="button secondary"
            onClick={onClose}
          >
            取消
          </button>
          <button type="submit" disabled={busy} className="button primary">
            {busy ? "正在保存…" : "保存"}
          </button>
        </div>
      </form>
    </Modal>
  );
}

function AssetTable({ assets, brands, onEdit }: { assets: Asset[]; brands: Brand[]; onEdit: (asset: Asset) => void }) {
  return <div className="table-wrap"><table>
    <thead><tr><th>品牌</th><th>内容标题 / 摘要</th><th>类型</th><th>状态</th><th>操作</th></tr></thead>
    <tbody>{assets.map((a) => <tr key={a.id}>
      <td><BrandName id={a.brand_id} brands={brands} /></td>
      <td className="issue-title">
        {safeUrl(a.url) ? <a href={safeUrl(a.url)} target="_blank" rel="noreferrer">{a.title}</a> : a.title}
        {a.topic && <span className="subline">主题：{a.topic}</span>}
        {a.body || a.publications?.length ? <details className="asset-details">
          <summary>查看正文及发布信息</summary>
          {a.body && <p className="asset-body">{a.body}</p>}
          {a.publications?.length ? <div className="asset-publications"><strong>发布记录</strong>{a.publications.map((p, index) => <p key={`${p.id || p.platform}-${index}`}>{p.platform || "未知平台"} · {label(p.status)} · {p.published_at || "无发布日期"}{p.url ? <> · <a href={safeUrl(p.url)} target="_blank" rel="noreferrer">打开链接</a></> : null}</p>)}</div> : null}
        </details> : null}
      </td>
      <td><Badge value={a.kind} />{a.source_ownership && a.source_ownership !== "unknown" && <Badge value={a.source_ownership} />}</td>
      <td><Badge value={a.status} /></td>
      <td><button className="text-button" onClick={() => onEdit(a)}><Pencil size={14} />编辑</button></td>
    </tr>)}</tbody>
  </table></div>;
}

export function Brands({
  demo = false,
  brandId,
  brands,
  refresh,
  onRefresh,
  notify,
}: {
  demo?: boolean;
  brandId: string;
  brands: Brand[];
  refresh: number;
  onRefresh: () => void;
  notify: (text: string) => void;
}) {
  const [editor, setEditor] = useState<Editor | null>(null);
  const [localRefresh, setLocalRefresh] = useState(0);
  const [scanning, setScanning] = useState(false);
  const [scanMessage, setScanMessage] = useState("");
  const [candidateListOpen, setCandidateListOpen] = useState(false);
  const factsWithLocalRefresh = useResource<Fact[]>(`/facts${query({ brand_id: brandId })}`, refresh + localRefresh);
  const assetsWithLocalRefresh = useResource<Asset[]>(`/assets${query({ brand_id: brandId })}`, refresh + localRefresh);
  const candidates = useResource<FactCandidate[]>(`/fact-candidates${query({ brand_id: brandId })}`, refresh + localRefresh);
  async function scanLocalSources() {
    if (scanning || demo) return;
    setScanning(true);
    setScanMessage("");
    try {
      const result = await api<{ created: number; candidates: number; errors: string[] }>("/fact-candidates/scan", { brand_id: brandId });
      setCandidateListOpen(true);
      setScanMessage(`扫描完成：新增 ${result.created} 条候选，发现 ${result.candidates} 条；${result.errors.length ? `有 ${result.errors.length} 个文件未能读取或已跳过。` : "资料读取完整。"}`);
      setLocalRefresh((value) => value + 1);
    } catch (error) {
      setScanMessage(message(error));
    } finally {
      setScanning(false);
    }
  }
  async function reviewCandidate(candidate: FactCandidate, action: "accept" | "reject") {
    try {
      const result = await api<{ fact?: Fact }>(`/fact-candidates/${encodeURIComponent(candidate.id)}/${action}`, {});
      setLocalRefresh((value) => value + 1);
      onRefresh();
      if (action === "accept" && result.fact?.id) setEditor({ kind: "facts", value: result.fact });
      notify(action === "accept" ? "已加入待核实品牌事实；核对来源后再改为已核实" : "已忽略该事实候选");
    } catch (error) {
      setScanMessage(message(error));
    }
  }
  const currentFacts = factsWithLocalRefresh;
  const currentAssets = assetsWithLocalRefresh;
  const allAssets = currentAssets.data || [];
  const assetPreview = allAssets.slice(0, 12);
  const remainingAssets = allAssets.slice(12);
  return (
    <>
      <div className="page-heading">
        <div>
          <h1>品牌资料</h1>
          <p>维护可核实的品牌事实与已有内容，作为内容审核的依据。</p>
        </div>
      </div>
      <div className="brand-strip">
        {brands
          .filter((b) => !brandId || b.id === brandId)
          .map((b) => (
            <div key={b.id}>
              <BrandName id={b.id} brands={brands} />
              <span>独立事实与内容边界</span>
            </div>
          ))}
      </div>
      <MaterialImport demo={demo} brandId={brandId} brands={brands} refresh={refresh} onRefresh={onRefresh} />
      <Section
        title="品牌事实"
        icon={<FileCheck2 size={20} />}
        action={<div className="button-row">
          <button className="button secondary compact" disabled={demo || scanning} onClick={scanLocalSources} title={demo ? "演示空间禁止扫描真实知识库" : "只读取本地资料，结果进入待审核候选"}>
            <RefreshCw size={15} />{scanning ? "正在扫描…" : "扫描本地资料"}
          </button>
          <button className="button secondary compact" onClick={() => setEditor({ kind: "facts" })}><Plus size={15} />新增事实</button>
        </div>}
      >
        {currentFacts.loading ? (
          <Loading />
        ) : currentFacts.error ? (
          <ErrorNotice retry={currentFacts.retry}>{currentFacts.error}</ErrorNotice>
        ) : currentFacts.data?.length ? (
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>品牌 / 主体</th>
                  <th>事实陈述</th>
                  <th>来源</th>
                  <th>状态</th>
                  <th>操作</th>
                </tr>
              </thead>
              <tbody>
                {currentFacts.data.map((f) => (
                  <tr key={f.id}>
                    <td>
                      <BrandName id={f.brand_id} brands={brands} />
                      <span className="subline">
                        {f.subject || "主体待补充"}
                      </span>
                    </td>
                    <td className="issue-title">
                      {f.claim}
                      {f.valid_until && (
                        <span className="subline">
                          有效期至 {f.valid_until.slice(0, 10)}
                        </span>
                      )}
                    </td>
                    <td className="action-cell">
                      {safeUrl(f.source_url) ? (
                        <a
                          href={safeUrl(f.source_url)}
                          target="_blank"
                          rel="noreferrer"
                        >
                          查看来源
                        </a>
                      ) : (
                        f.source_note || "来源待补充"
                      )}
                    </td>
                    <td>
                      <Badge value={f.status} />
                    </td>
                    <td>
                      <button
                        className="text-button"
                        onClick={() => setEditor({ kind: "facts", value: f })}
                      >
                        <Pencil size={14} />
                        编辑
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <Empty title="品牌事实待补充">
            添加准确陈述及来源，核实后才能支持相关内容任务的审核。
          </Empty>
        )}
        <details className="fact-candidates" open={candidateListOpen} onToggle={(event) => setCandidateListOpen(event.currentTarget.open)}>
          <summary>知识库与 Writer Skill 候选{candidates.data?.length ? `（${candidates.data.length} 条待审核）` : ""}</summary>
          <p className="muted small">候选由本地品牌知识库和 geo-article-writer 品牌资料提取，仅供核对；接受后仍保持“草稿 · 待核实”，不会自动成为已核验事实。</p>
          {scanMessage && <p role="status" className="field-help">{scanMessage}</p>}
          {candidates.loading ? <Loading /> : candidates.error ? <ErrorNotice retry={candidates.retry}>{candidates.error}</ErrorNotice> : candidates.data?.length ? (
            <div className="candidate-list">{candidates.data.map((candidate) => <details key={candidate.id} className="fact-candidate">
              <summary><strong>{candidate.subject || "主体待核对"}</strong><span>{candidate.claim}</span></summary>
              <details className="candidate-source"><summary>查看来源摘录</summary><p>{candidate.source_path} · 第 {candidate.line_start}-{candidate.line_end} 行</p><blockquote>{candidate.source_excerpt}</blockquote></details>
              <div className="button-row">
                <button className="button primary compact" onClick={() => void reviewCandidate(candidate, "accept")}><Check size={14} />加入待核实事实</button>
                <button className="button secondary compact" onClick={() => void reviewCandidate(candidate, "reject")}><X size={14} />忽略</button>
              </div>
            </details>)}</div>
          ) : <p className="muted small">暂无待审核候选。点击“扫描本地资料”发现事实片段。</p>}
        </details>
      </Section>
      <Section
        title="已有内容索引"
        icon={<FolderOpen size={20} />}
        action={
          <button
            className="button secondary compact"
            onClick={() => setEditor({ kind: "assets" })}
          >
            <Plus size={15} />
            新增内容
          </button>
        }
      >
        {currentAssets.loading ? (
          <Loading />
        ) : currentAssets.error ? (
          <ErrorNotice retry={currentAssets.retry}>{currentAssets.error}</ErrorNotice>
        ) : currentAssets.data?.length ? (
          <>
            <AssetTable assets={assetPreview} brands={brands} onEdit={(asset) => setEditor({ kind: "assets", value: asset })} />
            {remainingAssets.length ? <details className="asset-overflow"><summary>展开其余 {remainingAssets.length} 条内容索引</summary>
              <AssetTable assets={remainingAssets} brands={brands} onEdit={(asset) => setEditor({ kind: "assets", value: asset })} />
            </details> : null}
          </>
        ) : (
          <Empty title="还没有内容索引">
            关联文章、产品资料或 FAQ，帮助判断应该补什么、避免重复创作。
          </Empty>
        )}
      </Section>
      <HistoryImport demo={demo} refresh={refresh} onRefresh={onRefresh} />
      <div className="notice info">
        <BookOpen size={18} />
        <span>
          三个品牌的事实和资质分别核验。资料的存在不等于已核实，也不自动证明产品功效。
        </span>
      </div>
      {editor && (
        <BrandEditor
          editor={editor}
          brands={brands}
          brandId={brandId}
          onClose={() => setEditor(null)}
          onSaved={() => {
            setEditor(null);
            onRefresh();
            notify("品牌资料已保存");
          }}
        />
      )}
    </>
  );
}
