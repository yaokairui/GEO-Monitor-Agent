import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { TaskDetail } from "./Tasks";
import type { Task } from "./types";
const brands = [{ id: "hongdetang", name: "弘德堂", color: "#2670f3" }];
const initial: Task = {
  id: "t1",
  brand_id: "hongdetang",
  diagnosis_id: "d1",
  title: "补全规格资料",
  action_type: "improve_product",
  status: "pending_review",
  priority: "medium",
  acceptance: "核对已验证规格",
  version: 3,
  fact_gate: "clear",
  created_at: "2026-10-24T12:00:00Z",
  events: [],
};
describe("任务审核", () => {
  it("审核请求绑定当前版本，版本冲突明确提示并重新读取任务", async () => {
    let gets = 0;
    const fetcher = vi.fn(async (input: string, init?: RequestInit) => {
      if (input.startsWith("/api/facts")) return new Response("[]");
      if (init?.method === "POST")
        return new Response(
          JSON.stringify({ detail: "任务版本已变化，请刷新后重新审核" }),
          { status: 409 },
        );
      gets++;
      return new Response(JSON.stringify(initial));
    });
    vi.stubGlobal("fetch", fetcher);
    const user = userEvent.setup();
    render(
      <TaskDetail
        id="t1"
        brands={brands}
        onClose={() => {}}
        onRefresh={() => {}}
        notify={() => {}}
      />,
    );
    await user.selectOptions(
      await screen.findByLabelText("下一状态"),
      "approved",
    );
    await user.type(
      screen.getByLabelText("审核或变更理由"),
      "已逐条核对事实来源",
    );
    await user.click(screen.getByRole("button", { name: "确认状态变更" }));
    await screen.findByText("任务版本已变化，请刷新后重新审核");
    const call = fetcher.mock.calls.find(([, init]) => init?.method === "POST");
    expect(JSON.parse(String(call?.[1]?.body))).toEqual({
      status: "approved",
      reason: "已逐条核对事实来源",
      version: 3,
    });
    await waitFor(() => expect(gets).toBeGreaterThan(1));
  });
  it("事实阻塞的内容任务不可批准或导出Writer任务包", async () => {
    const fetcher = vi.fn(
      async (input: string) =>
        new Response(
          JSON.stringify(
            input.startsWith("/api/facts")
              ? []
              : { ...initial, fact_gate: "blocked" },
          ),
        ),
    );
    vi.stubGlobal("fetch", fetcher);
    const user = userEvent.setup();
    render(
      <TaskDetail
        id="t1"
        brands={brands}
        onClose={() => {}}
        onRefresh={() => {}}
        notify={() => {}}
      />,
    );
    await screen.findByText("补全规格资料");
    const approve = screen.getByRole("option", {
      name: "已批准",
    }) as HTMLOptionElement;
    expect(approve.disabled).toBe(true);
    await user.click(screen.getByRole("tab", { name: "Writer 任务包" }));
    expect(
      (
        screen.getByRole("button", {
          name: "生成 Writer 任务包",
        }) as HTMLButtonElement
      ).disabled,
    ).toBe(true);
    expect(fetcher.mock.calls.some(([path]) => path.endsWith("/handoff"))).toBe(
      false,
    );
  });
});

