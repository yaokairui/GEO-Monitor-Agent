import { useState } from "react";
import { AlertTriangle, Download, Upload } from "lucide-react";
import { api, message } from "./api";
import { useResource } from "./hooks";
import { date, Empty, ErrorNotice, Loading, Modal, Section } from "./ui";
type ImportResult = {
  created: number;
  updated: number;
  quarantined: number;
  errors: unknown[];
};
type Quarantine = {
  id: string;
  source: string;
  record_type: string;
  external_id?: string;
  payload: unknown;
  error: string;
  created_at: string;
};
export function HistoryImport({
  demo = false,
  onRefresh,
  refresh,
}: {
  demo?: boolean;
  onRefresh: () => void;
  refresh: number;
}) {
  const [open, setOpen] = useState(false);
  const [source, setSource] = useState("feishu_v2");
  const [file, setFile] = useState<File | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [result, setResult] = useState<ImportResult | null>(null);
  const [showQuarantine, setShowQuarantine] = useState(false);
  const quarantine = useResource<Quarantine[]>("/import/quarantine", refresh);
  async function submit(e: React.FormEvent) {
    e.preventDefault();
    if (!file || busy) return;
    setBusy(true);
    setError("");
    setResult(null);
    try {
      if (file.size > 20 * 1024 * 1024)
        throw new Error("JSON 文件超过20MB，请分批导入。");
      let parsed: unknown;
      try {
        parsed = JSON.parse(await file.text());
      } catch {
        throw new Error("无法读取有效 JSON，请检查文件编码与内容。");
      }
      if (
        typeof parsed !== "object" ||
        parsed === null ||
        Array.isArray(parsed)
      )
        throw new Error(
          "JSON 须为包含 questions、observations、sources、assets 或 publications 数组的对象。",
        );
      const record = "records" in parsed ? parsed.records : parsed;
      const imported = await api<ImportResult>("/import", {
        source,
        records: record,
      });
      setResult(imported);
      onRefresh();
      quarantine.retry();
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(false);
    }
  }
  return (
    <>
      <Section
        title="历史数据导入"
        icon={<Upload size={20} />}
        action={
          <button
            className="button secondary compact"
            disabled={demo}
            title={demo ? "演示空间禁止导入真实历史数据" : "仅写入本地数据库"}
            onClick={() => {
              setOpen(true);
              setResult(null);
              setError("");
            }}
          >
            <Download size={14} />
            导入本地 JSON
          </button>
        }
      >
        <p className="muted small">
          {demo
            ? "演示空间禁止导入真实历史数据。请在正式工作空间导入。"
            : "导入飞书、企微或 GeoWriter 导出的历史问题、回答、来源、内容库和发布记录，仅写入本地数据库。"}
          无法确认品牌归属的记录会隔离，不计入业务指标。
        </p>
        <button
          className="text-button catalog-refresh"
          onClick={() => setShowQuarantine((v) => !v)}
        >
          <AlertTriangle size={14} />
          {showQuarantine ? "收起" : "查看"}隔离记录
          {quarantine.data?.length ? `（${quarantine.data.length}）` : ""}
        </button>
        {showQuarantine &&
          (quarantine.loading ? (
            <Loading />
          ) : quarantine.error ? (
            <ErrorNotice retry={quarantine.retry}>
              {quarantine.error}
            </ErrorNotice>
          ) : quarantine.data?.length ? (
            <div className="quarantine-list">
              {quarantine.data.map((q) => (
                <details key={q.id}>
                  <summary>
                    <strong>{q.error}</strong>
                    <span>
                      {q.source} · {q.record_type} · {date(q.created_at)}
                    </span>
                  </summary>
                  <p className="muted small">
                    来源标识：{q.external_id || "未知"}
                  </p>
                  <pre className="json-preview">
                    {JSON.stringify(q.payload, null, 2)}
                  </pre>
                </details>
              ))}
            </div>
          ) : (
            <Empty title="暂无隔离异常">
              无法安全归属或格式不完整的历史记录会显示在这里。
            </Empty>
          ))}
      </Section>
      {open && (
        <Modal
          title="导入历史 JSON"
          onClose={() => {
            if (!busy) setOpen(false);
          }}
        >
          <form className="detail-form" onSubmit={submit}>
            <p className="muted small">
              选择真实数据来源。保留未知字段与原始记录，不会补造采集批次，也不会写回远端表格。
            </p>
            <label>
              数据来源
              <select
                value={source}
                onChange={(e) => setSource(e.target.value)}
                disabled={busy}
              >
                <option value="feishu_v2">飞书 V2</option>
                <option value="feishu_v1">飞书 V1</option>
                <option value="wecom">企业微信</option>
                <option value="geo_article_writer">GeoWriter 文章与草稿任务</option>
                <option value="geo_writer_distribution">GeoWriter 分发任务</option>
              </select>
            </label>
            <label>
              JSON 文件
              <input
                type="file"
                accept=".json,application/json"
                required
                disabled={busy}
                onChange={(e) => setFile(e.target.files?.[0] || null)}
              />
            </label>
            <p className="field-help">
              文件结构：
              {'{ "questions": [], "observations": [], "sources": [], "assets": [], "publications": [] }'}
              。最大20MB。
            </p>
            {error && <ErrorNotice>{error}</ErrorNotice>}
            {result && (
              <div role="status" className="notice info">
                <div>
                  <strong>导入完成</strong>
                  <p>
                    新增 {result.created} · 更新 {result.updated} · 隔离{" "}
                    {result.quarantined}
                  </p>
                  {result.errors.length > 0 && (
                    <ul>
                      {result.errors.map((e, i) => (
                        <li key={i}>
                          {typeof e === "string" ? e : JSON.stringify(e)}
                        </li>
                      ))}
                    </ul>
                  )}
                </div>
              </div>
            )}
            <div className="modal-footer">
              <button
                className="button secondary"
                type="button"
                onClick={() => setOpen(false)}
                disabled={busy}
              >
                关闭
              </button>
              <button
                className="button primary"
                disabled={busy || !file}
                type="submit"
              >
                <Upload size={15} />
                {busy ? "正在导入…" : "开始导入"}
              </button>
            </div>
          </form>
        </Modal>
      )}
    </>
  );
}
