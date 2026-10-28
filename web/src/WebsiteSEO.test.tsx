import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { WebsiteSEO } from "./WebsiteSEO";

describe("官网检查结果说明", () => {
  it("说明 SEO/GEO 分数只是公开页面的规则初筛参考", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response("[]")));
    render(<WebsiteSEO brandId="hepu" brands={[{ id: "hepu", name: "赫璞 HEPU", color: "#49a58b" }]} onTask={() => {}} notify={() => {}} />);

    expect(await screen.findByText(/规则初筛参考/)).toBeTruthy();
    expect(screen.getByText(/不代表搜索排名或 AI 引用结果/)).toBeTruthy();
    expect((screen.getByLabelText("官网网址") as HTMLInputElement).type).toBe("text");
    expect(screen.getByText(/直接输入主域名即可/)).toBeTruthy();
  });
});
