import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { Brands } from "./Brands";

const brands = [
  { id: "hepu", name: "赫璞 HEPU", color: "#49a58b" },
];

describe("品牌资料页", () => {
  it("默认收起内容正文，并允许按需展开查看", async () => {
    vi.stubGlobal("fetch", vi.fn(async (input: string | URL | Request) => {
      const path = String(input);
      if (path.endsWith("/facts?brand_id=hepu")) return new Response("[]");
      if (path.endsWith("/assets?brand_id=hepu")) return new Response(JSON.stringify([
        { id: "asset-1", brand_id: "hepu", title: "已发布文章", body: "完整文章正文内容", kind: "article", status: "active", publications: [{ platform: "知乎", status: "published" }] },
      ]));
      if (path.endsWith("/fact-candidates?brand_id=hepu")) return new Response("[]");
      if (path.endsWith("/import/quarantine")) return new Response("[]");
      return new Response("{}", { status: 404 });
    }));
    render(<Brands brandId="hepu" brands={brands} refresh={0} onRefresh={() => {}} notify={() => {}} />);

    const summary = await screen.findByText("查看正文及发布信息");
    expect(summary.closest("details")?.open).toBe(false);
    fireEvent.click(summary);
    expect(summary.closest("details")?.open).toBe(true);
    expect(screen.getByText("完整文章正文内容")).toBeTruthy();
    expect(screen.getByText(/知乎 · 已发布/)).toBeTruthy();
  });

  it("支持将弘德堂单条抖音视频登记为自有信源", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response("[]")));
    render(<Brands brandId="hongdetang" brands={[{ id: "hongdetang", name: "弘德堂", color: "#2670f3" }]} refresh={0} onRefresh={() => {}} notify={() => {}} />);
    fireEvent.click(await screen.findByRole("button", { name: "新增内容" }));
    expect(screen.getByLabelText(/来源归属/)).toBeTruthy();
    expect(screen.getByRole("option", { name: "本品牌自有信源" })).toBeTruthy();
    expect(screen.getByRole("option", { name: "视频" })).toBeTruthy();
    expect(screen.getByText(/不会把整个平台的其他内容/)).toBeTruthy();
  });

  it("扫描出的候选需人工接受或拒绝，且来源可展开查看", async () => {
    let candidates: Record<string, unknown>[] = [];
    vi.stubGlobal("fetch", vi.fn(async (input: string | URL | Request) => {
      const path = String(input);
      if (path.endsWith("/facts?brand_id=hepu")) return new Response("[]");
      if (path.endsWith("/assets?brand_id=hepu")) return new Response("[]");
      if (path.endsWith("/import/quarantine")) return new Response("[]");
      if (path.endsWith("/fact-candidates?brand_id=hepu")) return new Response(JSON.stringify(candidates));
      if (path.endsWith("/fact-candidates/scan")) {
        candidates = [{ id: "fc-1", brand_id: "hepu", subject: "赫璞", claim: "赫璞 HEPU 是美华康辰出品的子品牌。", source_path: "/knowledge/hepu.md", source_excerpt: "原文段落", line_start: 2, line_end: 2, status: "pending" }];
        return new Response(JSON.stringify({ created: 1, candidates: 1, errors: [] }));
      }
      if (path.endsWith("/fact-candidates/fc-1/accept")) return new Response(JSON.stringify({ fact: { status: "draft" } }));
      return new Response("{}", { status: 404 });
    }));
    const refresh = vi.fn();
    render(<Brands brandId="hepu" brands={brands} refresh={0} onRefresh={refresh} notify={() => {}} />);

    fireEvent.click(await screen.findByRole("button", { name: "扫描本地资料" }));
    expect(await screen.findByText("赫璞 HEPU 是美华康辰出品的子品牌。")).toBeTruthy();
    const source = screen.getByText("查看来源摘录");
    expect(source.closest("details")?.open).toBe(false);
    fireEvent.click(source);
    expect(screen.getByText("原文段落")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "加入待核实事实" }));
    await waitFor(() => expect(refresh).toHaveBeenCalled());
  });
});
