import { useEffect, useMemo, useRef, useState } from "react";
import { ArrowRight, BookOpenCheck, CircleHelp, FileText, Pencil, Sparkles } from "lucide-react";
import { api, message, query, safeUrl } from "./api";
import { useResource } from "./hooks";
import { Badge, Empty, ErrorNotice, label, Loading, Section } from "./ui";
import type { Brand, ContentBrief, ContentStrategyIdea, ContentStrategyRun, Task } from "./types";

const channels = ["官网", "知乎", "百家号", "搜狐号", "网易号", "微信公众号"];
const actionName: Record<string, string> = {
  create_article: "新建文章", update_article: "更新旧稿", improve_product: "完善产品页",
  optimize_faq: "完善 FAQ", supplement_sources: "补充资料", publish_existing: "发布已有稿件",
  organize_topic: "整理专题", defer: "暂不生产",
};
const dedupeName: Record<string, string> = {
  index_empty: "内容索引为空", unknown: "待核实", likely_covered: "已有内容高度覆盖",
  possibly_incomplete: "已有内容可能不完整", needs_update: "已有内容待更新", no_close_match: "未发现近似内容",
};
const asLines = (value: unknown) => (Array.isArray(value) ? value.join("\n") : "");
const parseLines = (value: FormDataEntryValue | null) => String(value || "").split("\n").map((s) => s.trim()).filter(Boolean);
function channelLines(value: ContentBrief["channels"]) {
  return (value || []).map((channel) => [channel.name, channel.reason || "", channel.version_difference || ""].join(" | ")).join("\n");
}
function parseChannels(value: FormDataEntryValue | null) {
  return parseLines(value).map((line) => {
    const [name, reason, version_difference] = line.split("|").map((part) => part.trim());
    return { name, reason, version_difference };
  }).filter((channel) => channel.name);
}

