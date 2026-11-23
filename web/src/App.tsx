import { useEffect, useRef, useState } from "react";
import {
  Activity,
  ArrowUpRight,
  ChartNoAxesCombined,
  CheckSquare2,
  ChevronDown,
  Clock3,
  FolderOpen,
  House,
  Menu,
  MessageSquareText,
  Play,
  RefreshCw,
  StopCircle,
  Sparkles,
  X,
  Globe2,
  Split,
} from "lucide-react";
import { api, message, query } from "./api";
import { Brands } from "./Brands";
import { ContentStrategy } from "./ContentStrategy";
import { useResource } from "./hooks";
import { IssueDetail, IssueGroupDetail, Issues } from "./Issues";
import { MonitorDialog } from "./MonitorDialog";
import { OptimizationUnits } from "./OptimizationUnits";
import { GrowthOpportunities } from "./GrowthOpportunities";
import { Overview } from "./Overview";
import { StartupHelp } from "./StartupHelp";
import { BatchDetail, BatchProgress, Records } from "./Records";
import { TaskDetail, Tasks } from "./Tasks";
import { WebsiteSEO } from "./WebsiteSEO";
import { BrandName, date, ErrorNotice, Loading } from "./ui";
import type { Batch, Brand, Overview as OverviewData } from "./types";
const navigation = [
  { id: "overview", name: "首页", icon: House },
  { id: "records", name: "监测记录", icon: Clock3 },
  { id: "issues", name: "问题与建议", icon: MessageSquareText },
  { id: "growth", name: "增长机会", icon: Sparkles },
  { id: "tasks", name: "任务管理", icon: CheckSquare2 },
  { id: "units", name: "优化单元", icon: Split },
  { id: "brands", name: "品牌资料", icon: FolderOpen },
  { id: "content", name: "内容策略", icon: Sparkles },
  {
    id: "website-seo",
    name: "官网 SEO / GEO",
    icon: Globe2,
    group: "官网优化",
  },
];
const validPage = (p: string) =>
  navigation.some((n) => n.id === p) ? p : "overview";
