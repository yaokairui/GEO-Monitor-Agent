import { useRef, useState } from "react";
import {
  Check,
  CheckCircle2,
  Play,
  RefreshCw,
  ShieldCheck,
} from "lucide-react";
import { api, message } from "./api";
import { useResource } from "./hooks";
import { Badge, ErrorNotice, Loading, Modal } from "./ui";
import type {
  Batch,
  Brand,
  Capabilities,
  MonitorPayload,
  Preflight,
} from "./types";

function localDateTimeValue(date: Date): string {
  const local = new Date(date.getTime() - date.getTimezoneOffset() * 60_000);
  return local.toISOString().slice(0, 16);
}

export function MonitorDialog({
  brands,
  onClose,
  onStarted,
}: {
  brands: Brand[];
  onClose: () => void;
  onStarted: (batch: Batch) => void;
}) {
  const resource = useResource<Capabilities>("/capabilities");
  const [brandIds, setBrandIds] = useState<string[]>(brands.map((b) => b.id));
  const [platforms, setPlatforms] = useState<string[]>([]);
  const [scene, setScene] = useState("");
  const [mode, setMode] = useState("web");
  const [windowEndAt, setWindowEndAt] = useState("");
  const [syncRemoteOverride, setSyncRemoteOverride] = useState<boolean | null>(null);
  const [preflight, setPreflight] = useState<Preflight | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [removedPlatforms, setRemovedPlatforms] = useState<string[]>([]);
  const lock = useRef(false);
  const idempotency = useRef(crypto.randomUUID());
  const cap = resource.data;
  const syncRemote = syncRemoteOverride ?? Boolean(cap?.sync_default && !cap.demo);
  const reset = () => {
    setPreflight(null);
    setError("");
    idempotency.current = crypto.randomUUID();
  };
  const toggleBrand = (id: string) => {
    reset();
    setBrandIds((v) =>
      v.includes(id) ? v.filter((x) => x !== id) : [...v, id],
    );
  };
  const supports = (p: { modes: string[]; available?: boolean }) =>
    p.available !== false &&
    (mode === "mixed" ? p.modes.length > 0 : p.modes.includes(mode));
  const payload: MonitorPayload = {
    brand_ids: brandIds,
    platforms,
    ...(scene ? { scene } : {}),
    mode,
    sync_remote: syncRemote,
    ...(windowEndAt ? { window_end_at: new Date(windowEndAt).toISOString() } : {}),
  };
  const invalid =
    !brandIds.length || !platforms.length || !cap || !cap.questions_count;
  async function validate() {
    if (lock.current || invalid) return;
    lock.current = true;
    setBusy(true);
    setError("");
    try {
      const preflightPayload = { ...payload };
      delete preflightPayload.window_end_at;
      setPreflight(await api<Preflight>("/monitor/preflight", preflightPayload));
    } catch (e) {
      setError(message(e));
    } finally {
      lock.current = false;
      setBusy(false);
    }
  }
  async function start() {
    if (lock.current || !preflight?.ok || invalid) return;
    if (windowEndAt && new Date(windowEndAt).getTime() <= Date.now()) {
      setError("比较窗口结束时间须晚于当前时间。");
      return;
    }
    lock.current = true;
    setBusy(true);
    setError("");
    try {
      const batch = await api<Batch>("/batches", {
        ...payload,
        idempotency_key: idempotency.current,
      });
      onStarted(batch);
    } catch (e) {
      setError(message(e));
    } finally {
      lock.current = false;
      setBusy(false);
    }
  }
  async function refreshCatalog() {
    if (lock.current) return;
    lock.current = true;
    setBusy(true);
    setError("");
    try {
      await api("/catalog/refresh", {});
      resource.retry();
      reset();
    } catch (e) {
      setError(message(e));
    } finally {
      lock.current = false;
      setBusy(false);
    }
  }
  return (
    <Modal
      title="开始监测"
      onClose={() => {
        if (!busy) onClose();
      }}
    >
      <p className="modal-subtitle">选择本次监测范围，预检通过后再开始执行。</p>
      {resource.loading ? (
        <Loading />
      ) : resource.error ? (
        <ErrorNotice retry={resource.retry}>{resource.error}</ErrorNotice>
      ) : (
        cap && (
          <>
            {cap.demo && (
              <div className="notice warning">
                当前为演示模式，本次仅生成隔离的模拟样本。
              </div>
            )}
            <fieldset disabled={busy}>
              <legend>
                品牌范围 <span>可多选</span>
              </legend>
              <div className="choices">
                <button
                  className={`choice ${brandIds.length === brands.length ? "selected" : ""}`}
                  aria-pressed={brandIds.length === brands.length}
                  onClick={() => {
                    reset();
                    setBrandIds(brands.map((b) => b.id));
                  }}
                >
                  全部品牌 · {brandIds.length === brands.length ? "已选" : "选择全部"}
                </button>
                {brands.map((b) => (
                  <button
                    key={b.id}
                    className={`choice ${brandIds.includes(b.id) ? "selected" : ""}`}
                    aria-pressed={brandIds.includes(b.id)}
                    onClick={() => toggleBrand(b.id)}
                  >
                    {b.name}
                  </button>
                ))}
              </div>
            </fieldset>
            <fieldset disabled={busy}>
              <legend>
                平台范围 <span>可多选</span>
              </legend>
              <div className="choices">
                {cap.platforms.map((p) => (
                  <button
                    key={p.name}
                    title={
                      !supports(p)
                        ? p.reason || "当前模式不支持此平台"
                        : p.modes
                            .map((m) => (m === "web" ? "网页" : "API"))
                            .join(" / ")
                    }
                    disabled={!supports(p)}
                    aria-pressed={platforms.includes(p.name)}
                    className={`choice platform-choice ${platforms.includes(p.name) ? "selected" : ""}`}
                    onClick={() => {
                      reset();
                      setPlatforms((v) =>
                        v.includes(p.name)
                          ? v.filter((x) => x !== p.name)
                          : [...v, p.name],
                      );
                    }}
                  >
                    <span className="platform-mark">
                      {p.name.slice(0, 1).toUpperCase()}
                    </span>
                    {p.name}
                    {platforms.includes(p.name) && <Check size={13} />}
                  </button>
                ))}
              </div>
              {cap.platforms.filter((p) => p.available === false || !supports(p)).map((p) => (
                <p className="unavailable-platform" key={"reason-" + p.name}>
                  <strong>{p.name}</strong>：{p.available === false ? p.reason || "平台不可用" : "不支持" + (mode === "api" ? " API" : "网页") + "采集模式"}
                </p>
              ))}
              {removedPlatforms.length > 0 && <div className="notice warning compact-notice">切换采集模式后已取消不兼容平台：{removedPlatforms.join("、")}。请重新确认平台范围。</div>}
              <p className="field-help">已选平台会分别执行运行条件预检，并显示网页登录或 API 配置状态。</p>
            </fieldset>
            <fieldset disabled={busy}>
              <legend>
                问题集{" "}
                <span>来自当前问题库 · {cap.questions_count} 个问题</span>
              </legend>
              <div className="choices">
                <button
                  className={`choice ${!scene ? "selected" : ""}`}
                  aria-pressed={!scene}
                  onClick={() => {
                    reset();
                    setScene("");
                  }}
                >
                  全部场景
                </button>
                {cap.scenes.map((s) => (
                  <button
                    key={s}
                    className={`choice ${scene === s ? "selected" : ""}`}
                    aria-pressed={scene === s}
                    onClick={() => {
                      reset();
                      setScene(s);
                    }}
                  >
                    {s}
                  </button>
                ))}
              </div>
              {!cap.questions_count && (
                <p className="field-help">
                  本地问题库为空，请先刷新问题库，再选择监测范围。
                </p>
              )}
              <button
                className="text-button catalog-refresh"
                onClick={refreshCatalog}
                disabled={busy}
              >
                <RefreshCw size={13} />
                刷新远端问题库
              </button>
              {cap.source_error && (
                <ErrorNotice>{cap.source_error}</ErrorNotice>
              )}
            </fieldset>
            <fieldset disabled={busy}>
              <legend>采集模式</legend>
              <div className="choices">
                {[
                  ["web", "网页采集"],
                  ["api", "API 采集"],
                  ["mixed", "混合模式"],
                ].map(([m, name]) => (
                  <button
                    key={m}
                    className={`choice ${mode === m ? "selected" : ""}`}
                    aria-pressed={mode === m}
                    disabled={
                      !cap.platforms.some(
                        (p) =>
                          p.available !== false &&
                          (m === "mixed"
                            ? p.modes.length > 0
                            : p.modes.includes(m)),
                      )
                    }
                    onClick={() => {
                      reset();
                      setMode(m);
                      setPlatforms((v) => {
                        const keep = v.filter((n) =>
                          cap.platforms.some(
                            (p) =>
                              p.name === n &&
                              p.available !== false &&
                              (m === "mixed"
                                ? p.modes.length > 0
                                : p.modes.includes(m)),
                          ),
                        );
                        setRemovedPlatforms(v.filter((n) => !keep.includes(n)));
                        return keep;
                      });
                    }}
                  >
                    {name}
                  </button>
                ))}
              </div>
            </fieldset>
            <fieldset disabled={busy}>
              <legend>比较窗口 <span>可选</span></legend>
              <label className="field-label" htmlFor="monitor-window-end-at">
                窗口结束时间
              </label>
              <input
                id="monitor-window-end-at"
                type="datetime-local"
                min={localDateTimeValue(new Date(Date.now() + 60_000))}
                value={windowEndAt}
                onChange={(event) => {
                  reset();
                  setWindowEndAt(event.target.value);
                }}
              />
              <p className="field-help">
                填写后，本次监测会建立可用于后续机会对比的窗口；留空则按普通监测执行。时间按本机时区转换。
              </p>
            </fieldset>
            <fieldset disabled={busy || cap.demo} className="sync-policy">
              <legend>结果同步</legend>
              <label className="sync-toggle">
                <input
                  type="checkbox"
                  checked={syncRemote}
                  disabled={cap.demo}
                  onChange={(event) => {
                    reset();
                    setSyncRemoteOverride(event.target.checked);
                  }}
                />
                <span>同步飞书/企微</span>
              </label>
              <p className="field-help">
                {cap.demo
                  ? "演示批次不会写入远端系统。"
                  : syncRemote
                  ? `采集完成后写入：${cap.sync_target?.system || cap.sync_targets?.join("、") || "未配置目标系统"}（${cap.sync_target?.document || "目标文档未配置"} · ${cap.sync_target?.record_table || "监测表未配置"} / ${cap.sync_target?.source_table || "信源表未配置"}）${cap.sync_target?.configured === false ? "；目标表格配置不完整，需先修复" : "；可在监测记录查看同步状态。"}`
                  : "本地试采：回答、来源与诊断保存到本地 SQLite，不调用远端写入接口。"}
              </p>
            </fieldset>
            {preflight && (
              <div
                className={`preflight ${preflight.ok ? "passed" : "not-passed"}`}
                aria-live="polite"
              >
                <div className="inline">
                  {preflight.ok ? (
                    <CheckCircle2 size={18} />
                  ) : (
                    <ShieldCheck size={18} />
                  )}
                  <strong>
                    {preflight.ok
                      ? `预检通过 · ${preflight.question_count} 个品牌问题项 · ${preflight.planned} 个平台作业`
                      : "预检未通过"}
                  </strong>
                  <Badge value={mode} />
                </div>
                {preflight.errors.map((e, i) => (
                  <p key={i}>{e}</p>
                ))}
                {preflight.warnings.map((w, i) => (
                  <p key={i}>{w}</p>
                ))}
                <div className="preflight-platforms">
                  {preflight.platforms.map((p) => (
                    <div className={`preflight-platform ${p.available ? "ready" : "blocked"}`} key={p.name}>
                      <strong>{p.name}</strong><span>{p.channel === "api" ? "API" : "网页"} · {p.planned} 个作业</span>
                      <b>{p.available ? "可运行" : "未就绪"}</b>
                      {!p.available && <small>{p.reason}</small>}
                    </div>
                  ))}
                </div>
              </div>
            )}
            {error && <ErrorNotice>{error}</ErrorNotice>}
            <div className="modal-footer">
              <button
                className="button secondary"
                onClick={onClose}
                disabled={busy}
              >
                取消
              </button>
              <button
                className={
                  preflight?.ok ? "button secondary" : "button primary"
                }
                disabled={busy || invalid}
                onClick={validate}
              >
                <ShieldCheck size={16} />
                {busy ? "处理中…" : "检查运行条件"}
              </button>
              {preflight?.ok && (
                <button
                  className="button primary"
                  disabled={busy || invalid}
                  onClick={start}
                >
                  <Play size={15} fill="currentColor" />
                  {busy ? "正在创建…" : "开始执行"}
                </button>
              )}
            </div>
          </>
        )
      )}
    </Modal>
  );
}
