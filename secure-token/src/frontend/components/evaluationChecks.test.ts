import { describe, expect, it } from "vitest";
import {
  changeDraftKind,
  checkToDraft,
  createDraft,
  describeCheck,
  draftToCheck,
  draftsFromFormalSpec,
  draftsToPayload,
  joinArguments,
  readEvaluationChecks,
  splitArguments,
  validateDrafts,
} from "./evaluationChecks";
import { EvaluationCheck } from "../types";

describe("splitArguments / joinArguments", () => {
  it("splits on any whitespace and drops empty tokens", () => {
    expect(splitArguments("  -q   tests/test_a.py\t-x ")).toEqual(["-q", "tests/test_a.py", "-x"]);
    expect(splitArguments("")).toEqual([]);
    expect(splitArguments("   ")).toEqual([]);
  });

  it("keeps quoted words together", () => {
    expect(splitArguments('-k "slow and not db" -q')).toEqual(["-k", "slow and not db", "-q"]);
    expect(splitArguments("-m 'a b'")).toEqual(["-m", "a b"]);
    expect(splitArguments('""')).toEqual([""]);
  });

  it("round-trips arguments that contain spaces or quotes", () => {
    const args = ["-k", "slow and not db", 'say "hi"', "", "plain"];
    expect(splitArguments(joinArguments(args))).toEqual(args);
    expect(joinArguments(["-q", "tests"])).toBe("-q tests");
  });
});

describe("draftToCheck / draftsToPayload", () => {
  it("omits empty optional fields so backend defaults apply", () => {
    expect(draftToCheck(createDraft("run_tests"))).toEqual({ type: "command", tool_name: "run_tests", arguments: {} });
  });

  it("includes filled run_tests fields with arguments split into an array", () => {
    const draft = { ...createDraft("run_tests"), executable: "npm", argumentsText: "run test", workingDirectory: " web ", timeoutSeconds: "120" };
    expect(draftToCheck(draft)).toEqual({
      type: "command",
      tool_name: "run_tests",
      arguments: { executable: "npm", arguments: ["run", "test"], working_directory: "web", timeout_seconds: 120 },
    });
  });

  it("builds run_command and file checks without extra keys", () => {
    expect(draftToCheck({ ...createDraft("run_command"), executable: "ruff", argumentsText: "check src" })).toEqual({
      type: "command", tool_name: "run_command", arguments: { executable: "ruff", arguments: ["check", "src"] },
    });
    expect(draftToCheck({ ...createDraft("file_changed"), path: " src/a.py ", argumentsText: "ignored" })).toEqual({
      type: "file_changed", path: "src/a.py",
    });
  });

  it("keys checks under AC-01 and sends {} when all are removed", () => {
    expect(draftsToPayload([{ ...createDraft("file_exists"), path: "README.md" }])).toEqual({
      "AC-01": [{ type: "file_exists", path: "README.md" }],
    });
    expect(draftsToPayload([])).toEqual({});
  });
});

describe("reading checks from formal_spec_json", () => {
  const checks: EvaluationCheck[] = [
    { type: "command", tool_name: "run_tests", arguments: { executable: "pytest", arguments: ["-q", "tests"], timeout_seconds: 60 } },
    { type: "file_unchanged", path: "config.yaml" },
  ];

  it("reads AC-01 checks and ignores malformed entries", () => {
    const spec = { evaluation_checks: { "AC-01": [...checks, { type: "bogus" }, null, { type: "file_exists" }], "AC-02": [] } };
    expect(readEvaluationChecks(spec)).toEqual(checks);
    expect(readEvaluationChecks({})).toEqual([]);
    expect(readEvaluationChecks({ evaluation_checks: "nope" })).toEqual([]);
    expect(readEvaluationChecks(undefined)).toEqual([]);
  });

  it("round-trips existing checks through the editor state", () => {
    const drafts = draftsFromFormalSpec({ evaluation_checks: { "AC-01": checks } });
    expect(drafts.map((d) => d.kind)).toEqual(["run_tests", "file_unchanged"]);
    expect(drafts[0].argumentsText).toBe("-q tests");
    expect(draftsToPayload(drafts)).toEqual({ "AC-01": checks });
  });

  it("gives each draft a distinct key", () => {
    const a = checkToDraft(checks[1]);
    const b = checkToDraft(checks[1]);
    expect(a.key).not.toBe(b.key);
  });
});

describe("validateDrafts and kind changes", () => {
  it("blocks file checks with an empty path", () => {
    expect(validateDrafts([createDraft("run_tests"), { ...createDraft("file_exists"), path: "  " }])).toBe(
      "Check 2 (File exists) needs a file path.",
    );
    expect(validateDrafts([{ ...createDraft("file_exists"), path: "a.txt" }])).toBeNull();
    expect(validateDrafts([])).toBeNull();
  });

  it("rejects out-of-range or fractional timeouts", () => {
    expect(validateDrafts([{ ...createDraft("run_tests"), timeoutSeconds: "901" }])).toMatch(/between 1 and 900/);
    expect(validateDrafts([{ ...createDraft("run_tests"), timeoutSeconds: "1.5" }])).toMatch(/whole number/);
    expect(validateDrafts([{ ...createDraft("run_tests"), timeoutSeconds: "900" }])).toBeNull();
  });

  it("requires an executable for run_command", () => {
    expect(validateDrafts([{ ...createDraft("run_command"), executable: "" }])).toMatch(/needs an executable/);
  });

  it("resets executables the new tool does not accept", () => {
    const command = { ...createDraft("run_command"), executable: "ruff" };
    expect(changeDraftKind(command, "run_tests").executable).toBe("");
    expect(changeDraftKind(createDraft("run_tests"), "run_command").executable).toBe("python");
    expect(changeDraftKind({ ...command, executable: "npm" }, "run_tests").executable).toBe("npm");
  });

  it("describes checks for the read-only view", () => {
    expect(describeCheck({ type: "command", tool_name: "run_tests", arguments: {} })).toBe("Run tests: pytest");
    expect(describeCheck({ type: "command", tool_name: "run_command", arguments: { executable: "git", arguments: ["diff"], working_directory: "pkg", timeout_seconds: 30 } }))
      .toBe("Run command: git diff (in pkg, timeout 30s)");
    expect(describeCheck({ type: "file_exists", path: "README.md" })).toBe("File exists: README.md");
  });
});
