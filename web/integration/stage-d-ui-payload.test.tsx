/**
 * Stage D 前端 ↔ 后端契约集成测试。
 *
 * 编辑草稿的表单在浏览器里拼 PATCH 载荷，后端 DTO 是 pydantic 的
 * `extra='forbid'`。只用 mock fetch 无法证明两者兼容——这里把组件真实发出的
 * 请求体写到临时文件，交给 `tests/stage_d_ui_payload_probe.py` 用真实迁移库、
 * 真实 FastAPI 应用和真实 DTO 再打一次，断言 HTTP 200。
 *
 * 若本机没有可用的 Python 解释器，用例会 skip 并明确说明，不会伪装通过。
 */
import { execFileSync } from "node:child_process";
import { existsSync, mkdtempSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { OptimizationUnits } from "../src/OptimizationUnits";

const here = dirname(fileURLToPath(import.meta.url));
const repoRoot = resolve(here, "../..");
const probe = join(repoRoot, "tests/stage_d_ui_payload_probe.py");
const pythonCandidates = [
  join(repoRoot, ".venv/bin/python"),
  "/usr/bin/python3",
  "/opt/homebrew/bin/python3",
];
const python = pythonCandidates.find((candidate) => existsSync(candidate));
const canRun = Boolean(python) && existsSync(probe);

type Call = { url: string; method: string; body?: Record<string, unknown> };

const brands = [{ id: "hepu", name: "赫璞 HEPU", color: "#49a58b" }];

const json = (data: unknown, status = 200) =>
  new Response(JSON.stringify(data), {
    status,
    headers: { "Content-Type": "application/json" },
  });

const unit = {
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
  intent_ids: [],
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
};

function renderPage() {
  const calls: Call[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: string | URL | Request, init?: RequestInit) => {
      const url = String(input);
      const method = (init?.method || "GET").toUpperCase();
      calls.push({ url, method, body: init?.body ? JSON.parse(String(init.body)) : undefined });
      if (url.includes("/timeline")) return json({ unit_id: "u1", events: [] });
      if (url.includes("/questions?")) return json([]);
      if (url.includes("/intents")) return json({ items: [] });
      if (url.includes("/tasks")) return json([]);
      if (/\/optimization-units\/[^/?]+$/.test(url) && method === "PATCH") return json(unit);
      if (/\/optimization-units\/[^/?]+$/.test(url)) return json(unit);
      if (url.includes("/optimization-units?"))
        return json({ items: [unit], total: 1, limit: 100, offset: 0 });
      return json({});
    }),
  );
  render(<OptimizationUnits brandId="hepu" brands={brands} notify={vi.fn()} />);
  return calls;
}

async function editTitle(next: string): Promise<Record<string, unknown>> {
  const calls = renderPage();
  fireEvent.click(await screen.findByText("U-001"));
  fireEvent.click(await screen.findByRole("button", { name: "编辑草稿" }));
  fireEvent.change(screen.getByLabelText("标题"), { target: { value: next } });
  fireEvent.click(screen.getByRole("button", { name: "保存" }));
  await waitFor(() =>
    expect(calls.filter((c) => c.method === "PATCH").length).toBe(1),
  );
  return calls.find((c) => c.method === "PATCH")!.body!;
}

/** Send a body through the real API and return its status code. */
function postToRealApi(patch: Record<string, unknown>): { status: number; body: unknown } {
  const dir = mkdtempSync(join(tmpdir(), "stage-d-ui-"));
  const file = join(dir, "payload.json");
  writeFileSync(file, JSON.stringify({ patch }), "utf8");
  const stdout = execFileSync(python!, [probe, file], {
    cwd: repoRoot,
    encoding: "utf8",
  });
  return JSON.parse(stdout.trim().split("\n").pop()!);
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe.skipIf(!canRun)("Stage D 前端载荷经真实后端 DTO 校验", () => {
  it("编辑草稿发出的载荷被真实 PATCH 接口接受", async () => {
    const body = await editTitle("改后标题");
    expect(body.title).toBe("改后标题");
    expect(body.success_criteria).toBeTruthy();

    const result = postToRealApi(body);
    expect(result.status).toBe(200);
    const unitBody = result.body as Record<string, unknown>;
    expect(unitBody.title).toBe("改后标题");
    expect(unitBody.row_version).toBe(2);
  });

  it("探针真的走了 DTO：额外字段会被真实后端以 422 拒绝", async () => {
    const body = await editTitle("改后标题");
    const result = postToRealApi({ ...body, unexplained_field: true });
    expect(result.status).toBe(422);
  });
});
