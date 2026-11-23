import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { createElement } from "react";
import { describe, expect, it, vi } from "vitest";
import { groupDiagnosisRows } from "./Overview";
import { Overview } from "./Overview";
import type { Diagnosis, Overview as OverviewData } from "./types";

const diagnosis = (id: string, overrides: Partial<Diagnosis> = {}): Diagnosis => ({
  id,
  brand_id: "hepu",
  observation_id: `observation-${id}`,
  kind: "insufficient_evidence",
  title: "缺少已核验的引用依据",
  observation: "回答提及品牌，但未关联已核验引用",
  evidence: [{ type: "answer", verification_status: "unknown" }],
  hypothesis: "待核实",
  unknowns: ["未知"],
  suggested_action: "supplement_sources",
  acceptance: "复测",
  priority: "medium",
  status: "open",
  ...overrides,
});

describe("diagnosis aggregation", () => {
  it("groups matching open diagnoses and preserves links to every raw diagnosis", () => {
    const groups = groupDiagnosisRows([diagnosis("one"), diagnosis("two")]);
    expect(groups).toHaveLength(1);
    expect(groups[0].count).toBe(2);
    expect(groups[0].diagnosis_ids).toEqual(["one", "two"]);
  });

  it("groups the same actionable issue across platforms and evidence conditions", () => {
    const groups = groupDiagnosisRows([
      diagnosis("one", { platform: "DeepSeek" }),
      diagnosis("different", { platform: "豆包", evidence: [{ type: "citation", verification_status: "unverified" }] }),
      diagnosis("resolved", { status: "superseded" }),
    ]);
    expect(groups).toHaveLength(1);
    expect(groups.flatMap((group) => group.diagnosis_ids)).toEqual(["one", "different"]);
    expect(groups[0].platforms).toEqual(["DeepSeek", "豆包"]);
  });
});

const legacyOverview: OverviewData = {
  metrics: {
    pending_issues: 0,
    pending_observations: 0,
    suggested_actions: 0,
    pending_retests: 0,
    valid_samples: 0,
    mention_rate: null,
    unbranded_samples: 0,
    natural_discovery_rate: null,
  },
  brands: [],
  trend: [],
  recent_batches: [],
  issues: [],
  trend_note: "暂无趋势",
  tasks: [],
  demo: false,
};

const emptyDiscoveryMetrics = {
  status: "not_published",
  brand_id: "hepu",
  data_quality: {
    comparable: false,
    reason_codes: ["fixed_question_set_not_published"],
    cohort_count: 0,
    valid_cohort_count: 0,
  },
  metrics: null,
  cohorts: [],
  exploration: {
    status: "not_published",
    data_quality: {
      comparable: false,
      reason_codes: ["exploration_queue_not_published"],
      cohort_count: 0,
      valid_cohort_count: 0,
    },
    published_queues: [],
    metric: null,
    cohorts: [],
    unassigned_exclusions: [],
  },
};

const comparisonWindows = {
  brand_id: "hepu",
  items: [
    {
      id: "window-before",
      batch_id: "batch-before",
      brand_id: "hepu",
      start_at: "2026-10-01T00:00:00+00:00",
      end_at: "2026-10-02T00:00:00+00:00",
      status: "closed",
      plan_status: "available",
      geo_core_version: "geo-core-v1",
      member_set_digest: "digest-v1",
      alias_version: "aliases-v1",
      sampling_rule_version: "sampling-v1",
      coverage: {
        expected_slots: 10,
        scheduled_slots: 10,
        successful_slots: 9,
        failed_slots: 0,
        missing_slots: 1,
        duplicate_slots: 0,
        unknown_slots: 0,
        unscheduled_slots: 0,
        incomplete_slots: 1,
        coverage_ratio: 0.9,
        coverage_complete: false,
      },
    },
    {
      id: "window-after",
      batch_id: "batch-after",
      brand_id: "hepu",
      start_at: "2026-10-03T00:00:00+00:00",
      end_at: "2026-10-04T00:00:00+00:00",
      status: "closed",
      plan_status: "available",
      geo_core_version: "geo-core-v1",
      member_set_digest: "digest-v1",
      alias_version: "aliases-v1",
      sampling_rule_version: "sampling-v1",
      coverage: {
        expected_slots: 10,
        scheduled_slots: 10,
        successful_slots: 10,
        failed_slots: 0,
        missing_slots: 0,
        duplicate_slots: 0,
        unknown_slots: 0,
        unscheduled_slots: 0,
        incomplete_slots: 0,
        coverage_ratio: 1,
        coverage_complete: true,
      },
    },
  ],
};

