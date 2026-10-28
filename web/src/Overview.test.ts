import { describe, expect, it } from "vitest";
import { groupDiagnosisRows } from "./Overview";
import type { Diagnosis } from "./types";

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
