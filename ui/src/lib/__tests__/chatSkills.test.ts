import { describe, expect, it } from "vite-plus/test";
import { applySkill, matchSkills, skillInvocation, skillToken } from "../chatSkills";

const skills = [
  { name: "qdash", description: "Query a running QDash instance." },
  { name: "qdash-characterization", description: "Remeasure T1 and T2 of named qubits." },
  { name: "qdash-one-qubit-calibration", description: "Calibrate single qubits." },
  { name: "qcaleval", description: "Evaluate calibration plots." },
];

describe("skillToken", () => {
  const query = (value: string, caret?: number) => skillToken(value, caret)?.query ?? null;

  it("reads the name typed after a leading slash, with or without skill:", () => {
    expect(skillToken("/")).toEqual({ query: "", start: 0, end: 1 });
    expect(query("/cal")).toBe("cal");
    expect(query("/skill:")).toBe("");
    expect(query("/skill:qdash-ch")).toBe("qdash-ch");
  });

  it("finds a command after whitespace, up to the caret", () => {
    expect(skillToken("explain T1 /rev")).toEqual({ query: "rev", start: 11, end: 15 });
    expect(skillToken("> quote\n\n/q")).toEqual({ query: "q", start: 9, end: 11 });
    expect(query(" /cal")).toBe("cal");
    // The caret inside a command reads the name before it; the command spans the whole word.
    expect(skillToken("/review now", 3)).toEqual({ query: "re", start: 0, end: 7 });
  });

  it("is null once arguments start, inside a word, or after a leading skill command", () => {
    expect(query("/skill:qdash ")).toBeNull();
    expect(query("/cal\n")).toBeNull();
    expect(query("a/cal")).toBeNull();
    expect(query("")).toBeNull();
    expect(query("/skill:qdash T1 /cal")).toBeNull();
    expect(query("/review now", 9)).toBeNull();
  });
});

describe("applySkill", () => {
  const apply = (value: string, caret?: number) =>
    applySkill(value, skillToken(value, caret)!, "review");

  it("replaces a leading command and keeps what follows as arguments", () => {
    expect(apply("/rev")).toEqual({ value: "/skill:review ", caret: 14 });
    expect(apply("/rev  Q0 and Q1", 4)).toEqual({ value: "/skill:review Q0 and Q1", caret: 14 });
    expect(apply("  /rev")).toEqual({ value: "/skill:review ", caret: 14 });
  });

  it("moves a later command to the start, where the runtime reads it", () => {
    expect(apply("explain T1 /rev")).toEqual({
      value: "/skill:review\nexplain T1",
      caret: 24,
    });
    expect(apply("explain /rev now", 12)).toEqual({
      value: "/skill:review\nexplain now",
      caret: 22,
    });
    // A quote keeps its own lines, so it stays a blockquote.
    expect(apply("> quoted\n\n/rev").value).toBe("/skill:review\n> quoted\n\n");
  });
});

describe("matchSkills", () => {
  it("lists every skill for an empty query", () => {
    expect(matchSkills(skills, "")).toEqual(skills);
  });

  it("ranks name prefixes, then names containing the query, then descriptions", () => {
    expect(matchSkills(skills, "QC").map((s) => s.name)).toEqual(["qcaleval"]);
    expect(matchSkills(skills, "cal").map((s) => s.name)).toEqual([
      "qdash-one-qubit-calibration",
      "qcaleval",
    ]);
    const ranked = [
      { name: "plot", description: "Calibration plots." },
      { name: "x-cal" },
      { name: "cal-x" },
    ];
    expect(matchSkills(ranked, "cal").map((s) => s.name)).toEqual(["cal-x", "x-cal", "plot"]);
    expect(matchSkills(skills, "t1").map((s) => s.name)).toEqual(["qdash-characterization"]);
    expect(matchSkills(skills, "nothing")).toEqual([]);
  });

  it("tolerates a skill without a description", () => {
    expect(matchSkills([{ name: "bare" }], "x")).toEqual([]);
  });
});

describe("skillInvocation", () => {
  it("spells the pi command and leaves room for arguments", () => {
    expect(skillInvocation("qdash-characterization")).toBe("/skill:qdash-characterization ");
  });
});