const comparableWindows = {
  status: "ready",
  reason_codes: [],
  before_window_id: "window-before",
  after_window_id: "window-after",
  brand_id: "hepu",
  comparison_type: "descriptive",
  before: {
    start_at: "2026-10-01T00:00:00+00:00",
    end_at: "2026-10-02T00:00:00+00:00",
    coverage_snapshot: comparisonWindows.items[0].coverage,
  },
  after: {
    start_at: "2026-10-03T00:00:00+00:00",
    end_at: "2026-10-04T00:00:00+00:00",
    coverage_snapshot: comparisonWindows.items[1].coverage,
  },
  metrics: {
    combined_fixed_baseline: {
      before: { numerator: 4, denominator: 10, rate: 0.4 },
      after: { numerator: 6, denominator: 10, rate: 0.6 },
      delta_percentage_points: 20,
      status: "ready",
    },
    unprompted_natural_discovery: {
      before: { numerator: 2, denominator: 5, rate: 0.4 },
      after: { numerator: 3, denominator: 5, rate: 0.6 },
      delta_percentage_points: 20,
      status: "ready",
    },
    branded_baseline: {
      before: { numerator: 2, denominator: 5, rate: 0.4 },
      after: { numerator: 3, denominator: 5, rate: 0.6 },
      delta_percentage_points: 20,
      status: "ready",
    },
  },
  independent_by_type: {
    unprompted_baseline: {
      before: { numerator: 2, denominator: 5, rate: 0.4 },
      after: { numerator: 3, denominator: 5, rate: 0.6 },
    },
    branded_baseline: {
      before: { numerator: 2, denominator: 5, rate: 0.4 },
      after: { numerator: 3, denominator: 5, rate: 0.6 },
    },
    branded_control: {
      before: { numerator: 1, denominator: 5, rate: 0.2 },
      after: { numerator: 2, denominator: 5, rate: 0.4 },
    },
  },
  cohorts: [],
};

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((resolvePromise) => {
    resolve = resolvePromise;
  });
  return { promise, resolve };
}

const renderComparisonOverview = (brandId: string) => {
  const view = render(createElement(Overview, {
    brandId,
    brands: [
      { id: "hepu", name: "赫璞", color: "#123456" },
      { id: "mediste", name: "美华康辰", color: "#654321" },
    ],
    refresh: 0,
    navigate: () => undefined,
    onIssue: () => undefined,
    onIssueGroup: () => undefined,
    onBatch: () => undefined,
    onMonitor: () => undefined,
      onSelectBrand: () => undefined,
  }));
  return {
    ...view,
    setBrand(nextBrandId: string) {
      view.rerender(createElement(Overview, {
        brandId: nextBrandId,
        brands: [
          { id: "hepu", name: "赫璞", color: "#123456" },
          { id: "mediste", name: "美华康辰", color: "#654321" },
        ],
        refresh: 0,
        navigate: () => undefined,
        onIssue: () => undefined,
        onIssueGroup: () => undefined,
        onBatch: () => undefined,
        onMonitor: () => undefined,
      onSelectBrand: () => undefined,
      }));
    },
  };
};