export default function App() {
  const [page, setPage] = useState(() => validPage(location.hash.slice(1)));
  const [brandId, setBrandId] = useState("");
  const [refresh, setRefresh] = useState(0);
  const [monitor, setMonitor] = useState(false);
  const [issue, setIssue] = useState("");
  const [issueGroup, setIssueGroup] = useState<string[]>([]);
  const [task, setTask] = useState("");
  const [batchDetail, setBatchDetail] = useState("");
  const [mobileOpen, setMobileOpen] = useState(false);
  const menuButtonRef = useRef<HTMLButtonElement>(null);
  const closeNavigationRef = useRef<HTMLButtonElement>(null);
  const [toast, setToast] = useState("");
  const [batch, setBatch] = useState<Batch | null>(null);
  const [pollError, setPollError] = useState("");
  const [stopRequested, setStopRequested] = useState(false);
  const brandsResource = useResource<Brand[]>("/brands");
  const health = useResource<{ demo: boolean; worker_alive: boolean }>(
    "/health",
    refresh,
  );
  const overview = useResource<OverviewData>(
    `/overview${query({ brand_id: brandId })}`,
    refresh,
  );
  const brands = brandsResource.data || [];
  const reload = () => setRefresh((v) => v + 1);
  const notify = (text: string) => setToast(text);
  function navigate(p: string) {
    setPage(validPage(p));
    location.hash = p;
    setMobileOpen(false);
  }
  useEffect(() => {
    const listener = () => setPage(validPage(location.hash.slice(1)));
    window.addEventListener("hashchange", listener);
    return () => window.removeEventListener("hashchange", listener);
  }, []);
  useEffect(() => {
    const viewport = window.matchMedia("(max-width: 760px)");
    const closeOnDesktop = () => {
      if (!viewport.matches) setMobileOpen(false);
    };
    viewport.addEventListener("change", closeOnDesktop);
    return () => viewport.removeEventListener("change", closeOnDesktop);
  }, []);
  useEffect(() => {
    if (!mobileOpen) return;
    const trigger = menuButtonRef.current;
    closeNavigationRef.current?.focus();
    const dismiss = (event: KeyboardEvent) => {
      if (
        event.key === "Escape" &&
        !event.defaultPrevented &&
        !document.querySelector("dialog[open]")
      ) {
        event.preventDefault();
        setMobileOpen(false);
      }
    };
    window.addEventListener("keydown", dismiss);
    return () => {
      window.removeEventListener("keydown", dismiss);
      if (trigger?.getClientRects().length) trigger.focus();
    };
  }, [mobileOpen]);
  useEffect(() => {
    if (!toast) return;
    const timer = setTimeout(() => setToast(""), 6000);
    return () => clearTimeout(timer);
  }, [toast]);
  useEffect(() => {
    let active = true;
    api<Batch[]>("/batches")
      .then((rows) => {
        if (active)
          setBatch(
            rows.find((b) => ["queued", "running"].includes(b.status)) || null,
          );
      })
      .catch((e) => {
        if (active) setPollError(message(e));
      });
    return () => {
      active = false;
    };
  }, []);
  const batchId = batch?.id;
  const running = !!batch && ["queued", "running"].includes(batch.status);
  useEffect(() => {
    setStopRequested(false);
  }, [batchId]);
  async function stopMonitoring() {
    if (!batchId || stopRequested) return;
    setStopRequested(true);
    try {
      const next = await api<Batch>(
        `/batches/${encodeURIComponent(batchId)}/interrupt`,
        {},
      );
      setBatch(next);
      setToast(
        next.status === "interrupted"
          ? "监测已停止，尚未执行的任务已取消"
          : "已请求停止；当前平台请求结束后将停止后续任务",
      );
    } catch (e) {
      setStopRequested(false);
      setToast(`停止监测失败：${message(e)}`);
    }
  }
  useEffect(() => {
    if (!batchId || !running) return;
    let active = true;
    let timer: ReturnType<typeof setTimeout>;
    const poll = async () => {
      try {
        const next = await api<Batch>(
          `/batches/${encodeURIComponent(batchId)}`,
        );
        if (!active) return;
        setPollError("");
        setBatch(next);
        if (!["queued", "running"].includes(next.status)) {
          setRefresh((v) => v + 1);
          setToast(
            `监测批次已结束：完成 ${next.completed} / ${next.planned}，失败 ${next.failed}`,
          );
        } else timer = setTimeout(poll, 2000);
      } catch (e) {
        if (active) {
          setPollError(message(e));
          timer = setTimeout(poll, 5000);
        }
      }
    };
    timer = setTimeout(poll, 1200);
    return () => {
      active = false;
      clearTimeout(timer);
    };
  }, [batchId, running]);
  return (
    <div className="app">
      <aside
        id="primary-navigation"
        className={`sidebar ${mobileOpen ? "mobile-open" : ""}`}
      >
        <a
          href="#overview"
          className="logo"
          onClick={() => navigate("overview")}
        >
          <span className="logo-icon">
            <ChartNoAxesCombined size={24} strokeWidth={2.7} />
          </span>
          <span>
            <strong>GEO Monitor</strong>
            <small>本地优先的 GEO 运营工作台</small>
          </span>
        </a>
        <button
          ref={closeNavigationRef}
          className="mobile-close icon-button"
          onClick={() => setMobileOpen(false)}
          aria-label="关闭导航"
        >
          <X size={20} />
        </button>
        <nav aria-label="主导航">
          {navigation.map((n) => (
            <div key={n.id}>
              {n.group && <div className="nav-group-label">{n.group}</div>}
              <button
                className={`nav-item ${page === n.id ? "active" : ""}`}
                aria-current={page === n.id ? "page" : undefined}
                onClick={() => navigate(n.id)}
              >
                <n.icon size={20} />
                {n.name}
              </button>
            </div>
          ))}
        </nav>
        <div className="sidebar-footer">
          <span className="local-dot" />
          本地工作空间<small>监测 · 证据 · 行动 · 复测</small>
          <div className="sidebar-motto">
            让品牌事实
            <br />
            被准确看见
            <ArrowUpRight size={18} />
          </div>
        </div>
      </aside>
      {mobileOpen && (
        <button
          className="nav-backdrop"
          onClick={() => setMobileOpen(false)}
          aria-label="收起导航"
        />
      )}
      <div className="workspace">
        <header className="topbar">
          <button
            ref={menuButtonRef}
            className="icon-button mobile-menu"
            aria-label="打开导航"
            aria-controls="primary-navigation"
            aria-expanded={mobileOpen}
            onClick={() => setMobileOpen(true)}
          >
            <Menu size={21} />
          </button>
          <label className="brand-select">
            <span className="sr-only">品牌范围</span>
            <ChartNoAxesCombined size={19} />
            <select
              value={brandId}
              onChange={(e) => setBrandId(e.target.value)}
            >
              <option value="">全部品牌（{brands.length}）</option>
              {brands.map((b) => (
                <option value={b.id} key={b.id}>
                  {b.name}
                </option>
              ))}
            </select>
            <ChevronDown size={15} />
          </label>
          <div className="brand-pills">
            {brands.map((b) => (
              <button
                key={b.id}
                className={brandId === b.id ? "active" : ""}
                onClick={() => setBrandId(brandId === b.id ? "" : b.id)}
                aria-pressed={brandId === b.id}
              >
                <BrandName id={b.id} brands={brands} />
              </button>
            ))}
          </div>
          <div className="last-monitor">
            <Clock3 size={18} />
            <span>
              最近监测时间
              <small>{date(overview.data?.last_monitored_at)}</small>
            </span>
          </div>
          {running ? (
            <button
              className="button danger start-monitor stop-monitor"
              disabled={stopRequested}
              onClick={stopMonitoring}
              aria-label="停止当前监测"
              title="停止当前监测"
            >
              <StopCircle size={16} />
              {stopRequested ? "正在停止…" : "停止监测"}
            </button>
          ) : (
            <button
              className="button primary start-monitor"
              disabled={!brands.length}
              onClick={() => setMonitor(true)}
            >
              <Play size={16} fill="currentColor" />
              开始监测
            </button>
          )}
        </header>
        <main id="main-content" className="content">
          {health.data?.demo && (
            <div className="demo-banner">
              <Activity size={17} />
              <strong>演示工作空间</strong>
              <span>仅展示隔离的模拟数据，不代表品牌真实表现。</span>
            </div>
          )}
          {health.data && !health.data.worker_alive && (
            <div className="notice warning">
              <Activity size={18} />
              <div className="worker-notice-body">
                <strong>执行器离线</strong> ·
                新建监测会排队等待，恢复执行器后才能开始采集。
                <StartupHelp topic="worker" demo={health.data.demo} />
              </div>
            </div>
          )}
          {health.error && (
            <ErrorNotice retry={health.retry}>{health.error}</ErrorNotice>
          )}
          {batch && (
            <BatchProgress
              batch={batch}
              onDetail={() => setBatchDetail(batch.id)}
            />
          )}{" "}
          {pollError && <ErrorNotice>{pollError}</ErrorNotice>}
          {brandsResource.loading ? (
            <Loading />
          ) : brandsResource.error ? (
            <ErrorNotice retry={brandsResource.retry}>
              {brandsResource.error}
            </ErrorNotice>
          ) : (
            <>
              {page === "overview" && (
                <Overview
                  demo={health.data?.demo}
                  brandId={brandId}
                  brands={brands}
                  refresh={refresh}
                  navigate={navigate}
                  onIssue={setIssue}
                  onIssueGroup={setIssueGroup}
                  onMonitor={() => setMonitor(true)}
                  onSelectBrand={setBrandId}
                  onBatch={setBatchDetail}
                />
              )}{" "}
              {page === "records" && (
                <Records
                  brandId={brandId}
                  brands={brands}
                  refresh={refresh}
                  onBatch={setBatchDetail}
                />
              )}{" "}
              {page === "issues" && (
                <Issues
                  brandId={brandId}
                  brands={brands}
                  refresh={refresh}
                  onIssue={setIssue}
                  onIssueGroup={setIssueGroup}
                  onRefresh={reload}
                  notify={notify}
                />
              )}{" "}
              {page === "growth" && (
                <GrowthOpportunities
                  brandId={brandId}
                  brands={brands}
                  refresh={refresh}
                  onRefresh={reload}
                  notify={notify}
                  onSelectBrand={setBrandId}
                />
              )} {page === "tasks" && (
                <Tasks
                  brandId={brandId}
                  brands={brands}
                  refresh={refresh}
                  onDetail={setTask}
                />
              )}{" "}
              {page === "units" && (
                <OptimizationUnits
                  brandId={brandId}
                  brands={brands}
                  notify={notify}
                />
              )}{" "}
              {page === "brands" && (
                <Brands
                  demo={health.data?.demo || false}
                  brandId={brandId}
                  brands={brands}
                  refresh={refresh}
                  onRefresh={reload}
                  notify={notify}
                />
              )}
              {page === "content" && (
                <ContentStrategy
                  brandId={brandId}
                  brands={brands}
                  refresh={refresh}
                  demo={health.data?.demo || false}
                  onTask={setTask}
                  notify={notify}
                />
              )}
              {page === "website-seo" && (
                <WebsiteSEO
                  brandId={brandId}
                  brands={brands}
                  onTask={(id) => {
                    setTask(id);
                    reload();
                  }}
                  notify={notify}
                />
              )}
            </>
          )}
          <footer className="content-footer">
            <span>
              <span className="local-dot" />
              数据保存在本地 · 所有行动由人工审核
            </span>
            <button className="text-button" onClick={reload}>
              <RefreshCw size={13} />
              刷新数据
            </button>
          </footer>
        </main>
      </div>
      {monitor && (
        <MonitorDialog
          brands={brands}
          onClose={() => setMonitor(false)}
          onStarted={(b) => {
            setBatch(b);
            setMonitor(false);
            reload();
            notify("监测批次已创建，进度将自动更新");
          }}
        />
      )}
      {issue && (
        <IssueDetail
          id={issue}
          brandId={brandId}
          brands={brands}
          onClose={() => setIssue("")}
          onBatch={(id) => {
            setIssue("");
            setBatchDetail(id);
          }}
          onTask={(id) => {
            setIssue("");
            setTask(id);
            reload();
          }}
        />
      )}
      {issueGroup.length > 0 && (
        <IssueGroupDetail
          ids={issueGroup}
          brandId={brandId}
          brands={brands}
          onClose={() => setIssueGroup([])}
          onIssue={(id) => {
            setIssueGroup([]);
            setIssue(id);
          }}
        />
      )}
      {task && (
        <TaskDetail
          id={task}
          brands={brands}
          onClose={() => setTask("")}
          onRefresh={reload}
          notify={notify}
        />
      )}{" "}
      {batchDetail && (
        <BatchDetail
          key={batchDetail}
          onRetried={(next) => {
            setBatch(next);
            setBatchDetail(next.id);
            notify("重试批次已创建，进度将自动更新");
          }}
          id={batchDetail}
          onClose={() => setBatchDetail("")}
          refresh={reload}
        />
      )}{" "}
      {toast && (
        <div className="toast" role="status">
          {toast}
          <button
            aria-label="关闭通知"
            className="icon-button"
            onClick={() => setToast("")}
          >
            <X size={16} />
          </button>
        </div>
      )}
    </div>
  );
}
