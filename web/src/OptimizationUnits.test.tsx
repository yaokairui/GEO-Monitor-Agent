import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { OptimizationUnits } from "./OptimizationUnits";

const brands = [{ id: "hepu", name: "赫璞 HEPU", color: "#49a58b" }];

type Call = { url: string; method: string; body?: Record<string, unknown> };

const json = (data: unknown, status = 200) =>
  new Response(JSON.stringify(data), {
    status,
    headers: { "Content-Type": "application/json" },
  });

function unitDetail(overrides: Record<string, unknown> = {}) {
  return {
    id: "u1",
    brand_id: "hepu",
    code: "U-001",
    title: "提升品牌得分",
    objective: "让核心问题稳定推荐本品牌",
    business_context: "季度 GEO 目标",
    status: "draft",
    priority: 3,
    cycle_no: 1,
    cycle_started_at: null,
    owner_label: "小李",
    last_reviewed_at: null,
    is_mock: false,
    scope: {
      platforms: ["知乎"],
      coverage: ["搜索"],
      sample_types: ["标准样本"],
      window_days: 14,
    },
    success_criteria: [
      { criterion_id: "c1", kind: "qualitative", description: "回答提到品牌", required: true },
    ],
    metric_targets: [{ metric: "score", comparison: "gte", target_value: 60 }],
    acceptance_policy: {
      required_retests: 1,
      max_waivers: 0,
      baseline_window_days: 30,
      manual_review_required: false,
      require_quality_statement: false,
      allowed_alternatives: [],
    },
    baseline_snapshot: null,
    baseline_batch_id: null,
    intent_ids: ["i0"],
    question_scope: [
      { question_id: "q1", question_version: 2, scope_role: "monitoring", is_required: true },
    ],
    linked_task_ids: [],
    coverage: { total_questions: 1, needs_review_count: 0, stale_question_ids: [] },
    eligibility: null,
    row_version: 3,
    created_at: "2026-11-01T02:00:00Z",
    updated_at: "2026-11-02T02:00:00Z",
    archived_at: null,
    ...overrides,
  };
}

type Options = {
  unit?: Record<string, unknown>;
  list?: Record<string, unknown>[];
  events?: Record<string, unknown>[];
  questions?: Record<string, unknown>[];
  intents?: Record<string, unknown>[];
  tasks?: Record<string, unknown>[];
  handle?: (call: Call) => Response | undefined;
};

function setup(options: Options = {}) {
  const calls: Call[] = [];
  const unit = options.unit ?? unitDetail();
  const list = options.list ?? [unit];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: string | URL | Request, init?: RequestInit) => {
      const url = String(input);
      const method = (init?.method || "GET").toUpperCase();
      const call: Call = {
        url,
        method,
        body: init?.body ? JSON.parse(String(init.body)) : undefined,
      };
      calls.push(call);
      const handled = options.handle?.(call);
      if (handled) return handled;
      if (url.includes("/timeline")) return json({ unit_id: "u1", events: options.events ?? [] });
      if (url.includes("/questions?")) return json(options.questions ?? []);
      if (url.includes("/intents")) return json({ items: options.intents ?? [] });
      if (url.includes("/tasks")) return json(options.tasks ?? []);
      if (url.endsWith("/transition")) return json(unit);
      if (/\/optimization-units\/[^/?]+$/.test(url)) return json(unit);
      if (url.includes("/optimization-units?")) return json({ items: list, total: list.length, limit: 100, offset: 0 });
      if (url.endsWith("/optimization-units") && method === "POST") return json(unit, 201);
      return json({});
    }),
  );
  const notify = vi.fn();
  render(<OptimizationUnits brandId="hepu" brands={brands} notify={notify} />);
  return { calls, notify, unit };
}

const callsTo = (calls: Call[], fragment: string, method?: string) =>
  calls.filter((c) => c.url.includes(fragment) && (!method || c.method === method));

async function openDetail(code = "U-001") {
  fireEvent.click(await screen.findByText(code));
  return screen.findByRole("heading", { name: /U-001/ });
}

