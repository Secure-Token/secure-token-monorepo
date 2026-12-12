import {
  CommandCheckArguments,
  EvaluationCheck,
  EvaluationChecks,
  RunCommandExecutable,
  RunTestsExecutable,
} from "../types";

/** The reevaluate flow always produces a successor version with exactly this criterion. */
export const REVIEW_CRITERION_CODE = "AC-01";

export type CheckKind = "run_tests" | "run_command" | "file_exists" | "file_changed" | "file_unchanged";

export const CHECK_KIND_LABELS: Record<CheckKind, string> = {
  run_tests: "Run tests",
  run_command: "Run command",
  file_exists: "File exists",
  file_changed: "File changed",
  file_unchanged: "File unchanged",
};

export const CHECK_KINDS = Object.keys(CHECK_KIND_LABELS) as CheckKind[];

export const RUN_TESTS_EXECUTABLES: RunTestsExecutable[] = ["pytest", "python", "python.exe", "npm"];
export const RUN_COMMAND_EXECUTABLES: RunCommandExecutable[] = ["python", "python.exe", "pytest", "ruff", "git", "npm", "node"];
export const TIMEOUT_MIN_SECONDS = 1;
export const TIMEOUT_MAX_SECONDS = 900;

/** Editor-side representation of a check. All fields are kept as strings so inputs stay controlled. */
export type CheckDraft = {
  key: string;
  kind: CheckKind;
  /** "" means "use the backend default" (run_tests only). */
  executable: string;
  argumentsText: string;
  workingDirectory: string;
  timeoutSeconds: string;
  path: string;
};

let draftCounter = 0;
function nextKey(): string {
  draftCounter += 1;
  return `check-${draftCounter}`;
}

export function isFileKind(kind: CheckKind): kind is "file_exists" | "file_changed" | "file_unchanged" {
  return kind === "file_exists" || kind === "file_changed" || kind === "file_unchanged";
}

/**
 * Splits a space-separated argument string into an array. Single or double quotes group
 * words containing spaces (`-k "slow and not db"` -> ["-k", "slow and not db"]).
 */
export function splitArguments(text: string): string[] {
  const result: string[] = [];
  let current = "";
  let inToken = false;
  let quote: '"' | "'" | null = null;
  for (const char of text) {
    if (quote) {
      if (char === quote) quote = null;
      else current += char;
    } else if (char === '"' || char === "'") {
      quote = char;
      inToken = true;
    } else if (/\s/.test(char)) {
      if (inToken) result.push(current);
      current = "";
      inToken = false;
    } else {
      current += char;
      inToken = true;
    }
  }
  if (inToken) result.push(current);
  return result;
}

