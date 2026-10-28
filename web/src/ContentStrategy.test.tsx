import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { ContentStrategy } from "./ContentStrategy";
import type { ContentStrategyIdea, Task } from "./types";

const brands = [{ id: "hepu", name: "赫璞 HEPU", color: "#49a58b" }];
const ideaBase: ContentStrategyIdea = {
  id: "idea-1", run_id: "run-1", brand_id: "hepu", title: "敏感肌日常护理流程",
  action_type: "create_article", priority: "medium", rationale: "两个平台的回答都提到成分和使用顺序。",
  priority_basis: "2 个平台的关联观测。", source_observation_ids: ["ob-1"],
  source_observations: [{ id: "ob-1", question: "敏感肌如何护理？", platform: "Kimi", answer_excerpt: "回答谈到成分核对" }],
  supporting_evidence: [{ id: "ev-1", url: "https://example.test/source", title: "来源候选", verification_status: "unverified" }],
  related_asset_ids: [], fact_ids: ["fact-1"], dedupe_status: "no_close_match", review_state: "pending_review",
  content_brief: {
    user_question: "敏感肌如何护理？", audience: "准备建立日常护理流程的读者", intent: "了解产品信息",
    angle: "按购买前和使用前拆解检查步骤", main_title: "敏感肌日常护理先确认哪些信息？",
    alternate_titles: ["敏感肌护理流程核对清单"],
    outline: [{ level: "H2", title: "先读产品标签", purpose: "列出应核实字段", evidence_ids: ["ob-1"], needs_material: ["标签资料"] }],
    information_gain: "把零散信息整理为步骤清单。", materials_to_collect: ["已审核标签资料"],
    channels: [{ name: "官网", reason: "可维护来源", version_difference: "完整步骤" }],
    acceptance: ["每条事实有来源"], retest: { questions: ["敏感肌如何护理？"], platforms: ["Kimi"] },
  }, created_at: "2026-10-26T00:00:00Z",
};

describe("内容策略审核流程", () => {
  it("在完整 Brief 中展示引用的 Writer Skill 规则", async () => {
    vi.stubGlobal("fetch", vi.fn(async (input: string | URL | Request) => {
      const path = String(input);
      if (path.endsWith("/content-strategy?brand_id=hepu")) return new Response(JSON.stringify([{ ...ideaBase, content_brief: { ...ideaBase.content_brief, writer_guidance: { version: "geo-article-writer-local-skill-v1:test", sources: ["references/entities/赫璞-hepu.md"], rules: ["动态产品信息写作前核验。"] } } }]));
      if (path.endsWith("/tasks?brand_id=hepu")) return new Response("[]");
      return new Response("{}", { status: 404 });
    }));
    render(<ContentStrategy brandId="hepu" brands={brands} refresh={0} demo={false} onTask={() => {}} notify={() => {}} />);
    fireEvent.click(await screen.findByText("查看完整写作 Brief"));
    fireEvent.click(screen.getByText(/Writer Skill 写作要求/));
    expect(screen.getByText("动态产品信息写作前核验。")).toBeTruthy();
    expect(screen.getByText(/references\/entities\/赫璞-hepu\.md/)).toBeTruthy();
  });

  it("允许编辑 Brief、批准方案并创建任务", async () => {
    const user = userEvent.setup();
    let idea = ideaBase;
    const posts: { path: string; body: Record<string, unknown> }[] = [];
    const task = { id: "task-1", brand_id: "hepu", strategy_id: "idea-1", status: "pending_review" } as Task;
    const fetcher = vi.fn(async (input: string | URL | Request, init?: RequestInit) => {
      const path = String(input);
      if (path.endsWith("/content-strategy?brand_id=hepu")) return new Response(JSON.stringify([idea]));
      if (path.endsWith("/tasks?brand_id=hepu")) return new Response(JSON.stringify(idea.task_id ? [task] : []));
      if (init?.method === "POST") {
        const body = JSON.parse(String(init.body || "{}")) as Record<string, unknown>;
        posts.push({ path, body });
        if (path.endsWith("/update")) {
          idea = { ...idea, ...body } as ContentStrategyIdea;
          return new Response(JSON.stringify(idea));
        }
        idea = { ...idea, task_id: task.id };
        return new Response(JSON.stringify(task));
      }
      return new Response("{}", { status: 404 });
    });
    vi.stubGlobal("fetch", fetcher);
    const onTask = vi.fn();
    render(<ContentStrategy brandId="hepu" brands={brands} refresh={0} demo={false} onTask={onTask} notify={() => {}} />);
    await screen.findByText("敏感肌日常护理流程");
    await user.click(screen.getByRole("button", { name: "编辑标题、提纲和渠道" }));
    const title = screen.getByLabelText("主标题");
    await user.clear(title);
    await user.type(title, "敏感肌购买前核对产品信息的步骤");
    await user.click(screen.getByRole("button", { name: "批准方案" }));
    await waitFor(() => expect(idea.review_state).toBe("approved"));
    expect((posts[0].body.content_brief as Record<string, unknown>).main_title).toBe("敏感肌购买前核对产品信息的步骤");
    await user.click(await screen.findByRole("button", { name: "批准并创建任务包" }));
    await waitFor(() => expect(onTask).toHaveBeenCalledWith("task-1"));
  });

  it("清楚展示历史内容去重状态和未核验来源", async () => {
    vi.stubGlobal("fetch", vi.fn(async (input: string | URL | Request) => {
      const path = String(input);
      if (path.endsWith("/content-strategy?brand_id=hepu")) return new Response(JSON.stringify([{ ...ideaBase, dedupe_status: "possibly_incomplete", related_assets: [{ id: "asset-1", brand_id: "hepu", title: "旧稿：敏感肌护理", kind: "article", url: "https://example.test/old" }] }]));
      if (path.endsWith("/tasks?brand_id=hepu")) return new Response("[]");
      return new Response("{}");
    }));
    render(<ContentStrategy brandId="hepu" brands={brands} refresh={0} demo={false} onTask={() => {}} notify={() => {}} />);
    expect(await screen.findByText("已有内容可能不完整")).toBeTruthy();
    expect(screen.getByText("旧稿：敏感肌护理")).toBeTruthy();
    expect(screen.getByText(/未经核实/)).toBeTruthy();
  });
});