describe("discovery metrics overview", () => {
  it("keeps unpublished fixed rates blank while independently showing exploration and controls", async () => {
    const discovery = {
      status: "not_published",
      brand_id: "hepu",
      data_quality: {
        comparable: false,
        reason_codes: ["fixed_question_set_not_published"],
        cohort_count: 0,
        valid_cohort_count: 0,
      },
      metrics: {
        combined_fixed_baseline: { numerator: 0, denominator: 0, rate: null, status: "not_published" },
        unprompted_natural_discovery: { numerator: 0, denominator: 0, rate: null, status: "not_published" },
        branded_baseline: { numerator: 0, denominator: 0, rate: null, status: "not_published" },
      },
      cohorts: [],
      exploration: {
        status: "ready",
        data_quality: { comparable: true, reason_codes: [], cohort_count: 1, valid_cohort_count: 1 },
        published_queues: [{ queue_id: "explore-v1", queue_version: "1.0" }],
        metric: { question_type: "exploration", numerator: 1, denominator: 3, rate: 1 / 3, status: "ready", exclusions: [] },
        cohorts: [{
          cohort_id: "hepu-explore",
          queue_id: "explore-v1",
          queue_version: "1.0",
          platforms: ["DeepSeek"],
          channel: "api",
          effective_config_fingerprint: "sha256:abc",
          alias_version: "aliases-1",
          exploration: { question_type: "exploration", valid: 3, mentioned: 1, rate: 1 / 3, status: "ready", exclusions: [] },
          independent_by_type: [{ question_type: "branded_control", valid: 2, mentioned: 1, exclusions: [] }],
        }],
        unassigned_exclusions: [],
      },
    };
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      const body = url.includes("/discovery/metrics")
        ? discovery
        : url.includes("/discovery/windows?")
          ? { brand_id: "hepu", items: [] }
        : url.includes("/content-strategy")
          ? []
          : legacyOverview;
      return { ok: true, status: 200, json: async () => body } as Response;
    });
    vi.stubGlobal("fetch", fetchMock);

    render(createElement(Overview, {
      brandId: "hepu",
      brands: [{ id: "hepu", name: "赫璞", color: "#123456" }],
      refresh: 0,
      navigate: () => undefined,
      onIssue: () => undefined,
      onIssueGroup: () => undefined,
      onBatch: () => undefined,
      onMonitor: () => undefined,
      onSelectBrand: () => undefined,
    }));

    expect(await screen.findByText("固定题集基线")).toBeTruthy();
    expect(screen.getByText("题集尚未发布")).toBeTruthy();
    for (const title of ["固定基线提及率", "未提示自然发现率", "品牌提示基准率"]) {
      expect(screen.queryByText(title)).toBeNull();
    }
    expect(screen.getByText("固定基线尚未发布，当前不计算基线率。")).toBeTruthy();
    expect(screen.getAllByText("探索题提及率")).toHaveLength(1);
    expect(screen.getByText("33.3%")).toBeTruthy();
    expect(screen.getByText("品牌提示控制题")).toBeTruthy();
    expect(screen.getByText("赫璞 GEO 运营简报")).toBeTruthy();
    await waitFor(() => expect(fetchMock).toHaveBeenCalledWith(
      "/api/discovery/metrics?brand_id=hepu",
      expect.objectContaining({ method: "GET" }),
    ));
    expect(screen.queryByText("0.0%")).toBeNull();
  });

  it("shows discovery metrics when the legacy overview request fails", async () => {
    const discovery = {
      status: "not_published",
      brand_id: "hepu",
      data_quality: {
        comparable: false,
        reason_codes: ["fixed_question_set_not_published"],
        cohort_count: 0,
        valid_cohort_count: 0,
      },
      metrics: {
        combined_fixed_baseline: { numerator: 0, denominator: 0, rate: null, status: "not_published" },
        unprompted_natural_discovery: { numerator: 0, denominator: 0, rate: null, status: "not_published" },
        branded_baseline: { numerator: 0, denominator: 0, rate: null, status: "not_published" },
      },
      cohorts: [],
      exploration: {
        status: "ready",
        data_quality: { comparable: true, reason_codes: [], cohort_count: 1, valid_cohort_count: 1 },
        published_queues: [{ queue_id: "explore-v1", queue_version: "1.0" }],
        metric: { question_type: "exploration", numerator: 1, denominator: 3, rate: 1 / 3, status: "ready", exclusions: [] },
        cohorts: [],
        unassigned_exclusions: [],
      },
    };
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes("/discovery/metrics")) {
        return { ok: true, status: 200, json: async () => discovery } as Response;
      }
      if (url.includes("/discovery/windows?")) {
        return { ok: true, status: 200, json: async () => ({ brand_id: "hepu", items: [] }) } as Response;
      }
      if (url.includes("/content-strategy")) {
        return { ok: true, status: 200, json: async () => [] } as Response;
      }
      return {
        ok: false,
        status: 503,
        json: async () => ({ detail: "旧版简报暂不可用" }),
      } as Response;
    });
    vi.stubGlobal("fetch", fetchMock);

    render(createElement(Overview, {
      brandId: "hepu",
      brands: [{ id: "hepu", name: "赫璞", color: "#123456" }],
      refresh: 0,
      navigate: () => undefined,
      onIssue: () => undefined,
      onIssueGroup: () => undefined,
      onBatch: () => undefined,
      onMonitor: () => undefined,
      onSelectBrand: () => undefined,
    }));

    expect((await screen.findByRole("alert")).textContent).toContain("旧版简报暂不可用");
    expect(await screen.findByText("固定题集基线")).toBeTruthy();
    expect(screen.getByText("题集尚未发布")).toBeTruthy();
    expect(screen.getByText("33.3%")).toBeTruthy();
    expect(screen.queryByText("固定基线提及率")).toBeNull();
    expect(screen.getByText("固定基线尚未发布，当前不计算基线率。")).toBeTruthy();
  });
});