describe("优化单元页面", () => {
  it("创建草稿时提交品牌、编码与成功标准", async () => {
    const { calls, notify } = setup({ list: [] });
    expect(await screen.findByText("还没有优化单元")).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "新建单元" }));
    fireEvent.change(screen.getByLabelText("编码"), { target: { value: "U-100" } });
    fireEvent.change(screen.getByLabelText("标题"), { target: { value: "新单元" } });
    fireEvent.change(screen.getByLabelText("目标"), { target: { value: "提升提及率" } });
    fireEvent.change(screen.getByLabelText("标准说明 1"), { target: { value: "回答提到品牌" } });
    fireEvent.click(screen.getByRole("button", { name: "保存" }));

    await waitFor(() => expect(callsTo(calls, "/optimization-units", "POST").length).toBe(1));
    const body = callsTo(calls, "/optimization-units", "POST")[0].body!;
    expect(body.brand_id).toBe("hepu");
    expect(body.code).toBe("U-100");
    expect(body.title).toBe("新单元");
    expect(body.actor_label).toBe("运营者");
    expect((body.success_criteria as Record<string, unknown>[])[0]).toMatchObject({
      criterion_id: "c1",
      kind: "qualitative",
      description: "回答提到品牌",
      required: true,
    });
    expect(notify).toHaveBeenCalledWith("已创建草稿单元");
  });

  it("编辑草稿只提交可变字段并携带 expected_version", async () => {
    const { calls } = setup();
    await openDetail();
    fireEvent.click(await screen.findByRole("button", { name: "编辑草稿" }));
    fireEvent.change(screen.getByLabelText("标题"), { target: { value: "改后标题" } });
    fireEvent.click(screen.getByRole("button", { name: "保存" }));

    await waitFor(() => expect(callsTo(calls, "/optimization-units/u1", "PATCH").length).toBe(1));
    const body = callsTo(calls, "/optimization-units/u1", "PATCH")[0].body!;
    expect(body.title).toBe("改后标题");
    expect(body.expected_version).toBe(3);
    expect(body.brand_id).toBeUndefined();
    expect(body.code).toBeUndefined();
  });

  it("激活前必须填写基线批次，提交时带上 baseline_batch_id", async () => {
    const { calls } = setup({ unit: unitDetail() });
    await openDetail();
    const button = (await screen.findByRole("button", { name: "激活并冻结基线" })) as HTMLButtonElement;
    expect(button.disabled).toBe(true);

    fireEvent.change(screen.getByLabelText("基线批次 ID"), { target: { value: "batch-9" } });
    expect(button.disabled).toBe(false);
    fireEvent.click(button);

    await waitFor(() => expect(callsTo(calls, "/transition", "POST").length).toBe(1));
    expect(callsTo(calls, "/transition", "POST")[0].body).toMatchObject({
      target_status: "active",
      baseline_batch_id: "batch-9",
      expected_version: 3,
    });
  });

  it("缺少范围或题目时不允许激活，并列出缺失项", async () => {
    const { calls } = setup({
      unit: unitDetail({ scope: null, question_scope: [], metric_targets: null }),
    });
    await openDetail();
    expect(await screen.findByText(/激活前仍需补齐/)).toBeTruthy();
    fireEvent.change(screen.getByLabelText("基线批次 ID"), { target: { value: "batch-9" } });
    const button = screen.getByRole("button", { name: "激活并冻结基线" }) as HTMLButtonElement;
    expect(button.disabled).toBe(true);
    fireEvent.click(button);
    expect(callsTo(calls, "/transition", "POST").length).toBe(0);
  });

  it("未关联有效意图时禁止激活并提示补齐", async () => {
    const { calls } = setup({ unit: unitDetail({ intent_ids: [] }) });
    await openDetail();
    const hint = await screen.findByText(/激活前仍需补齐/);
    expect(hint.textContent).toContain("UserIntent");
    fireEvent.change(screen.getByLabelText("基线批次 ID"), { target: { value: "batch-9" } });
    const button = screen.getByRole("button", { name: "激活并冻结基线" }) as HTMLButtonElement;
    expect(button.disabled).toBe(true);
    fireEvent.click(button);
    expect(callsTo(calls, "/transition", "POST").length).toBe(0);
  });

  it("暂停与归档必须填写变更原因", async () => {
    const { calls } = setup({ unit: unitDetail({ status: "active", baseline_batch_id: "batch-1" }) });
    await openDetail();
    const pause = (await screen.findByRole("button", { name: "暂停" })) as HTMLButtonElement;
    const archive = screen.getByRole("button", { name: "归档" }) as HTMLButtonElement;
    expect(pause.disabled).toBe(true);
    expect(archive.disabled).toBe(true);

    fireEvent.change(screen.getByLabelText("变更原因"), { target: { value: "资源不足" } });
    expect(pause.disabled).toBe(false);
    fireEvent.click(pause);
    await waitFor(() => expect(callsTo(calls, "/transition", "POST").length).toBe(1));
    expect(callsTo(calls, "/transition", "POST")[0].body).toMatchObject({
      target_status: "paused",
      reason: "资源不足",
    });
  });

  it("激活被拒时展示 reason_code 的可读提示", async () => {
    setup({
      handle: (call) =>
        call.url.endsWith("/transition")
          ? json({ detail: "基线信息不完整", reason_code: "baseline_incomplete" }, 422)
          : undefined,
    });
    await openDetail();
    fireEvent.change(screen.getByLabelText("基线批次 ID"), { target: { value: "batch-9" } });
    fireEvent.click(screen.getByRole("button", { name: "激活并冻结基线" }));
    expect(await screen.findByText(/基线信息不完整：请补齐范围、指标目标/)).toBeTruthy();
  });

  it("问题映射落后时按最新版本复核", async () => {
    const { calls } = setup({
      questions: [{ id: "q1", prompt: "问题一", version: 3 }],
    });
    await openDetail();
    expect(await screen.findByText("待复核")).toBeTruthy();
    fireEvent.click(await screen.findByRole("button", { name: "复核为 v3" }));
    await waitFor(() =>
      expect(callsTo(calls, "/optimization-units/u1/questions/q1/review", "POST").length).toBe(1),
    );
    expect(callsTo(calls, "/questions/q1/review", "POST")[0].body).toMatchObject({
      question_version: 3,
      expected_version: 3,
    });
  });

  it("只允许关联同品牌同环境的意图与任务", async () => {
    const { calls } = setup({
      intents: [
        { id: "i1", name: "了解产品差异", status: "active" },
        { id: "i2", name: "已归档意图", status: "archived" },
      ],
      tasks: [
        { id: "t1", title: "写一篇文章", status: "active", is_mock: false },
        { id: "t2", title: "演示任务", status: "active", is_mock: true },
      ],
    });
    await openDetail();
    await screen.findByRole("option", { name: "了解产品差异" });
    expect(screen.queryByRole("option", { name: "已归档意图" })).toBeNull();
    expect(screen.queryByRole("option", { name: "演示任务" })).toBeNull();

    fireEvent.change(screen.getByLabelText("选择意图"), { target: { value: "i1" } });
    fireEvent.click(screen.getAllByRole("button", { name: "添加" })[0]);
    await waitFor(() =>
      expect(callsTo(calls, "/optimization-units/u1/intents", "POST").length).toBe(1),
    );
    expect(callsTo(calls, "/optimization-units/u1/intents", "POST")[0].body).toMatchObject({
      intent_id: "i1",
      expected_version: 3,
    });

    // 关联成功后会刷新详情，等待两个“添加”按钮重新出现再操作任务。
    await waitFor(() => expect(screen.getAllByRole("button", { name: "添加" })).toHaveLength(2));
    fireEvent.change(screen.getByLabelText("选择任务"), { target: { value: "t1" } });
    fireEvent.click(screen.getAllByRole("button", { name: "添加" })[1]);
    await waitFor(() =>
      expect(callsTo(calls, "/optimization-units/u1/tasks", "POST").length).toBe(1),
    );
    expect(callsTo(calls, "/optimization-units/u1/tasks", "POST")[0].body).toMatchObject({
      task_id: "t1",
    });
  });

  it("验收表单校验完成原因、数据质量声明与定性复核", async () => {
    const { calls } = setup({
      unit: unitDetail({
        status: "active",
        baseline_batch_id: "batch-1",
        acceptance_policy: {
          required_retests: 1,
          max_waivers: 0,
          baseline_window_days: 30,
          manual_review_required: false,
          require_quality_statement: true,
          allowed_alternatives: [],
        },
        eligibility: {
          unit_id: "u1",
          cycle_no: 1,
          required_retests: 1,
          qualifying_pairs: 1,
          unique_pairs: 1,
          candidates: [],
          evidence_integrity_ok: true,
          snapshot_digest_ok: true,
          reason_codes: [],
        },
      }),
    });
    await openDetail();
    const submit = await screen.findByRole("button", { name: "提交验收并完成" });
    fireEvent.click(submit);
    expect(await screen.findByText("请填写完成原因")).toBeTruthy();

    fireEvent.change(screen.getByLabelText("完成原因"), { target: { value: "指标已达成" } });
    fireEvent.click(submit);
    expect(await screen.findByText("验收策略要求填写数据质量声明")).toBeTruthy();

    fireEvent.change(screen.getByLabelText("数据质量声明"), { target: { value: "样本完整" } });
    fireEvent.click(submit);
    expect(await screen.findByText(/仍缺复核意见：c1/)).toBeTruthy();

    fireEvent.change(screen.getByLabelText("复核结论 c1"), { target: { value: "approved" } });
    fireEvent.click(submit);
    await waitFor(() => expect(callsTo(calls, "/transition", "POST").length).toBe(1));
    const body = callsTo(calls, "/transition", "POST")[0].body!;
    expect(body.target_status).toBe("completed");
    expect(body.reason).toBe("指标已达成");
    const acceptance = body.acceptance as Record<string, unknown>;
    expect(acceptance.data_quality_statement).toBe("样本完整");
    expect((acceptance.criterion_reviews as Record<string, unknown>[])[0]).toMatchObject({
      criterion_id: "c1",
      outcome: "approved",
      reviewer_label: "运营者",
    });
  });

  it("服务端判定成功标准不通过时展示可读原因", async () => {
    setup({
      unit: unitDetail({
        status: "active",
        acceptance_policy: {
          required_retests: 1,
          max_waivers: 0,
          baseline_window_days: 30,
          manual_review_required: false,
          require_quality_statement: false,
          allowed_alternatives: [],
        },
        eligibility: {
          unit_id: "u1",
          cycle_no: 1,
          required_retests: 1,
          qualifying_pairs: 1,
          unique_pairs: 1,
          candidates: [],
          evidence_integrity_ok: true,
          snapshot_digest_ok: true,
          reason_codes: [],
        },
      }),
      handle: (call) =>
        call.url.endsWith("/transition")
          ? json({ detail: "存在未通过的必需成功标准", reason_code: "criterion_failed" }, 422)
          : undefined,
    });
    await openDetail();
    fireEvent.change(await screen.findByLabelText("完成原因"), { target: { value: "已完成" } });
    fireEvent.change(screen.getByLabelText("复核结论 c1"), { target: { value: "rejected" } });
    fireEvent.click(screen.getByRole("button", { name: "提交验收并完成" }));
    expect(await screen.findByText(/存在未通过的必需成功标准（criterion_failed）/)).toBeTruthy();
  });

  it("版本冲突时提示 409 并刷新列表", async () => {
    const { calls } = setup({
      handle: (call) =>
        call.url.endsWith("/transition")
          ? json({ detail: "单元版本冲突，请刷新后重试" }, 409)
          : undefined,
    });
    await openDetail();
    const before = callsTo(calls, "/optimization-units?", "GET").length;
    fireEvent.change(screen.getByLabelText("基线批次 ID"), { target: { value: "batch-9" } });
    fireEvent.click(screen.getByRole("button", { name: "激活并冻结基线" }));
    expect(await screen.findByText(/该单元已被其他人修改（版本冲突）/)).toBeTruthy();
    await waitFor(() =>
      expect(callsTo(calls, "/optimization-units?", "GET").length).toBeGreaterThan(before),
    );
  });

  it("时间线展示状态流转并可刷新", async () => {
    const events = [
      {
        id: "e1",
        seq: 1,
        event_type: "activated",
        from_status: "draft",
        to_status: "active",
        actor_label: "运营者",
        reason: null,
        cycle_no: 1,
        created_at: "2026-11-01T02:00:00Z",
      },
    ];
    const { calls } = setup({ events });
    await openDetail();
    const timeline = await screen.findByRole("list", { name: "状态时间线" });
    expect(within(timeline).getByText("进行中")).toBeTruthy();
    const before = callsTo(calls, "/timeline", "GET").length;
    fireEvent.click(screen.getByRole("button", { name: "刷新时间线" }));
    await waitFor(() =>
      expect(callsTo(calls, "/timeline", "GET").length).toBeGreaterThan(before),
    );
  });

  it("已归档单元只读，不提供编辑与生命周期操作", async () => {
    setup({
      unit: unitDetail({
        status: "archived",
        baseline_batch_id: "batch-1",
        archived_at: "2026-11-05T02:00:00Z",
      }),
    });
    await openDetail();
    expect(await screen.findByText("已归档：只读，不能再次变更。")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "编辑草稿" })).toBeNull();
    expect(screen.queryByRole("button", { name: "归档" })).toBeNull();
    expect(screen.queryByRole("button", { name: "添加" })).toBeNull();
  });
});