function OpportunityCard({
  idea, task, onChanged, onTask, notify,
}: {
  idea: ContentStrategyIdea; task?: Task; onChanged: () => void; onTask: (id: string) => void; notify: (text: string) => void;
}) {
  const [editing, setEditing] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const formRef = useRef<HTMLFormElement>(null);
  const brief = idea.content_brief || ({} as ContentBrief);
  async function save(formElement: HTMLFormElement | null, reviewState: "pending_review" | "approved" | "rejected") {
    if (!formElement) return;
    if (busy) return;
    const form = new FormData(formElement);
    let outline: ContentBrief["outline"];
    try {
      outline = JSON.parse(String(form.get("outline") || "[]"));
      if (!Array.isArray(outline)) throw new Error("提纲必须是 JSON 数组");
    } catch (reason) {
      setError(reason instanceof Error ? `提纲格式无效：${reason.message}` : "提纲格式无效");
      return;
    }
    const content_brief = {
      ...brief,
      user_question: String(form.get("user_question") || ""),
      audience: String(form.get("audience") || ""),
      intent: String(form.get("intent") || ""),
      angle: String(form.get("angle") || ""),
      main_title: String(form.get("main_title") || ""),
      alternate_titles: parseLines(form.get("alternate_titles")),
      outline,
      information_gain: String(form.get("information_gain") || ""),
      materials_to_collect: parseLines(form.get("materials_to_collect")),
      channels: parseChannels(form.get("channels")),
      acceptance: parseLines(form.get("acceptance")),
      retest: { questions: parseLines(form.get("retest_questions")), platforms: parseLines(form.get("retest_platforms")) },
    };
    setBusy(true);
    setError("");
    try {
      await api(`/content-strategy/${encodeURIComponent(idea.id)}/update`, {
        title: form.get("title"), action_type: form.get("action_type"), priority: form.get("priority"),
        rationale: form.get("rationale"), content_brief, review_state: reviewState,
      });
      setEditing(false);
      onChanged();
      notify(reviewState === "approved" ? "选题方案已批准，可以创建 Writer 任务" : reviewState === "rejected" ? "已拒绝该方案" : "方案已保存");
    } catch (reason) {
      setError(message(reason));
    } finally {
      setBusy(false);
    }
  }
  async function createTask() {
    setBusy(true);
    setError("");
    try {
      const created = await api<Task>(`/content-strategy/${encodeURIComponent(idea.id)}/task`, {});
      onChanged();
      notify("已创建任务；到任务管理中完成事实审核并导出 Writer 任务包");
      onTask(created.id);
    } catch (reason) {
      setError(message(reason));
    } finally {
      setBusy(false);
    }
  }
  return (
    <article className="strategy-card">
      <div className="strategy-card-head">
        <div>
          <div className="inline">
            <Badge value={idea.priority} />
            <span className="strategy-action">{actionName[idea.action_type] || idea.action_type}</span>
            <span className="muted small">{dedupeName[idea.dedupe_status] || idea.dedupe_status}</span>
          </div>
          <h3>{idea.title}</h3>
        </div>
        <span className="muted small">{idea.review_state === "approved" ? "方案已批准" : idea.review_state === "rejected" ? "已拒绝" : "待人工审核"}</span>
      </div>
      <p>{idea.rationale}</p>
      {idea.priority_basis && <p className="field-help">优先级依据：{idea.priority_basis}</p>}
      <div className="strategy-evidence">
        <strong>监测证据</strong>
        {idea.source_observations?.length ? idea.source_observations.map((source) => (
          <details key={source.id}>
            <summary>{source.platform || "未知平台"} · {source.question || source.id}</summary>
            <p>{source.answer_excerpt || "未保存回答摘录"}</p>
            <small>{source.id} · {source.collected_at || "时间未知"}</small>
          </details>
        )) : <span className="muted">没有关联监测回答；该任务依据品牌资料/资产盘点。</span>}
        {(idea.supporting_evidence || []).map((evidence) => (
          <p key={evidence.id}>
            {safeUrl(evidence.url) ? <a href={safeUrl(evidence.url)} target="_blank" rel="noreferrer">{evidence.title || evidence.url}</a> : evidence.title || "来源 URL 待补"}
            <span className="muted small"> · {label(evidence.verification_status || "unknown")}</span>
          </p>
        ))}
      </div>
      {idea.related_assets?.length ? (
        <div className="strategy-assets"><strong>去重对照</strong>{idea.related_assets.map((asset) => (
          <p key={asset.id}>{asset.title} {safeUrl(asset.url) && <a href={safeUrl(asset.url)} target="_blank" rel="noreferrer">打开资产</a>}</p>
        ))}</div>
      ) : null}
      {idea.unknowns?.length ? <div className="notice warning"><CircleHelp size={16} /><span>{idea.unknowns.join("；")}</span></div> : null}
      {editing ? (
        <form ref={formRef} className="detail-form strategy-editor" onSubmit={(e) => { e.preventDefault(); void save(e.currentTarget, "pending_review"); }}>
          <div className="two-col">
            <label>方案名称<input name="title" defaultValue={idea.title} required /></label>
            <label>行动类型<select name="action_type" defaultValue={idea.action_type}>{Object.entries(actionName).map(([value, title]) => <option value={value} key={value}>{title}</option>)}</select></label>
          </div>
          <div className="two-col">
            <label>优先级<select name="priority" defaultValue={idea.priority}><option value="high">高</option><option value="medium">中</option><option value="low">低</option></select></label>
            <label>目标用户问题<input name="user_question" defaultValue={brief.user_question || idea.source_observations?.[0]?.question || ""} /></label>
          </div>
          <label>为什么值得做<textarea name="rationale" defaultValue={idea.rationale} required /></label>
          <div className="two-col">
            <label>目标读者<input name="audience" defaultValue={brief.audience || ""} /></label>
            <label>提问意图<input name="intent" defaultValue={brief.intent || ""} /></label>
          </div>
          <label>写作角度<textarea name="angle" defaultValue={brief.angle || ""} required /></label>
          <label>主标题<input name="main_title" defaultValue={brief.main_title || ""} required /></label>
          <label>备选标题（每行一个）<textarea name="alternate_titles" defaultValue={asLines(brief.alternate_titles)} /></label>
          <label>详细提纲（JSON 数组；每节包含 level、title、purpose、evidence_ids、needs_material）<textarea className="large-textarea" name="outline" defaultValue={JSON.stringify(brief.outline || [], null, 2)} required /></label>
          <label>相对已有内容的信息增量<textarea name="information_gain" defaultValue={brief.information_gain || ""} required /></label>
          <label>待收集资料（每行一项）<textarea name="materials_to_collect" defaultValue={asLines(brief.materials_to_collect)} /></label>
          <label>发布渠道（每行：平台 | 原因 | 版本差异）<textarea name="channels" defaultValue={channelLines(brief.channels)} /></label>
          <label>验收条件（每行一项）<textarea name="acceptance" defaultValue={asLines(brief.acceptance)} /></label>
          <div className="two-col">
            <label>复测问题（每行一项）<textarea name="retest_questions" defaultValue={asLines(brief.retest?.questions)} /></label>
            <label>复测平台（每行一项）<textarea name="retest_platforms" defaultValue={asLines(brief.retest?.platforms)} /></label>
          </div>
          {error && <ErrorNotice>{error}</ErrorNotice>}
          <div className="inline strategy-actions">
            <button className="button secondary" type="submit" disabled={busy}>保存编辑</button>
            <button className="button primary" type="button" disabled={busy} onClick={() => void save(formRef.current, "approved")}>批准方案</button>
            <button className="button danger" type="button" disabled={busy} onClick={() => void save(formRef.current, "rejected")}>拒绝</button>
            <button className="text-button" type="button" onClick={() => setEditing(false)}>取消</button>
          </div>
        </form>
      ) : (
        <details className="strategy-brief">
          <summary><BookOpenCheck size={16} />查看完整写作 Brief</summary>
          <h4>{brief.main_title || "待补充主标题"}</h4>
          {brief.alternate_titles?.length ? <p>备选：{brief.alternate_titles.join("；")}</p> : null}
          <dl className="detail-grid">
            <dt>目标读者</dt><dd>{brief.audience || "待补充"}</dd>
            <dt>提问意图</dt><dd>{brief.intent || "待补充"}</dd>
            <dt>写作角度</dt><dd>{brief.angle || "待补充"}</dd>
            <dt>信息增量</dt><dd>{brief.information_gain || "待补充"}</dd>
          </dl>
          <ol className="strategy-outline">{(brief.outline || []).map((section, index) => <li key={`${section.title}-${index}`}><strong>{section.level || "H2"} · {section.title}</strong><p>{section.purpose}</p>{section.needs_material?.length ? <small>需补资料：{section.needs_material.join("、")}</small> : null}</li>)}</ol>
          <p><strong>资料：</strong>{brief.materials_to_collect?.join("；") || "无"}</p>
          <p><strong>渠道：</strong>{brief.channels?.map((channel) => `${channel.name}：${channel.reason || ""}（${channel.version_difference || "版本差异待说明"}）`).join("；") || "待选择"}</p>
          <p><strong>验收：</strong>{brief.acceptance?.join("；") || "待补充"}</p>
          <p><strong>复测：</strong>{brief.retest?.questions?.join("；") || "待补充"} · {brief.retest?.platforms?.join("、") || "平台待选"}</p>
          {brief.writer_guidance ? <details className="writer-guidance"><summary>Writer Skill 写作要求 · {brief.writer_guidance.version}</summary>
            <p>引用资料：{brief.writer_guidance.sources.join("、") || "本机未找到 Skill 资料"}</p>
            <ul>{brief.writer_guidance.rules.map((rule) => <li key={rule}>{rule}</li>)}</ul>
          </details> : null}
        </details>
      )}
      <div className="inline strategy-actions">
        {!editing && <button className="button secondary" onClick={() => setEditing(true)} disabled={busy || !!task}><Pencil size={14} />编辑标题、提纲和渠道</button>}
        {idea.review_state === "approved" && !task && <button className="button primary" onClick={createTask} disabled={busy}><FileText size={14} />批准并创建任务包</button>}
        {task && <button className="button secondary" onClick={() => onTask(task.id)}>查看执行任务 <ArrowRight size={14} /></button>}
      </div>
      {task && <p className="field-help">执行状态：{task.status} · Writer 任务包可在任务详情中导出。</p>}
      {error && !editing && <ErrorNotice>{error}</ErrorNotice>}
    </article>
  );
}