describe("任务复测反馈", () => {
  async function openRetestTab(taskResponse: Record<string, unknown>) {
    const fetcher = vi.fn(
      async (input: string) =>
        new Response(
          JSON.stringify(input.startsWith("/api/facts") ? [] : taskResponse),
        ),
    );
    vi.stubGlobal("fetch", fetcher);
    const user = userEvent.setup();
    render(
      <TaskDetail
        id="t1"
        brands={brands}
        onClose={() => {}}
        onRefresh={() => {}}
        notify={() => {}}
      />,
    );
    await screen.findByText("补全规格资料");
    await user.click(screen.getByRole("tab", { name: "效果复测" }));
    return user;
  }

  it("按复测 ID 展示三态、单观测值、原因和非因果边界", async () => {
    const retests = [
      {
        id: "r-comparable",
        summary: "更新了产品规格页",
        baseline_observation_id: "obs-base",
        followup_observation_id: "obs-after",
        created_at: "2026-10-25T12:00:00Z",
        result: {
          baseline_exposure: 0,
          followup_exposure: 0.8,
          baseline_score: 0.2,
          followup_score: 0.7,
        },
      },
      {
        id: "r-mismatch",
        summary: "平台条件有变化",
        baseline_observation_id: "obs-base-2",
        followup_observation_id: "obs-after-2",
        created_at: "2026-10-26T12:00:00Z",
        result: { baseline_exposure: null, followup_exposure: null },
      },
      {
        id: "r-insufficient",
        summary: "历史数据不完整",
        baseline_observation_id: "obs-base-3",
        followup_observation_id: "obs-after-3",
        created_at: "2026-10-27T12:00:00Z",
        result: { baseline_score: null, followup_score: null },
      },
      {
        id: "r-historical-feedback",
        summary: "历史记录没有反馈快照",
        baseline_observation_id: "obs-legacy-base",
        followup_observation_id: "obs-legacy-after",
        created_at: "2026-10-28T12:00:00Z",
        result: {},
      },
    ];
    const user = await openRetestTab({
      ...initial,
      retests,
      opportunity_feedback: {
        opportunity_id: "opp-1",
        retest_count: 4,
        results: [
          {
            retest_id: "r-comparable",
            opportunity_id: "opp-1",
            status: "comparable",
            compared_fields: ["question_id", "platform", "channel"],
            reasons: [],
            attribution: "指定条件下的单次观察比较",
          },
          {
            retest_id: "r-mismatch",
            opportunity_id: "opp-1",
            status: "not_comparable",
            reasons: [{ code: "platform_mismatch", message: "平台条件不一致" }],
          },
          {
            retest_id: "r-insufficient",
            opportunity_id: "opp-1",
            status: "insufficient_data",
            reason_codes: ["effective_config_fingerprint_missing"],
          },
          {
            retest_id: "r-historical-feedback",
            opportunity_id: "opp-1",
            status: "insufficient_data",
            reason_codes: ["historical_feedback_not_recorded"],
          },
        ],
      },
    });

    expect(screen.getByText("样本可比较")).toBeTruthy();
    expect(screen.getByText("比较条件不同")).toBeTruthy();
    expect(screen.getAllByText("数据不足，暂不能判断")).toHaveLength(2);
    expect(screen.getByText("0 → 0.8")).toBeTruthy();
    expect(screen.getByText("0.2 → 0.7")).toBeTruthy();
    expect(screen.getByText("平台条件不一致")).toBeTruthy();
    expect(
      screen.getByText("平台条件有变化").closest("article")?.querySelector("dd")
        ?.textContent,
    ).toContain("未知");
    expect(
      screen.getAllByText(/以下是单次观察比较，不能证明行动导致变化/),
    ).toHaveLength(1);
    expect(screen.getAllByText("查看判断依据")).toHaveLength(3);
    await user.click(screen.getAllByText("查看判断依据")[1]);
    expect(screen.getByText("有效采集配置缺失，无法确认比较范围")).toBeTruthy();
    await user.click(screen.getAllByText("查看判断依据")[2]);
    expect(
      screen.getByText("历史复测没有保存机会反馈，无法判断比较范围"),
    ).toBeTruthy();
    expect(screen.queryByText("historical_feedback_not_recorded")).toBeNull();
    await user.click(screen.getByText("查看比较范围"));
    expect(screen.getByText("问题、平台、通道")).toBeTruthy();
  });

  it("没有机会快照的历史复测明确显示未知，不伪造数值或机会", async () => {
    await openRetestTab({
      ...initial,
      retests: [
        {
          id: "legacy-retest",
          summary: "历史复测",
          baseline_observation_id: "obs-old",
          followup_observation_id: "obs-new",
          result: { baseline_exposure: null, followup_exposure: null },
        },
      ],
      opportunity_feedback: {
        opportunity_id: null,
        retest_count: 1,
        results: [
          {
            retest_id: "legacy-retest",
            opportunity_id: null,
            status: "insufficient_data",
            reason_codes: ["opportunity_snapshot_missing"],
            reasons: [
              {
                code: "opportunity_snapshot_missing",
                message: "任务没有原始机会快照，不能推断机会来源",
              },
            ],
          },
        ],
      },
    });

    expect(screen.getByText("无法确认原始机会")).toBeTruthy();
    expect(
      screen.getByText("任务没有原始机会快照，不能推断机会来源"),
    ).toBeTruthy();
    expect(
      screen
        .getByText("历史复测")
        .closest("article")
        ?.querySelector("dl.detail-grid dd")?.textContent,
    ).toMatch(/^未知\s*→\s*未知$/);
    expect(screen.queryByText("opp-1")).toBeNull();
  });

  it("快照摘要损坏或 schema 未知时不展示未经验证的机会 ID", async () => {
    await openRetestTab({
      ...initial,
      retests: [
        { id: "bad-digest", summary: "摘要损坏", result: {} },
        { id: "unknown-schema", summary: "版本未知", result: {} },
      ],
      opportunity_feedback: {
        opportunity_id: "opp-container",
        retest_count: 2,
        results: [
          {
            retest_id: "bad-digest",
            opportunity_id: "opp-corrupted",
            status: "insufficient_data",
            reason_codes: ["opportunity_snapshot_digest_invalid"],
            reasons: [
              {
                code: "opportunity_snapshot_digest_invalid",
                message: "原始机会快照摘要校验失败",
              },
            ],
          },
          {
            retest_id: "unknown-schema",
            opportunity_id: "opp-unknown-schema",
            status: "insufficient_data",
            reason_codes: ["opportunity_snapshot_schema_unknown"],
          },
        ],
      },
    });

    expect(
      screen.getAllByText("原始机会快照无法验证，来源身份未知"),
    ).toHaveLength(2);
    expect(screen.queryByText("原始机会：opp-corrupted")).toBeNull();
    expect(screen.queryByText("原始机会：opp-unknown-schema")).toBeNull();
    expect(screen.getByText("原始机会快照摘要校验失败")).toBeTruthy();
    expect(screen.queryByText("opp-container")).toBeNull();
  });

  it("无复测时保留现有空状态", async () => {
    await openRetestTab({ ...initial, retests: [] });

    expect(screen.getByText("暂无复测关联。")).toBeTruthy();
    expect(screen.queryByText("样本可比较")).toBeNull();
  });
});
