import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { MonitorDialog } from "./MonitorDialog";
const brands = [
  { id: "hongdetang", name: "弘德堂", color: "#2670f3" },
  { id: "hepu", name: "赫璞 HEPU", color: "#059669" },
];
const cap = {
  platforms: [
    { name: "deepseek", modes: ["web", "api"], available: true },
    { name: "doubao", modes: ["web"], available: true },
    { name: "kimi", modes: ["api"], available: false, reason: "缺少API配置" },
  ],
  scenes: ["真实场景"],
  questions_count: 2,
  source_status: "local",
  sync_targets: ["企微"],
  sync_default: true,
  sync_target: { system: "企业微信", document: "GEO运营表", record_table: "监测记录", source_table: "信源明细" },
  demo: false,
};
function mockFetch() {
  const fetcher = vi.fn(async (input: string | URL | Request, _init?: RequestInit) => {
    void _init;
    const path = String(input);
    if (path.endsWith("/capabilities"))
      return new Response(JSON.stringify(cap));
    if (path.endsWith("/monitor/preflight"))
      return new Response(
        JSON.stringify({
          ok: true,
          question_count: 2,
          planned: 2,
          planned_by_platform: { deepseek: 2 },
          warnings: [],
          errors: [],
          platforms: [{ name: "deepseek", available: true, channel: "web", planned: 2, reason: "" }],
        }),
      );
    if (path.endsWith("/batches"))
      return new Response(
        JSON.stringify({
          id: "batch-1",
          status: "queued",
          planned: 2,
          completed: 0,
          failed: 0,
        }),
      );
    return new Response("{}");
  });
  vi.stubGlobal("fetch", fetcher);
  return fetcher;
}
describe("监测配置", () => {
  it("仅展示真实场景并禁用不可用组合，切换模式清除不受支持的平台", async () => {
    mockFetch();
    const user = userEvent.setup();
    render(
      <MonitorDialog brands={brands} onClose={() => {}} onStarted={() => {}} />,
    );
    await screen.findByRole("button", { name: "真实场景" });
    expect(screen.queryByRole("button", { name: "产品推荐" })).toBeNull();
    const unavailable = screen.getByRole("button", {
      name: /kimi/,
    }) as HTMLButtonElement;
    expect(unavailable.disabled).toBe(true);
    await user.click(screen.getByRole("button", { name: /doubao/ }));
    await user.click(screen.getByRole("button", { name: "API 采集" }));
    const webOnly = screen.getByRole("button", {
      name: /doubao/,
    }) as HTMLButtonElement;
    expect(webOnly.disabled).toBe(true);
    expect(webOnly.getAttribute("aria-pressed")).toBe("false");
    expect(
      (
        screen.getByRole("button", {
          name: "检查运行条件",
        }) as HTMLButtonElement
      ).disabled,
    ).toBe(true);
  });
  it("先预检再创建持久批次，并阻止重复提交", async () => {
    const fetcher = mockFetch();
    const started = vi.fn();
    const user = userEvent.setup();
    render(
      <MonitorDialog brands={brands} onClose={() => {}} onStarted={started} />,
    );
    await user.click(await screen.findByRole("button", { name: /deepseek/ }));
    const sync = screen.getByRole("checkbox", { name: "同步飞书/企微" });
    expect((sync as HTMLInputElement).checked).toBe(true);
    expect(screen.getByText(/企业微信（GEO运营表 · 监测记录 \/ 信源明细）/)).toBeTruthy();
    await user.click(sync);
    expect(screen.getByText(/本地试采：回答、来源与诊断保存到本地 SQLite/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "开始执行" })).toBeNull();
    await user.click(screen.getByRole("button", { name: "检查运行条件" }));
    await screen.findByText(/^预检通过 ·/);
    expect(screen.getByText("预检通过 · 2 个品牌问题项 · 2 个平台作业")).toBeTruthy();
    expect(screen.getAllByText("deepseek").length).toBeGreaterThan(1);
    const start = screen.getByRole("button", { name: "开始执行" });
    fireEvent.click(start);
    fireEvent.click(start);
    await waitFor(() => expect(started).toHaveBeenCalledTimes(1));
    const requests = fetcher.mock.calls.filter((call) =>
      String(call[0]).endsWith("/batches"),
    );
    expect(requests).toHaveLength(1);
    expect(JSON.parse(String(requests[0][1]?.body)).sync_remote).toBe(false);
  });
  it("开启同步时显示目标系统并把策略交给后端", async () => {
    const fetcher = mockFetch();
    const user = userEvent.setup();
    render(<MonitorDialog brands={brands} onClose={() => {}} onStarted={() => {}} />);
    await user.click(await screen.findByRole("button", { name: /deepseek/ }));
    expect((screen.getByRole("checkbox", { name: "同步飞书/企微" }) as HTMLInputElement).checked).toBe(true);
    expect(screen.getByText(/采集完成后写入：企业微信/)).toBeTruthy();
    await user.click(screen.getByRole("button", { name: "检查运行条件" }));
    await screen.findByText(/^预检通过 ·/);
    await user.click(screen.getByRole("button", { name: "开始执行" }));
    await waitFor(() => expect(fetcher.mock.calls.some((call) =>
      String(call[0]).endsWith("/batches") && JSON.parse(String(call[1]?.body)).sync_remote === true,
    )).toBe(true));
  });
  it("修改范围会使先前预检失效", async () => {
    mockFetch();
    const user = userEvent.setup();
    render(
      <MonitorDialog brands={brands} onClose={() => {}} onStarted={() => {}} />,
    );
    await user.click(await screen.findByRole("button", { name: /deepseek/ }));
    await user.click(screen.getByRole("button", { name: "检查运行条件" }));
    await screen.findByText(/^预检通过 ·/);
    await user.click(screen.getByRole("button", { name: "真实场景" }));
    expect(screen.queryByRole("button", { name: "开始执行" })).toBeNull();
  });
});