/** Inverse of splitArguments: quotes any argument that would not survive a plain split. */
export function joinArguments(args: string[]): string {
  return args.map((arg) => {
    if (arg !== "" && !/[\s"']/.test(arg)) return arg;
    return arg.includes('"') ? `'${arg}'` : `"${arg}"`;
  }).join(" ");
}

export function createDraft(kind: CheckKind = "run_tests"): CheckDraft {
  return {
    key: nextKey(),
    kind,
    executable: kind === "run_command" ? "python" : "",
    argumentsText: "",
    workingDirectory: "",
    timeoutSeconds: "",
    path: "",
  };
}

/** Changes a draft's kind, keeping compatible fields and fixing an executable the new tool rejects. */
export function changeDraftKind(draft: CheckDraft, kind: CheckKind): CheckDraft {
  let executable = draft.executable;
  if (kind === "run_tests" && executable && !(RUN_TESTS_EXECUTABLES as string[]).includes(executable)) executable = "";
  if (kind === "run_command" && !executable) executable = "python";
  return { ...draft, kind, executable };
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

/** Reads the checks declared for one criterion from a version's formal_spec_json, ignoring malformed entries. */
export function readEvaluationChecks(
  formalSpec: Record<string, unknown> | null | undefined,
  criterionCode: string = REVIEW_CRITERION_CODE,
): EvaluationCheck[] {
  const all = formalSpec?.evaluation_checks;
  if (!isRecord(all)) return [];
  const list = all[criterionCode];
  if (!Array.isArray(list)) return [];
  return list.filter((item): item is EvaluationCheck => {
    if (!isRecord(item)) return false;
    if (item.type === "command") {
      return (item.tool_name === "run_tests" || item.tool_name === "run_command") && isRecord(item.arguments);
    }
    return isFileKind(item.type as CheckKind) && typeof item.path === "string";
  });
}

export function checkToDraft(check: EvaluationCheck): CheckDraft {
  if (check.type !== "command") {
    return { ...createDraft(check.type), path: check.path };
  }
  const args = check.arguments;
  const argList = Array.isArray(args.arguments) ? args.arguments.map(String) : [];
  return {
    key: nextKey(),
    kind: check.tool_name,
    executable: typeof args.executable === "string" ? args.executable : check.tool_name === "run_command" ? "python" : "",
    argumentsText: joinArguments(argList),
    workingDirectory: typeof args.working_directory === "string" ? args.working_directory : "",
    timeoutSeconds: typeof args.timeout_seconds === "number" ? String(args.timeout_seconds) : "",
    path: "",
  };
}

export function draftsFromFormalSpec(formalSpec: Record<string, unknown> | null | undefined): CheckDraft[] {
  return readEvaluationChecks(formalSpec).map(checkToDraft);
}

/** Returns a user-facing message for the first invalid draft, or null when all drafts can be saved. */
export function validateDrafts(drafts: CheckDraft[]): string | null {
  for (const [index, draft] of drafts.entries()) {
    const label = `Check ${index + 1} (${CHECK_KIND_LABELS[draft.kind]})`;
    if (isFileKind(draft.kind)) {
      if (!draft.path.trim()) return `${label} needs a file path.`;
      continue;
    }
    if (draft.kind === "run_command" && !draft.executable.trim()) return `${label} needs an executable.`;
    const timeout = draft.timeoutSeconds.trim();
    if (timeout) {
      const value = Number(timeout);
      if (!Number.isInteger(value) || value < TIMEOUT_MIN_SECONDS || value > TIMEOUT_MAX_SECONDS) {
        return `${label} timeout must be a whole number of seconds between ${TIMEOUT_MIN_SECONDS} and ${TIMEOUT_MAX_SECONDS}.`;
      }
    }
  }
  return null;
}

/** Converts one draft to the API shape, omitting empty optional fields so backend defaults apply. */
export function draftToCheck(draft: CheckDraft): EvaluationCheck {
  if (isFileKind(draft.kind)) return { type: draft.kind, path: draft.path.trim() };
  const args: CommandCheckArguments = {};
  const executable = draft.executable.trim();
  if (executable) args.executable = executable;
  const argList = splitArguments(draft.argumentsText);
  if (argList.length > 0) args.arguments = argList;
  const workingDirectory = draft.workingDirectory.trim();
  if (workingDirectory) args.working_directory = workingDirectory;
  const timeout = draft.timeoutSeconds.trim();
  if (timeout) args.timeout_seconds = Number(timeout);
  return { type: "command", tool_name: draft.kind, arguments: args };
}

/** Builds the full `evaluation_checks` request object; `{}` when no checks remain (clears them). */
export function draftsToPayload(drafts: CheckDraft[], criterionCode: string = REVIEW_CRITERION_CODE): EvaluationChecks {
  if (drafts.length === 0) return {};
  return { [criterionCode]: drafts.map(draftToCheck) };
}

/** One-line human summary used by the read-only view. */
export function describeCheck(check: EvaluationCheck): string {
  if (check.type !== "command") return `${CHECK_KIND_LABELS[check.type]}: ${check.path}`;
  const args = check.arguments;
  const executable = args.executable || (check.tool_name === "run_tests" ? "pytest" : "");
  const command = [executable, joinArguments(Array.isArray(args.arguments) ? args.arguments.map(String) : [])].filter(Boolean).join(" ");
  const details = [
    args.working_directory && args.working_directory !== "." ? `in ${args.working_directory}` : null,
    typeof args.timeout_seconds === "number" ? `timeout ${args.timeout_seconds}s` : null,
  ].filter(Boolean);
  return `${CHECK_KIND_LABELS[check.tool_name]}: ${command}${details.length ? ` (${details.join(", ")})` : ""}`;
}