export function ContentStrategy({ brandId, brands, refresh, demo, onTask, notify }: {
  brandId: string; brands: Brand[]; refresh: number; demo: boolean; onTask: (id: string) => void; notify: (text: string) => void;
}) {
  const [selectedBrand, setSelectedBrand] = useState(brandId || brands[0]?.id || "");
  const [objective, setObjective] = useState("brand_awareness");
  const [selectedChannels, setSelectedChannels] = useState(["官网", "知乎", "百家号"]);
  const [maxTasks, setMaxTasks] = useState(5);
  const [localRefresh, setLocalRefresh] = useState(0);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [run, setRun] = useState<ContentStrategyRun | null>(null);
  const ideasResource = useResource<ContentStrategyIdea[]>(`/content-strategy${query({ brand_id: selectedBrand })}`, refresh + localRefresh);
  const taskResource = useResource<Task[]>(`/tasks${query({ brand_id: selectedBrand })}`, refresh + localRefresh);
  const taskByStrategy = useMemo(() => new Map((taskResource.data || []).map((task) => [task.strategy_id, task])), [taskResource.data]);
  useEffect(() => { if (brandId) setSelectedBrand(brandId); }, [brandId]);
  async function generate() {
    if (!selectedBrand || busy) return;
    setBusy(true); setError(""); setRun(null);
    try {
      const result = await api<ContentStrategyRun>("/content-strategy/generate", {
        brand_id: selectedBrand, objective, channels: selectedChannels, max_tasks: maxTasks,
      });
      setRun(result); setLocalRefresh((value) => value + 1);
    } catch (reason) { setError(message(reason)); }
    finally { setBusy(false); }
  }
  return (
    <div className="page-stack">
      <section className="hero panel strategy-hero">
        <div className="eyebrow">CONTENT STRATEGY</div>
        <h1>把监测转成下一步内容行动</h1>
        <p>先核对历史内容，再决定新写、更新、补资料或暂不生产。所有选题都保留回答、来源和事实依据。</p>
        {demo && <div className="notice warning">隔离演示数据：不会读取正式监测，选题结果不代表品牌真实结论。</div>}
        <div className="strategy-controls">
          <label>目标品牌<select value={selectedBrand} onChange={(e) => setSelectedBrand(e.target.value)}>{brands.map((brand) => <option value={brand.id} key={brand.id}>{brand.name}</option>)}</select></label>
          <label>运营目标<select value={objective} onChange={(e) => setObjective(e.target.value)}>
            <option value="brand_awareness">品牌认知</option><option value="category_association">品类关联</option>
            <option value="product_explanation">产品解释</option><option value="b2b_partnership">企业合作</option>
            <option value="content_improvement">已有内容完善</option>
          </select></label>
          <label>任务上限<select value={maxTasks} onChange={(e) => setMaxTasks(Number(e.target.value))}>{[1, 3, 5, 8, 10].map((n) => <option value={n} key={n}>{n} 项</option>)}</select></label>
        </div>
        <fieldset className="strategy-channel-options"><legend>候选发布渠道</legend>{channels.map((channel) => <label key={channel}><input type="checkbox" checked={selectedChannels.includes(channel)} onChange={(e) => setSelectedChannels((current) => e.target.checked ? [...current, channel] : current.filter((item) => item !== channel))} />{channel}</label>)}</fieldset>
        <button className="button primary" onClick={generate} disabled={busy || !selectedBrand || !selectedChannels.length}><Sparkles size={16} />{busy ? "正在整理证据与选题…" : "生成运营计划"}</button>
        {error && <ErrorNotice>{error}</ErrorNotice>}
      </section>
      {run && <div className={`notice ${run.ai_status === "completed" ? "info" : "warning"}`} role="status">
        <Sparkles size={16} /><span>分析状态：{run.ai_status === "completed" ? `模型分析完成 · ${run.provider || "配置模型"} / ${run.model || "未知模型"}` : run.ai_status === "fallback_after_error" ? "模型失败，已回退规则方案" : "AI 未启用，当前为有限规则模式"} · 监测回答 {run.observation_count} 条 · {run.cached ? "命中缓存" : "新分析"} · Token {run.input_tokens ?? "—"} 输入 / {run.output_tokens ?? "—"} 输出 · 费用 {run.cost_usd == null ? "待配置官方单价" : `$${run.cost_usd.toFixed(6)}`}{run.error ? ` · ${run.error}` : ""}</span>
      </div>}
      {run && !run.index_ready && <div className="notice warning"><CircleHelp size={16} /><span>该品牌历史内容索引为空。系统已禁止把候选回答直接变成新文章，先导入官网、发布平台和 Writer 历史内容。</span></div>}
      <Section title="内容机会与待审方案" icon={<BookOpenCheck size={20} />}>
        {ideasResource.loading ? <Loading /> : ideasResource.error ? <ErrorNotice retry={ideasResource.retry}>{ideasResource.error}</ErrorNotice> : ideasResource.data?.length ? <div className="strategy-list">{ideasResource.data.map((idea) => <OpportunityCard key={idea.id} idea={idea} task={taskByStrategy.get(idea.id)} onChanged={() => setLocalRefresh((value) => value + 1)} onTask={onTask} notify={notify} />)}</div> : <Empty title="暂无内容机会"><span>导入历史内容与发布记录，再生成计划。系统不会把单次未提及直接变成选题。</span></Empty>}
      </Section>
    </div>
  );
}

