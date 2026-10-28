import { describe, expect, it, vi } from "vitest";
import { api, ApiError, query, safeUrl } from "./api";
describe("API边界", () => {
  it("仅允许HTTP来源，拒绝脚本与损坏链接", () => {
    expect(safeUrl("javascript:alert(1)")).toBeUndefined();
    expect(safeUrl("file:///etc/passwd")).toBeUndefined();
    expect(safeUrl("broken")).toBeUndefined();
    expect(safeUrl("https://secret:token@example.com")).toBeUndefined();
    expect(safeUrl("https://example.com/a")).toBe("https://example.com/a");
  });
  it("显示服务端中文错误并保留409状态", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        new Response(JSON.stringify({ detail: "任务版本已变化，请刷新" }), {
          status: 409,
        }),
      ),
    );
    await expect(api("/tasks/x/transition", {})).rejects.toMatchObject({
      message: "任务版本已变化，请刷新",
      status: 409,
    });
  });
  it("断网给出可操作提示", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockRejectedValue(new TypeError("fetch failed")),
    );
    await expect(api("/health")).rejects.toThrow("无法连接本地工作台服务");
  });
  it("无效JSON不会被当作成功", async () => {
    vi.stubGlobal(
      "fetch",
      vi
        .fn()
        .mockResolvedValue(new Response("<html>error</html>", { status: 502 })),
    );
    await expect(api("/health")).rejects.toBeInstanceOf(ApiError);
  });
  it("查询串正确编码品牌和场景且省略空值", () => {
    expect(query({ brand_id: "", scene: "品牌 问答" })).toBe(
      "?scene=%E5%93%81%E7%89%8C+%E9%97%AE%E7%AD%94",
    );
  });
});
