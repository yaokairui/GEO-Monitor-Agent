import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { BatchDetail, ObservationDetail, Records } from "./Records";
import type { Batch, Observation } from "./types";
const brands = [{ id: "hongdetang", name: "弘德堂", color: "#2670f3" }];
const failed: Batch = {
  id: "b1",
  status: "partial",
  planned: 2,
  completed: 1,
  failed: 1,
  created_at: "2026-10-24T12:00:00Z",
  brand_ids: ["hongdetang"],
  platforms: ["DeepSeek"],
  mode: "web",
  parent_batch_id: "parent-b",
  jobs: [
    {
      id: "j1",
      platform: "DeepSeek",
      status: "failed",
      attempts: 3,
      error: "回答未完成",
    },
  ],
};
describe("批次重试与记录筛选", () => {
  it("允许单独确认信源归属而保留未核实的引用状态", async () => {
    const observation: Observation = {
      id: "o1", brand_id: "hongdetang", question: "弘德堂服务", platform: "DeepSeek",
      answer: "弘德堂提供相关服务。", status: "completed", channel: "web", collected_at: "2026-10-27T00:00:00Z",
      evidence: [{ id: "e1", url: "https://www.douyin.com/video/123", title: "弘德堂视频", kind: "candidate", verification_status: "unverified" }],
    };
    vi.stubGlobal("fetch", vi.fn(async (input: string | URL | Request) =>
      String(input).includes("/observations/o1") ? new Response(JSON.stringify(observation)) : new Response("[]"),
    ));
    const user = userEvent.setup();
    render(<ObservationDetail id="o1" onClose={() => {}} />);
    await user.click(await screen.findByRole("button", { name: "人工核验与标注" }));
    await user.selectOptions(screen.getByLabelText("核验对象"), "evidence");
    expect(screen.getByLabelText("来源归属")).toBeTruthy();
    expect(screen.getByText(/归属已确认与引用核验是两件事/)).toBeTruthy();
  });

  it("只提交一次重试，带幂等键并将排队的新批次交给父页面", async () => {
    const next = {
      ...failed,
      id: "b2",
      parent_batch_id: "b1",
      status: "queued",
      completed: 0,
      failed: 0,
      planned: 1,
    };
    let resolveRetry: (response: Response) => void = () => {};
    const fetcher = vi.fn(async (_path: string, init?: RequestInit) =>
      init?.method === "POST"
        ? new Promise<Response>((resolve) => {
            resolveRetry = resolve;
          })
        : new Response(JSON.stringify(failed)),
    );
    vi.stubGlobal("fetch", fetcher);
    const refresh = vi.fn();
    const onRetried = vi.fn();
    render(
      <BatchDetail
        id="b1"
        onClose={() => {}}
        refresh={refresh}
        onRetried={onRetried}
      />,
    );
    const button = await screen.findByRole("button", {
      name: "重试未完成采集",
    });
    expect(screen.getByText("parent-b")).toBeTruthy();
    expect(screen.getByRole("cell", { name: "3" })).toBeTruthy();
    fireEvent.click(button);
    fireEvent.click(button);
    expect(
      fetcher.mock.calls.filter(([, init]) => init?.method === "POST"),
    ).toHaveLength(1);
    const call = fetcher.mock.calls.find(([, init]) => init?.method === "POST");
    expect(call?.[0]).toBe("/api/batches/b1/retry");
    expect(JSON.parse(String(call?.[1]?.body)).idempotency_key).toEqual(
      expect.any(String),
    );
    resolveRetry(new Response(JSON.stringify(next)));
    await waitFor(() =>
      expect(onRetried).toHaveBeenCalledExactlyOnceWith(next),
    );
    expect(refresh).toHaveBeenCalledTimes(1);
  });
  it("重试失败保留后端中文错误并恢复按钮", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (_path: string, init?: RequestInit) =>
        init?.method === "POST"
          ? new Response(
              JSON.stringify({
                detail: "没有可安全重试的采集作业，远端同步状态尚未确认",
              }),
              { status: 422 },
            )
          : new Response(JSON.stringify(failed)),
      ),
    );
    const user = userEvent.setup();
    const onRetried = vi.fn();
    render(
      <BatchDetail
        id="b1"
        onClose={() => {}}
        refresh={() => {}}
        onRetried={onRetried}
      />,
    );
    await user.click(
      await screen.findByRole("button", { name: "重试未完成采集" }),
    );
    await screen.findByText("没有可安全重试的采集作业，远端同步状态尚未确认");
    expect(
      (
        screen.getByRole("button", {
          name: "重试未完成采集",
        }) as HTMLButtonElement
      ).disabled,
    ).toBe(false);
    expect(onRetried).not.toHaveBeenCalled();
  });
  it("筛选一个平台后仍能直接切换其他平台", async () => {
    const base = {
      brand_id: "hongdetang",
      answer: "有效回答",
      status: "completed",
      channel: "web",
      collected_at: "2026-10-24T12:00:00Z",
    };
    const observations: Observation[] = [
      { ...base, id: "o1", question: "问题一", platform: "DeepSeek" },
      { ...base, id: "o2", question: "问题二", platform: "豆包" },
    ];
    vi.stubGlobal(
      "fetch",
      vi.fn(
        async (path: string) =>
          new Response(
            JSON.stringify(
              path.startsWith("/api/observations") ? observations : [],
            ),
          ),
      ),
    );
    const user = userEvent.setup();
    render(
      <Records brandId="" brands={brands} refresh={0} onBatch={() => {}} />,
    );
    await screen.findByRole("button", { name: "问题一" });
    const select = screen.getByLabelText("筛选平台");
    await user.selectOptions(select, "DeepSeek");
    expect(screen.queryByRole("button", { name: "问题二" })).toBeNull();
    expect(screen.getByRole("option", { name: "豆包" })).toBeTruthy();
    await user.selectOptions(select, "豆包");
    expect(screen.getByRole("button", { name: "问题二" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: "问题一" })).toBeNull();
    expect(screen.getByRole("option", { name: "DeepSeek" })).toBeTruthy();
  });
});
