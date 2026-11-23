import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { GrowthOpportunities } from "./GrowthOpportunities";

const digest = `sha256:${"a".repeat(64)}`;
const opportunity = {
  id: "opp-1",
  brand_id: "hepu",
  type: "brand_absence",
  title: "核心推荐中未提及品牌",
  status: "verified",
  priority: "medium",
  projection_digest: digest,
  allowed_action_types: ["continue_observing", "update_article"],
  evidence: { numerator: 0, denominator: 4 },
  scope: { platform: "DeepSeek", channel: "api" },
};

const json = (data: unknown, status = 200) =>
  new Response(JSON.stringify(data), {
    status,
    headers: { "Content-Type": "application/json" },
  });

describe("增长机会页面", () => {
  it("把服务端 Digest、所选行动与 Unit 一起提交", async () => {
    const calls: { url: string; method: string; body?: Record<string, unknown> }[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: string | URL | Request, init?: RequestInit) => {
        const call = {
          url: String(input),
          method: (init?.method || "GET").toUpperCase(),
          body: init?.body ? JSON.parse(String(init.body)) : undefined,
        };
        calls.push(call);
        if (call.url.includes("/discovery/opportunities")) {
          return json({ opportunities: [opportunity], competitor_analysis: { opportunities: [] } });
        }
        if (call.url.includes("/optimization-units")) {
          return json({
            items: [{ id: "unit-1", code: "U-1", title: "提升核心推荐", status: "draft" }],
          });
        }
        if (call.method === "POST") return json({ id: "task-1" });
        return json({});
      }),
    );
    const notify = vi.fn();
    const onRefresh = vi.fn();
    render(
      <GrowthOpportunities
        brandId="hepu"
        brands={[{ id: "hepu", name: "赫璞 HEPU", color: "#49a58b" }]}
        refresh={0}
        onRefresh={onRefresh}
        notify={notify}
        onSelectBrand={vi.fn()}
      />,
    );

    fireEvent.change(await screen.findByLabelText("行动类型"), {
      target: { value: "update_article" },
    });
    fireEvent.change(screen.getByLabelText("关联优化单元"), {
      target: { value: "unit-1" },
    });
    fireEvent.click(screen.getByRole("button", { name: "创建任务" }));

    await waitFor(() => expect(calls.some((call) => call.method === "POST")).toBe(true));
    const adoption = calls.find((call) => call.method === "POST")!;
    expect(adoption.url).toContain("/discovery/opportunities/opp-1/task");
    expect(adoption.body).toEqual({
      action_type: "update_article",
      expected_projection_digest: digest,
      optimization_unit_id: "unit-1",
    });
    expect(notify).toHaveBeenCalledWith("已创建并关联优化单元的待审核任务");
    expect(onRefresh).toHaveBeenCalled();
    expect(calls.filter((call) => call.method === "POST")).toHaveLength(1);
  });

  it("Digest 过期时提示刷新并重载机会投影", async () => {
    let opportunityReads = 0;
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: string | URL | Request, init?: RequestInit) => {
        const url = String(input);
        const method = (init?.method || "GET").toUpperCase();
        if (url.includes("/discovery/opportunities") && method === "GET") {
          opportunityReads += 1;
          return json({ opportunities: [opportunity], competitor_analysis: { opportunities: [] } });
        }
        if (url.includes("/discovery/opportunities") && method === "POST") {
          return json({ detail: "projection stale" }, 409);
        }
        if (url.includes("/optimization-units")) return json({ items: [] });
        return json({});
      }),
    );
    render(
      <GrowthOpportunities
        brandId="hepu"
        brands={[{ id: "hepu", name: "赫璞 HEPU", color: "#49a58b" }]}
        refresh={0}
        onRefresh={vi.fn()}
        notify={vi.fn()}
        onSelectBrand={vi.fn()}
      />,
    );

    fireEvent.click(await screen.findByRole("button", { name: "创建任务" }));

    expect((await screen.findByRole("alert")).textContent).toContain("机会依据已更新");
    await waitFor(() => expect(opportunityReads).toBeGreaterThan(1));
  });
});
