import { useState } from "react";
import { FileSearch, ListTodo, Plus } from "lucide-react";
import { api, message, query } from "./api";
import { useResource } from "./hooks";
import { groupDiagnosisRows, IssuesTable } from "./Overview";
import {
  Badge,
  BrandName,
  Empty,
  ErrorNotice,
  EvidenceList,
  label,
  Loading,
  Modal,
  Section,
} from "./ui";
import type { Brand, Diagnosis, Observation, Task } from "./types";
export function IssueDetail({
  id,
  brandId,
  brands,
  onClose,
  onTask,
  onBatch,
}: {
  id: string;
  brandId: string;
  brands: Brand[];
  onClose: () => void;
  onTask: (id: string) => void;
  onBatch: (id: string) => void;
}) {
  const r = useResource<Diagnosis[]>(
    `/diagnoses${query({ brand_id: brandId })}`,
  );
  const issue = r.data?.find((d) => d.id === id);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  async function create() {
    if (busy) return;
    setBusy(true);
    try {
      const task = await api<Task>(
        `/diagnoses/${encodeURIComponent(id)}/task`,
        {},
      );
      onTask(task.id);
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(false);
    }
  }
  return (
    <Modal title="问题与建议详情" onClose={onClose} wide>
      {r.loading ? (
        <Loading />
      ) : r.error ? (
        <ErrorNotice retry={r.retry}>{r.error}</ErrorNotice>
      ) : issue ? (
        <>
          <div className="inline detail-meta">
            <BrandName id={issue.brand_id} brands={brands} />
            <Badge value={issue.status} />
            <span className="badge">优先级 {label(issue.priority)}</span>
          </div>
          <h3 className="question-heading">{issue.title}</h3>
          <div className="diagnosis-block">
            <h4>发现缺口</h4>
            <p>{issue.observation}</p>
            <h4>建议行动</h4>
            <p>{label(issue.suggested_action)}</p>
            <h4>验收方式</h4>
            <p>{issue.acceptance}</p>
            {error && <ErrorNotice>{error}</ErrorNotice>}
            <button className="button primary" disabled={busy} onClick={create}>
              <Plus size={16} />
              {busy ? "正在创建…" : "创建待审核任务"}
            </button>
          </div>
          <DiagnosisObservation
            id={issue.observation_id}
            onClose={onClose}
            onBatch={onBatch}
          />
          <details className="issue-diagnosis-details">
            <summary>查看诊断依据与未知项</summary>
            <div className="diagnosis-block">
              <h4>诊断假设</h4>
              <p>{issue.hypothesis}</p>
              <h4>依据与来源</h4>
              <EvidenceList items={issue.evidence} />
            </div>
            <div className="diagnosis-block uncertainty">
              <h4>仍然未知</h4>
              {issue.unknowns.length ? (
                <ul>
                  {issue.unknowns.map((u, i) => (
                    <li key={i}>{u}</li>
                  ))}
                </ul>
              ) : (
                <p>暂无额外未知项；诊断仍需人工核对。</p>
              )}
            </div>
          </details>
          <div className="modal-footer">
            <button className="button secondary" onClick={onClose}>
              返回
            </button>
          </div>
        </>
      ) : (
        <Empty title="未找到该问题">
          问题可能不在当前品牌范围，请关闭后调整品牌筛选。
        </Empty>
      )}
    </Modal>
  );
}

function DiagnosisObservation({
  id,
  onClose,
  onBatch,
}: {
  id: string;
  onClose: () => void;
  onBatch: (id: string) => void;
}) {
  const r = useResource<Observation>(`/observations/${encodeURIComponent(id)}`);
  if (r.loading)
    return (
      <div className="diagnosis-block">
        <h4>原始观测</h4>
        <p>正在读取观测记录…</p>
      </div>
    );
  if (r.error || !r.data)
    return (
      <ErrorNotice retry={r.retry}>
        {r.error || "原始观测不可用"}
      </ErrorNotice>
    );
  const observation = r.data;
  return (
    <div className="diagnosis-block">
      <h4>原始观测</h4>
      <p>{observation.question}</p>
      <p className="muted">
        {observation.platform} · {observation.channel} ·{" "}
        {observation.collected_at
          ? new Date(observation.collected_at).toLocaleString("zh-CN")
          : "时间未知"}
      </p>
      {observation.batch_id && (
        <button
          className="text-button"
          onClick={() => {
            onClose();
            onBatch(observation.batch_id!);
          }}
        >
          查看批次 {observation.batch_id.slice(0, 12)}
        </button>
      )}
      <details className="issue-answer-details">
        <summary>查看完整 AI 回答</summary>
        {observation.answer.trim() ? (
          <p style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>
            {observation.answer}
          </p>
        ) : (
          <p className="muted">该观测没有可展示的回答正文。</p>
        )}
      </details>
    </div>
  );
}

