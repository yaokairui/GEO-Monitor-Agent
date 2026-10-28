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
