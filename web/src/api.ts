export class ApiError extends Error {
  status: number;
  /** Stage D 及后续契约会用 reason_code 表达可判定的拒绝原因。 */
  reasonCode?: string;
  constructor(message: string, status: number, reasonCode?: string) {
    super(message);
    this.status = status;
    this.reasonCode = reasonCode;
  }
}
export async function api<T>(
  path: string,
  body?: unknown,
  signal?: AbortSignal,
): Promise<T> {
  return request<T>(body === undefined ? "GET" : "POST", path, body, signal);
}
export async function request<T>(
  method: "GET" | "POST" | "PATCH" | "DELETE",
  path: string,
  body?: unknown,
  signal?: AbortSignal,
): Promise<T> {
  let response: Response;
  try {
    response = await fetch(`/api${path}`, {
      method,
      headers: { "Content-Type": "application/json" },
      ...(body === undefined ? {} : { body: JSON.stringify(body) }),
      signal,
    });
  } catch (error) {
    if (error instanceof DOMException && error.name === "AbortError")
      throw error;
    throw new Error("无法连接本地工作台服务，请确认服务已启动。");
  }
  if (response.status === 204) return undefined as T;
  let data: unknown;
  try {
    data = await response.json();
  } catch {
    throw new ApiError(
      "服务未返回有效 JSON，请检查本地服务日志。",
      response.status,
    );
  }
  if (!response.ok) {
    const detail =
      typeof data === "object" && data !== null && "detail" in data
        ? (data as { detail?: unknown }).detail
        : null;
    const reasonCode =
      typeof data === "object" && data !== null && "reason_code" in data
        ? (data as { reason_code?: unknown }).reason_code
        : null;
    throw new ApiError(
      typeof detail === "string"
        ? detail
        : `请求失败（${response.status}），请检查输入后重试。`,
      response.status,
      typeof reasonCode === "string" ? reasonCode : undefined,
    );
  }
  return data as T;
}
export function query(values: Record<string, string | undefined>) {
  const p = new URLSearchParams();
  Object.entries(values).forEach(([k, v]) => {
    if (v) p.set(k, v);
  });
  return p.size ? `?${p}` : "";
}
export function safeUrl(url?: string): string | undefined {
  if (!url) return;
  try {
    const parsed = new URL(url);
    return ["https:", "http:"].includes(parsed.protocol) &&
      !parsed.username &&
      !parsed.password
      ? parsed.href
      : undefined;
  } catch {
    return;
  }
}
export function message(error: unknown): string {
  return error instanceof Error ? error.message : "操作失败，请重试。";
}