describe("discovery window comparison", () => {
  it("lists closed windows, compares distinct selections, and displays descriptive rates", async () => {
    const fetchMethods: string[] = [];
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      fetchMethods.push(init?.method || "GET");
      const url = String(input);
      const body = url.includes("/discovery/windows/compare")
        ? comparableWindows
        : url.includes("/discovery/windows?")
          ? comparisonWindows
          : url.includes("/discovery/metrics")
            ? emptyDiscoveryMetrics
          : url.includes("/content-strategy")
            ? []
            : legacyOverview;
      return { ok: true, status: 200, json: async () => body } as Response;
    });
    vi.stubGlobal("fetch", fetchMock);

    render(createElement(Overview, {
      brandId: "hepu",
      brands: [{ id: "hepu", name: "赫璞", color: "#123456" }],
      refresh: 0,
      navigate: () => undefined,
      onIssue: () => undefined,
      onIssueGroup: () => undefined,
      onBatch: () => undefined,
      onMonitor: () => undefined,
      onSelectBrand: () => undefined,
    }));

    await screen.findByRole("combobox", { name: "前置窗口" });
    await waitFor(() => expect(fetchMock).toHaveBeenCalledWith(
      "/api/discovery/windows?brand_id=hepu",
      expect.objectContaining({ method: "GET" }),
    ));
    await waitFor(() => expect((screen.getByRole("combobox", { name: "前置窗口" }) as HTMLSelectElement).disabled).toBe(false));
    const before = screen.getByRole("combobox", { name: "前置窗口" });
    const after = screen.getByRole("combobox", { name: "后置窗口" });
    expect(screen.getByText("比较仅反映两个采样窗口的描述性差异，不能证明某项行动导致了变化。")).toBeTruthy();
    fireEvent.change(before, { target: { value: "window-before" } });
    const duplicateOption = Array.from(
      (screen.getByRole("combobox", { name: "后置窗口" }) as HTMLSelectElement).options,
    ).find((option) => option.value === "window-before");
    expect(duplicateOption?.disabled).toBe(true);
    fireEvent.change(after, { target: { value: "window-after" } });
    expect((before as HTMLSelectElement).value).toBe("window-before");
    expect((after as HTMLSelectElement).value).toBe("window-after");
    expect(screen.getByRole("button", { name: "比较两个窗口" }).hasAttribute("disabled")).toBe(false);
    expect(await screen.findByText("覆盖不完整")).toBeTruthy();
    expect(screen.getByText(/缺失 1/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "比较两个窗口" }));

    expect(await screen.findAllByText("+20.0 个百分点")).toHaveLength(3);
    expect(screen.getByText("题型独立统计")).toBeTruthy();
    expect(screen.getByText("品牌提示控制题")).toBeTruthy();
    expect(screen.getByText("比较仅反映两个采样窗口的描述性差异，不能证明某项行动导致了变化。")).toBeTruthy();
    await waitFor(() => {
      const call = fetchMock.mock.calls.find(([url]) => String(url).includes("/discovery/windows/compare"));
      expect(String(call?.[0])).toContain("before_window_id=window-before");
      expect(String(call?.[0])).toContain("after_window_id=window-after");
      expect(call?.[1]).toEqual(expect.objectContaining({ method: "GET" }));
    });
    expect(fetchMethods.every((method) => method === "GET")).toBe(true);
  });

  it("clears old selections and results when the selected brand changes", async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      const body = url.includes("/discovery/windows/compare")
        ? comparableWindows
        : url.includes("/discovery/windows?brand_id=hepu")
          ? comparisonWindows
          : url.includes("/discovery/windows?brand_id=mediste")
            ? { brand_id: "mediste", items: [] }
            : url.includes("/discovery/metrics")
              ? emptyDiscoveryMetrics
            : url.includes("/content-strategy")
              ? []
              : legacyOverview;
      return { ok: true, status: 200, json: async () => body } as Response;
    });
    vi.stubGlobal("fetch", fetchMock);

    const view = render(createElement(Overview, {
      brandId: "hepu",
      brands: [{ id: "hepu", name: "赫璞", color: "#123456" }],
      refresh: 0,
      navigate: () => undefined,
      onIssue: () => undefined,
      onIssueGroup: () => undefined,
      onBatch: () => undefined,
      onMonitor: () => undefined,
      onSelectBrand: () => undefined,
    }));
    await screen.findByRole("combobox", { name: "前置窗口" });
    await waitFor(() => expect((screen.getByRole("combobox", { name: "前置窗口" }) as HTMLSelectElement).disabled).toBe(false));
    const before = screen.getByRole("combobox", { name: "前置窗口" });
    fireEvent.change(before, {
      target: { value: "window-before" },
    });
    fireEvent.change(screen.getByRole("combobox", { name: "后置窗口" }), {
      target: { value: "window-after" },
    });
    expect(screen.getByRole("button", { name: "比较两个窗口" }).hasAttribute("disabled")).toBe(false);
    expect(screen.getByText("比较仅反映两个采样窗口的描述性差异，不能证明某项行动导致了变化。")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "比较两个窗口" }));
    expect(await screen.findAllByText("+20.0 个百分点")).toHaveLength(3);

    view.rerender(createElement(Overview, {
      brandId: "mediste",
      brands: [
        { id: "hepu", name: "赫璞", color: "#123456" },
        { id: "mediste", name: "美华康辰", color: "#654321" },
      ],
      refresh: 0,
      navigate: () => undefined,
      onIssue: () => undefined,
      onIssueGroup: () => undefined,
      onBatch: () => undefined,
      onMonitor: () => undefined,
      onSelectBrand: () => undefined,
    }));

    expect(await screen.findByText("暂无已关闭窗口")).toBeTruthy();
    expect(screen.getByText("比较仅反映两个采样窗口的描述性差异，不能证明某项行动导致了变化。")).toBeTruthy();
    expect(screen.queryByRole("combobox", { name: "前置窗口" })).toBeNull();
    expect(screen.queryByRole("combobox", { name: "后置窗口" })).toBeNull();
  });

  it("ignores a late window-list response from the previous brand", async () => {
    const lateWindows = deferred<Response>();
    const fetchMock = vi.fn((input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes("/discovery/windows?brand_id=hepu")) return lateWindows.promise;
      const body = url.includes("/discovery/windows?brand_id=mediste")
        ? { brand_id: "mediste", items: [] }
        : url.includes("/discovery/metrics")
          ? emptyDiscoveryMetrics
          : url.includes("/content-strategy")
            ? []
            : legacyOverview;
      return Promise.resolve({ ok: true, status: 200, json: async () => body } as Response);
    });
    vi.stubGlobal("fetch", fetchMock);

    const view = renderComparisonOverview("hepu");
    await waitFor(() => expect(fetchMock).toHaveBeenCalledWith(
      "/api/discovery/windows?brand_id=hepu",
      expect.objectContaining({ method: "GET", signal: expect.any(AbortSignal) }),
    ));
    view.setBrand("mediste");
    expect(await screen.findByText("暂无已关闭窗口")).toBeTruthy();

    lateWindows.resolve({
      ok: true,
      status: 200,
      json: async () => comparisonWindows,
    } as Response);
    await waitFor(() => expect(screen.getByText("暂无已关闭窗口")).toBeTruthy());
    expect(screen.queryByText(/geo-core-v1/)).toBeNull();
  });

  it("ignores a late comparison response after switching brands", async () => {
    const lateComparison = deferred<Response>();
    const fetchMock = vi.fn((input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes("/discovery/windows/compare")) return lateComparison.promise;
      const body = url.includes("/discovery/windows?brand_id=mediste")
        ? { brand_id: "mediste", items: [] }
        : url.includes("/discovery/windows?brand_id=hepu")
          ? comparisonWindows
          : url.includes("/discovery/metrics")
            ? emptyDiscoveryMetrics
            : url.includes("/content-strategy")
              ? []
              : legacyOverview;
      return Promise.resolve({ ok: true, status: 200, json: async () => body } as Response);
    });
    vi.stubGlobal("fetch", fetchMock);

    const view = renderComparisonOverview("hepu");
    await screen.findByRole("combobox", { name: "前置窗口" });
    await waitFor(() => expect((screen.getByRole("combobox", { name: "前置窗口" }) as HTMLSelectElement).disabled).toBe(false));
    fireEvent.change(screen.getByRole("combobox", { name: "前置窗口" }), { target: { value: "window-before" } });
    fireEvent.change(screen.getByRole("combobox", { name: "后置窗口" }), { target: { value: "window-after" } });
    fireEvent.click(screen.getByRole("button", { name: "比较两个窗口" }));
    await waitFor(() => expect(fetchMock).toHaveBeenCalledWith(
      expect.stringContaining("/discovery/windows/compare"),
      expect.objectContaining({ method: "GET", signal: expect.any(AbortSignal) }),
    ));

    view.setBrand("mediste");
    expect(await screen.findByText("暂无已关闭窗口")).toBeTruthy();
    lateComparison.resolve({
      ok: true,
      status: 200,
      json: async () => comparableWindows,
    } as Response);
    await waitFor(() => expect(screen.queryByText("+20.0 个百分点")).toBeNull());
    expect(screen.queryByText("比较结果品牌与当前选择不一致。")).toBeNull();
  });

  it("keeps comparison disabled when only one window is available", async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      const body = url.includes("/discovery/windows?")
        ? { ...comparisonWindows, items: [comparisonWindows.items[0]] }
        : url.includes("/discovery/metrics")
          ? emptyDiscoveryMetrics
          : url.includes("/content-strategy")
            ? []
            : legacyOverview;
      return { ok: true, status: 200, json: async () => body } as Response;
    });
    vi.stubGlobal("fetch", fetchMock);

    renderComparisonOverview("hepu");
    await screen.findByRole("combobox", { name: "前置窗口" });
    await waitFor(() => expect((screen.getByRole("combobox", { name: "前置窗口" }) as HTMLSelectElement).disabled).toBe(false));
    fireEvent.change(screen.getByRole("combobox", { name: "前置窗口" }), { target: { value: "window-before" } });
    expect(screen.getByRole("button", { name: "比较两个窗口" }).hasAttribute("disabled")).toBe(true);
    expect(fetchMock.mock.calls.some(([input]) => String(input).includes("/discovery/windows/compare"))).toBe(false);
  });

  it("shows comparison failures without retaining previous metrics", async () => {
    let comparisonRequests = 0;
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes("/discovery/windows/compare")) {
        comparisonRequests += 1;
        if (comparisonRequests === 1) {
          return { ok: true, status: 200, json: async () => comparableWindows } as Response;
        }
        return { ok: false, status: 503, json: async () => ({ detail: "比较服务暂不可用" }) } as Response;
      }
      const body = url.includes("/discovery/windows?")
        ? comparisonWindows
        : url.includes("/discovery/metrics")
          ? emptyDiscoveryMetrics
          : url.includes("/content-strategy")
            ? []
            : legacyOverview;
      return { ok: true, status: 200, json: async () => body } as Response;
    });
    vi.stubGlobal("fetch", fetchMock);

    renderComparisonOverview("hepu");
    await screen.findByRole("combobox", { name: "前置窗口" });
    await waitFor(() => expect((screen.getByRole("combobox", { name: "前置窗口" }) as HTMLSelectElement).disabled).toBe(false));
    fireEvent.change(screen.getByRole("combobox", { name: "前置窗口" }), { target: { value: "window-before" } });

    fireEvent.change(screen.getByRole("combobox", { name: "后置窗口" }), { target: { value: "window-after" } });
    fireEvent.click(screen.getByRole("button", { name: "比较两个窗口" }));
    expect(await screen.findAllByText("+20.0 个百分点")).toHaveLength(3);

    fireEvent.click(screen.getByRole("button", { name: "比较两个窗口" }));
    expect((await screen.findByRole("alert")).textContent).toContain("比较服务暂不可用");
    expect(comparisonRequests).toBe(2);
    expect(document.querySelector(".discovery-window-result")).toBeNull();
  });

});