export function IssueGroupDetail({ ids, brandId, brands, onClose, onIssue }: {
  ids: string[]; brandId: string; brands: Brand[]; onClose: () => void;
  onIssue: (id: string) => void;
}) {
  const r = useResource<Diagnosis[]>(`/diagnoses${query({ brand_id: brandId })}`);
  const members = (r.data || []).filter((item) => ids.includes(item.id));
  return <Modal title={`同类问题 · ${ids.length} 条原始观测`} onClose={onClose} wide>
    {r.loading ? <Loading /> : r.error ? <ErrorNotice retry={r.retry}>{r.error}</ErrorNotice> : members.length ? <>
      <div className="inline detail-meta"><BrandName id={members[0].brand_id} brands={brands} /><span>{members[0].title}</span></div>
      <p className="group-intro">按品牌、问题类型和建议动作汇总；每条监测仍保留自己的平台、问题、回答与来源记录。</p>
      <ul className="group-observation-list">{members.map((item) => <li className="group-observation" key={item.id}>
        <div><strong>{item.platform || "平台未知"}</strong><span>观测 {item.observation_id}</span></div>
        <p>{item.question || item.observation}</p>
        <button className="text-button" onClick={() => onIssue(item.id)}>查看原始问题、回答与证据</button>
      </li>)}</ul>
    </> : <Empty title="未找到原始诊断">请刷新后重试。</Empty>}
    <div className="modal-footer"><button className="button secondary" onClick={onClose}>关闭</button></div>
  </Modal>;
}
export function Issues({
  brandId,
  brands,
  refresh,
  onIssue,
  onIssueGroup,
  onRefresh,
  notify,
}: {
  brandId: string;
  brands: Brand[];
  refresh: number;
  onIssue: (id: string) => void;
  onIssueGroup: (ids: string[]) => void;
  onRefresh: () => void;
  notify: (text: string) => void;
}) {
  const r = useResource<Diagnosis[]>(
    `/diagnoses${query({ brand_id: brandId })}`,
    refresh,
  );
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [grouped, setGrouped] = useState(true);
  const groups = groupDiagnosisRows(r.data || []);
  async function run() {
    if (busy) return;
    setBusy(true);
    setError("");
    try {
      const result = await api<{ created: number }>(
        "/diagnoses/run",
        brandId ? { brand_id: brandId } : {},
      );
      onRefresh();
      notify(`诊断完成，新增 ${result.created} 个问题`);
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(false);
    }
  }
  return (
    <>
      <div className="page-heading">
        <div>
          <h1>问题与建议</h1>
          <p>将真实监测结果转化为可核对的假设、依据和行动。</p>
        </div>
        <button className="button secondary" onClick={run} disabled={busy}>
          <FileSearch size={16} />
          {busy ? "正在诊断…" : "运行诊断"}
        </button>
      </div>
      {error && <ErrorNotice>{error}</ErrorNotice>}
      <Section
        title="问题清单"
        icon={<ListTodo size={20} />}
        action={<div className="inline">
          <span className="muted small">{grouped ? `${groups.length} 类 · ${r.data?.filter((item) => item.status === "open").length ?? 0} 条待处理` : `${r.data?.length ?? "—"} 条原始诊断`}</span>
          <button className="text-button" onClick={() => setGrouped((value) => !value)}>{grouped ? "查看原始诊断" : "按问题聚合"}</button>
        </div>}
      >
        {r.loading ? (
          <Loading />
        ) : r.error ? (
          <ErrorNotice retry={r.retry}>{r.error}</ErrorNotice>
        ) : grouped ? (
          <IssuesTable issues={[]} groups={groups} brands={brands} onDetail={onIssue} onGroup={onIssueGroup} />
        ) : (
          <IssuesTable issues={r.data || []} brands={brands} onDetail={onIssue} />
        )}
      </Section>
      <div className="notice info">
        <FileSearch size={18} />
        <span>
          诊断是基于证据的运营假设，不推断 AI
          模型内部原因。所有行动都需要人工审核。
        </span>
      </div>
    </>
  );
}
