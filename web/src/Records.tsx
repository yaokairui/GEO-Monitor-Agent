import { useEffect, useMemo, useRef, useState } from "react";
import { Clock3, FileText, Search } from "lucide-react";
import { api, message, query, safeUrl } from "./api";
import { useResource } from "./hooks";
import {
  Badge,
  BrandName,
  date,
  Empty,
  ErrorNotice,
  EvidenceList,
  label,
  Loading,
  Modal,
  Section,
} from "./ui";
import type { Batch, Brand, Fact, Observation } from "./types";
export function BatchProgress({
  batch,
  onDetail,
}: {
  batch: Batch;
  onDetail?: () => void;
}) {
  const progress = batch.planned
    ? Math.min(100, ((batch.completed + batch.failed) / batch.planned) * 100)
    : 0;
  return (
    <div className="batch-progress">
      <div className="inline spread">
        <strong>
          {["queued", "running"].includes(batch.status)
            ? "监测正在进行"
            : "最近一次监测"}
        </strong>
        <Badge value={batch.status} />
      </div>
      <div
        className="progress-track"
        role="progressbar"
        aria-label="监测进度"
        aria-valuemin={0}
        aria-valuemax={batch.planned || 1}
        aria-valuenow={batch.completed + batch.failed}
      >
        <i style={{ width: `${progress}%` }} />
      </div>
      <div className="inline spread small">
        <span>
          完成 {batch.completed} / {batch.planned} · 失败 {batch.failed}
          {batch.current_platform ? ` · ${batch.current_platform}` : ""}
        </span>
        {onDetail && (
          <button className="text-button" onClick={onDetail}>
            查看批次
          </button>
        )}
      </div>
      {batch.error && <p className="error-text">{batch.error}</p>}
    </div>
  );
}
export function BatchDetail({
  id,
  onClose,
  refresh,
  onRetried,
}: {
  id: string;
  onClose: () => void;
  refresh: () => void;
  onRetried: (batch: Batch) => void;
}) {
  const lock = useRef(false);
  const idempotencyKey = useMemo(() => `${id}:${crypto.randomUUID()}`, [id]);
  const r = useResource<Batch>(`/batches/${encodeURIComponent(id)}`, 0, true);
  const isActive = !!r.data && ["queued", "running"].includes(r.data.status);
  useEffect(() => {
    if (!isActive) return;
    const timer = setInterval(r.retry, 2000);
    return () => clearInterval(timer);
  }, [isActive, r.retry]);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  async function interrupt() {
    if (lock.current) return;
    lock.current = true;
    setBusy(true);
    setError("");
    try {
      await api(`/batches/${encodeURIComponent(id)}/interrupt`, {});
      r.retry();
      refresh();
    } catch (e) {
      setError(message(e));
    } finally {
      lock.current = false;
      setBusy(false);
    }
  }
  async function retryIncomplete() {
    if (lock.current) return;
    lock.current = true;
    setBusy(true);
    setError("");
    try {
      const next = await api<Batch>(
        `/batches/${encodeURIComponent(id)}/retry`,
        { idempotency_key: idempotencyKey },
      );
      refresh();
      onRetried(next);
    } catch (e) {
      setError(message(e));
    } finally {
      lock.current = false;
      setBusy(false);
    }
  }
  return (
    <Modal title="监测批次详情" onClose={onClose} wide>
      {r.loading ? (
        <Loading />
      ) : r.error ? (
        <ErrorNotice retry={r.retry}>{r.error}</ErrorNotice>
      ) : (
        r.data && (
          <>
            <BatchProgress batch={r.data} />
            <dl className="detail-grid">
              <dt>批次编号</dt>
              <dd className="mono">{r.data.id}</dd>
              {r.data.parent_batch_id && (
                <>
                  <dt>原始批次</dt>
                  <dd className="mono">{r.data.parent_batch_id}</dd>
                </>
              )}
              <dt>创建时间</dt>
              <dd>{date(r.data.created_at)}</dd>
              <dt>采集范围</dt>
              <dd>
                {r.data.platforms.join(" / ")} · {label(r.data.mode)}
              </dd>
              <dt>数据类型</dt>
              <dd>{r.data.is_mock ? "演示数据" : "真实数据"}</dd>
              <dt>远端同步</dt>
              <dd>
                {r.data.sync_remote
                  ? `${r.data.sync_targets?.join("、") || "目标未记录"} · `
                  : ""}
                <Badge value={r.data.sync_status} />
              </dd>
            </dl>
            {r.data.jobs?.length ? (
              <div className="table-wrap">
                <table>
                  <thead>
                    <tr>
                      <th>作业</th>
                      <th>平台</th>
                      <th>状态</th>
                      <th>采集尝试</th>
                      <th>错误</th>
                    </tr>
                  </thead>
                  <tbody>
                    {r.data.jobs.map((j, i) => (
                      <tr key={String(j.id || i)}>
                        <td className="mono">
                          {String(j.question_id || j.id || i + 1)}
                        </td>
                        <td>{String(j.platform || "—")}</td>
                        <td>
                          <Badge value={String(j.status || "unknown")} />
                        </td>
                        <td>
                          {j.attempts == null ? "未知" : String(j.attempts)}
                        </td>
                        <td>{String(j.error || "—")}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : null}
            {["failed", "partial", "interrupted"].includes(r.data.status) && (
              <div className="retry-incomplete">
                <p className="field-help">
                  仅重试未完成的失败采集。已经获得完整回答、但远端同步状态不明的作业不会重放，避免重复采集或写表。
                </p>
                <div className="modal-footer">
                  <button
                    className="button primary"
                    disabled={busy}
                    onClick={retryIncomplete}
                  >
                    {busy ? "正在创建重试…" : "重试未完成采集"}
                  </button>
                </div>
              </div>
            )}
            {error && <ErrorNotice>{error}</ErrorNotice>}
            {["queued", "running"].includes(r.data.status) && (
              <div className="modal-footer">
                <button
                  className="button danger"
                  disabled={busy}
                  onClick={interrupt}
                >
                  {busy ? "正在请求…" : "中断本次监测"}
                </button>
              </div>
            )}
          </>
        )
      )}
    </Modal>
  );
}
function ObservationReview({
  observation,
  onSaved,
}: {
  observation: Observation;
  onSaved: () => void;
}) {
  const facts = useResource<Fact[]>(
    `/facts${query({ brand_id: observation.brand_id })}`,
  );
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [kind, setKind] = useState("observation");
  const evidenceItems = observation.evidence?.filter((item) => item.id) || [];
  const [evidenceId, setEvidenceId] = useState(evidenceItems[0]?.id || "");
  const selectedEvidence = evidenceItems.find((item) => item.id === evidenceId);
  async function save(e: React.FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (busy) return;
    const form = new FormData(e.currentTarget);
    const evidenceId = String(form.get("evidence_id") || "");
    setBusy(true);
    setError("");
    try {
      if (kind === "evidence") {
        await api(`/evidence/${encodeURIComponent(evidenceId)}/review`, {
          verification_status: form.get("verification_status"),
          kind: form.get("evidence_kind") || undefined,
          source_ownership: form.get("source_ownership"),
          answer_quote: form.get("answer_quote") || undefined,
          quote: form.get("quote") || undefined,
          reason: form.get("reason"),
        });
      } else {
        const fid = String(form.get("fact_id") || "");
        const claim = String(form.get("claim") || "");
        if (fid && !claim.trim())
          throw new Error("请选择回答中的原文片段，作为事实冲突依据。");
        await api(
          `/observations/${encodeURIComponent(observation.id)}/review`,
          {
            category_terms: String(form.get("category_terms") || "")
              .split(/[，,]/)
              .map((s) => s.trim())
              .filter(Boolean),
            missing_product_fields: String(
              form.get("missing_product_fields") || "",
            )
              .split(/[，,]/)
              .map((s) => s.trim())
              .filter(Boolean),
            fact_conflicts: fid ? [{ fact_id: fid, claim }] : [],
            reason: form.get("reason"),
          },
        );
      }
      setOpen(false);
      onSaved();
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(false);
    }
  }
  return (
    <div className="review-tools">
      <button className="button secondary" onClick={() => setOpen((v) => !v)}>
        {open ? "收起人工核验" : "人工核验与标注"}
      </button>
      {open && (
        <form className="detail-form" onSubmit={save}>
          <label>
            核验对象
            <select value={kind} onChange={(e) => setKind(e.target.value)}>
              <option value="observation">回答意图、缺失字段或事实冲突</option>
              <option
                value="evidence"
                disabled={!observation.evidence?.some((e) => e.id)}
              >
                来源证据
              </option>
            </select>
          </label>
          {kind === "evidence" ? (
            <>
              <label>
                来源记录
                <select name="evidence_id" value={evidenceId} required onChange={(event) => setEvidenceId(event.target.value)}>
                  {evidenceItems.map((e) => (
                      <option key={e.id} value={e.id}>
                        {e.title || e.url || e.id}
                      </option>
                    ))}
                </select>
              </label>
              <label>
                来源归属
                <select key={evidenceId} name="source_ownership" defaultValue={selectedEvidence?.source_ownership || "unknown"}>
                  <option value="unknown">归属未确认</option>
                  <option value="owned">本品牌自有信源</option>
                  <option value="third_party">第三方信源</option>
                </select>
              </label>
              <p className="field-help">归属已确认与引用核验是两件事：确认自有后，仍需核对来源内容是否支持回答中的具体说法。</p>
              <label>
                证据类型
                <select name="evidence_kind">
                  <option value="">保留原类型</option>
                  <option value="candidate">搜索候选</option>
                  <option value="body_link">正文链接</option>
                  <option value="citation">人工确认的回答引用</option>
                  <option value="unknown">未知</option>
                </select>
              </label>
              <label>
                回答中的引用原文
                <textarea
                  name="answer_quote"
                  placeholder="确认引用时须逐字粘贴AI原回答中对应的引用片段"
                />
              </label>
              <label>
                核验结论
                <select name="verification_status">
                  <option value="unverified">未经核实</option>
                  <option value="verified">已核实支持引用主张</option>
                  <option value="invalid">无效来源</option>
                  <option value="contradicted">来源与主张矛盾</option>
                  <option value="broken">链接失效</option>
                </select>
              </label>
              <label>
                来源中的支持原文
                <textarea
                  name="quote"
                  placeholder="核实通过必须提供可定位的支持原文及来源 URL"
                />
              </label>
            </>
          ) : (
            <>
              <label>
                品类意图词
                <input
                  name="category_terms"
                  placeholder="用逗号分隔，仅填原回答中出现的词"
                />
              </label>
              <label>
                缺失的产品字段
                <input
                  name="missing_product_fields"
                  placeholder="用逗号分隔，例如：规格、适用场景"
                />
              </label>
              <label>
                冲突的已核实品牌事实（可选）
                <select name="fact_id">
                  <option value="">无明确事实冲突</option>
                  {facts.data
                    ?.filter((f) => f.status === "verified")
                    .map((f) => (
                      <option key={f.id} value={f.id}>
                        {f.claim}
                      </option>
                    ))}
                </select>
              </label>
              <label>
                与事实冲突的回答原文
                <textarea
                  name="claim"
                  placeholder="逐字粘贴原回答片段，不能自行改写"
                />
              </label>
            </>
          )}
          <label>
            核验理由
            <textarea
              required
              name="reason"
              placeholder="说明核验依据与仍然未知的信息"
            />
          </label>
          <p className="field-help">
            核验结果会更新诊断；引用相关证据的已审核任务会要求重新审核。
          </p>
          {error && <ErrorNotice>{error}</ErrorNotice>}
          <button className="button primary" disabled={busy}>
            {busy ? "正在保存…" : "保存核验记录"}
          </button>
        </form>
      )}
    </div>
  );
}
export function ObservationDetail({
  id,
  onClose,
}: {
  id: string;
  onClose: () => void;
}) {
  const r = useResource<Observation>(`/observations/${encodeURIComponent(id)}`);
  const [syncBusy, setSyncBusy] = useState(false);
  const [syncError, setSyncError] = useState("");
  async function retrySync() {
    if (syncBusy) return;
    setSyncBusy(true);
    setSyncError("");
    try {
      await api(`/observations/${encodeURIComponent(id)}/sync`, {});
      r.retry();
    } catch (error) {
      setSyncError(message(error));
    } finally {
      setSyncBusy(false);
    }
  }
  return (
    <Modal title="原始监测记录" onClose={onClose} wide>
      {r.loading ? (
        <Loading />
      ) : r.error ? (
        <ErrorNotice retry={r.retry}>{r.error}</ErrorNotice>
      ) : (
        r.data && (
          <>
            <div className="inline detail-meta">
              <Badge value={r.data.status} />
              <span>
                {r.data.platform} · {label(r.data.channel)}
              </span>
              <span>{date(r.data.collected_at)}</span>
              {r.data.is_mock && (
                <span className="badge state-deferred">演示样本</span>
              )}
            </div>
            <h3 className="question-heading">{r.data.question}</h3>
            <h4>AI 原始回答</h4>
            <div className="raw-answer">
              {r.data.answer || "采集未返回有效回答。"}
            </div>
            {(r.data.raw_capture || r.data.raw_record) && (
              <details className="raw-capture">
                <summary>查看原始采集数据</summary>
                <p className="field-help">
                  保留采集器返回或历史导入的原始内容，用于排查正文抽取差异。
                </p>
                <pre className="json-preview">
                  {r.data.raw_capture ||
                    JSON.stringify(r.data.raw_record, null, 2)}
                </pre>
              </details>
            )}
            {r.data.error && <ErrorNotice>{r.data.error}</ErrorNotice>}
            {syncError && <ErrorNotice>{syncError}</ErrorNotice>}
            <dl className="detail-grid">
              <dt>远端同步</dt>
              <dd>
                <Badge value={r.data.sync_status} />
                {r.data.sync_status === "failed" || r.data.sync_status === "partial" ? (
                  <button className="button secondary" disabled={syncBusy} onClick={retrySync}>
                    {syncBusy ? "正在补同步…" : "补同步已保存结果"}
                  </button>
                ) : null}
              </dd>
              <dt>模型标识</dt>
              <dd>{r.data.model || "未知（采集器未提供）"}</dd>
              <dt>请求深度思考</dt>
              <dd>
                {r.data.requested_deep_mode == null
                  ? "未知"
                  : r.data.requested_deep_mode
                    ? "开启"
                    : "关闭"}
              </dd>
              <dt>实际深度思考</dt>
              <dd>
                {r.data.effective_deep_mode == null
                  ? "未知（平台未确认，不能按请求值推定）"
                  : r.data.effective_deep_mode
                    ? "开启"
                    : "关闭"}
              </dd>
              <dt>请求联网搜索</dt>
              <dd>
                {r.data.requested_web_search == null
                  ? "未知"
                  : r.data.requested_web_search
                    ? "开启"
                    : "关闭"}
              </dd>
              <dt>实际联网搜索</dt>
              <dd>
                {r.data.effective_web_search == null
                  ? "未知（平台未确认，不能按请求值推定）"
                  : r.data.effective_web_search
                    ? "开启"
                    : "关闭"}
              </dd>
              <dt>原始会话</dt>
              <dd>
                {safeUrl(r.data.conversation_url) ? (
                  <a
                    target="_blank"
                    rel="noreferrer"
                    href={safeUrl(r.data.conversation_url)}
                  >
                    打开平台会话
                  </a>
                ) : (
                  "未提供"
                )}
              </dd>
              <dt>采集参数</dt>
              <dd>
                {r.data.capture_settings ? (
                  <code className="mono">
                    {JSON.stringify(r.data.capture_settings)}
                  </code>
                ) : (
                  "未知，暂不能与其他记录可靠比较"
                )}
              </dd>
              <dt>评分</dt>
              <dd>{r.data.score ?? "未知"}</dd>
              <dt>曝光情况</dt>
              <dd>{r.data.exposure || "未知"}</dd>
            </dl>
            <h4>来源与证据</h4>
            <p className="muted small">
              搜索候选、正文链接和引用分别保留；来源域名不能证明其支持某项主张。
            </p>
            <EvidenceList items={r.data.evidence} />
            <ObservationReview observation={r.data} onSaved={r.retry} />
          </>
        )
      )}
    </Modal>
  );
}
export function Records({
  brandId,
  brands,
  refresh,
  onBatch,
}: {
  brandId: string;
  brands: Brand[];
  refresh: number;
  onBatch: (id: string) => void;
}) {
  const [platform, setPlatform] = useState("");
  const [batchId, setBatchId] = useState("");
  const [search, setSearch] = useState("");
  const [detail, setDetail] = useState("");
  const r = useResource<Observation[]>(
    `/observations${query({ brand_id: brandId })}`,
    refresh,
  );
  const batches = useResource<Batch[]>(
    `/batches${query({ brand_id: brandId })}`,
    refresh,
  );
  const platforms = [...new Set(r.data?.map((o) => o.platform) || [])];
  const rows =
    r.data?.filter(
      (o) =>
        (!platform || o.platform === platform) &&
        (!batchId || o.batch_id === batchId) &&
        (!search ||
          `${o.question} ${o.answer}`
            .toLowerCase()
            .includes(search.toLowerCase())),
    ) || [];
  return (
    <>
      <div className="page-heading">
        <div>
          <h1>监测记录</h1>
          <p>保留原始回答、采集状态和来源，让每一次判断都可追溯。</p>
        </div>
      </div>
      <Section
        title="原始回答"
        icon={<FileText size={20} />}
        action={
          <span className="muted small">
            {r.loading ? "—" : rows.length} 条记录
          </span>
        }
      >
        <div className="filters">
          <label className="search-input">
            <Search size={16} />
            <input
              aria-label="搜索问题或回答"
              placeholder="搜索问题或回答"
              value={search}
              onChange={(e) => setSearch(e.target.value)}
            />
          </label>
          <select
            aria-label="筛选平台"
            value={platform}
            onChange={(e) => setPlatform(e.target.value)}
          >
            <option value="">全部平台</option>
            {platforms.map((p) => (
              <option key={p}>{p}</option>
            ))}
          </select>
          <select
            aria-label="筛选批次"
            value={batchId}
            onChange={(e) => setBatchId(e.target.value)}
          >
            <option value="">全部批次</option>
            {batches.data?.map((b) => (
              <option key={b.id} value={b.id}>
                {date(b.created_at)} · {label(b.status)}
              </option>
            ))}
          </select>
        </div>
        {r.loading ? (
          <Loading />
        ) : r.error ? (
          <ErrorNotice retry={r.retry}>{r.error}</ErrorNotice>
        ) : rows.length ? (
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>品牌 / 问题</th>
                  <th>平台 / 通道</th>
                  <th>采集状态</th>
                  <th>同步状态</th>
                  <th>采集时间</th>
                  <th>操作</th>
                </tr>
              </thead>
              <tbody>
                {rows.map((o) => (
                  <tr key={o.id}>
                    <td className="issue-title">
                      <BrandName id={o.brand_id} brands={brands} />
                      <button
                        className="row-link subline question-link"
                        onClick={() => setDetail(o.id)}
                      >
                        {o.question}
                      </button>
                    </td>
                    <td>
                      {o.platform}
                      <span className="subline">
                        {label(o.channel)}
                        {o.is_mock ? " · 演示" : ""}
                      </span>
                    </td>
                    <td>
                      <Badge value={o.status} />
                    </td>
                    <td>
                      <Badge value={o.sync_status} />
                    </td>
                    <td className="nowrap">{date(o.collected_at)}</td>
                    <td>
                      <button
                        className="text-button"
                        onClick={() => setDetail(o.id)}
                      >
                        查看回答
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <Empty
            title={
              search || platform || batchId
                ? "没有符合条件的记录"
                : "还没有监测记录"
            }
          >
            {search || platform || batchId
              ? "调整筛选条件后重试。"
              : "开始监测后，原始回答与采集状态会显示在这里。"}
          </Empty>
        )}
      </Section>
      <Section title="监测批次" icon={<Clock3 size={20} />}>
        {batches.error ? (
          <ErrorNotice retry={batches.retry}>{batches.error}</ErrorNotice>
        ) : batches.loading ? (
          <Loading />
        ) : batches.data?.length ? (
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>开始时间</th>
                  <th>平台范围</th>
                  <th>状态</th>
                  <th>完成 / 计划</th>
                  <th>操作</th>
                </tr>
              </thead>
              <tbody>
                {batches.data.map((b) => (
                  <tr key={b.id}>
                    <td>{date(b.created_at)}</td>
                    <td>{b.platforms.join(" / ")}</td>
                    <td>
                      <Badge value={b.status} />
                    </td>
                    <td>
                      {b.completed} / {b.planned}
                      <span className="subline">失败 {b.failed}</span>
                    </td>
                    <td>
                      <button
                        className="text-button"
                        onClick={() => onBatch(b.id)}
                      >
                        查看批次
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <Empty title="尚无批次">
            监测任务持久保存，页面关闭后仍可重新查看状态。
          </Empty>
        )}
      </Section>
      {detail && (
        <ObservationDetail id={detail} onClose={() => setDetail("")} />
      )}
    </>
  );
}
