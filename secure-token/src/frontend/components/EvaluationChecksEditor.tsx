import {
  CHECK_KIND_LABELS,
  CHECK_KINDS,
  CheckDraft,
  CheckKind,
  REVIEW_CRITERION_CODE,
  RUN_COMMAND_EXECUTABLES,
  RUN_TESTS_EXECUTABLES,
  TIMEOUT_MAX_SECONDS,
  TIMEOUT_MIN_SECONDS,
  changeDraftKind,
  createDraft,
  describeCheck,
  draftToCheck,
  isFileKind,
  validateDrafts,
} from "./evaluationChecks";

type Props = {
  drafts: CheckDraft[];
  readOnly: boolean;
  onChange: (drafts: CheckDraft[]) => void;
};

export function EvaluationChecksEditor({ drafts, readOnly, onChange }: Props) {
  const validationError = readOnly ? null : validateDrafts(drafts);

  const update = (key: string, patch: Partial<CheckDraft>) =>
    onChange(drafts.map((draft) => (draft.key === key ? { ...draft, ...patch } : draft)));
  const changeKind = (key: string, kind: CheckKind) =>
    onChange(drafts.map((draft) => (draft.key === key ? changeDraftKind(draft, kind) : draft)));
  const remove = (key: string) => onChange(drafts.filter((draft) => draft.key !== key));

  return (
    <section className="evaluation-checks" aria-label={`Evaluation checks for ${REVIEW_CRITERION_CODE}`}>
      <div className="card-header">
        <strong>Evaluation checks · {REVIEW_CRITERION_CODE}</strong>
        <span className="badge">{drafts.length} {drafts.length === 1 ? "check" : "checks"}</span>
      </div>
      <p className="muted-text">
        {readOnly
          ? "Approved together with the requirement. These checks decide how the task is verified."
          : "Approving the requirement also approves how it will be verified."}
      </p>

      {drafts.length === 0 && (
        <p className="muted-text evaluation-checks-empty">
          No checks declared. Without declared checks the evaluation can only be advisory
          (INCONCLUSIVE / NOT_ASSESSED), never PASS.
        </p>
      )}

      {readOnly ? (
        drafts.length > 0 && (
          <ul className="evaluation-checks-readonly">
            {drafts.map((draft) => <li key={draft.key}><code>{describeCheck(draftToCheck(draft))}</code></li>)}
          </ul>
        )
      ) : (
        <>
          {drafts.length > 0 && (
            <ol className="sub-list evaluation-checks-list">
              {drafts.map((draft, index) => {
                const number = index + 1;
                const executables = draft.kind === "run_tests" ? RUN_TESTS_EXECUTABLES : RUN_COMMAND_EXECUTABLES;
                return (
                  <li key={draft.key} className="sub-item">
                    <div className="evaluation-check-fields">
                      <label>
                        <span>Check {number} type</span>
                        <select className="field" value={draft.kind} onChange={(e) => changeKind(draft.key, e.target.value as CheckKind)}>
                          {CHECK_KINDS.map((kind) => <option key={kind} value={kind}>{CHECK_KIND_LABELS[kind]}</option>)}
                        </select>
                      </label>

                      {isFileKind(draft.kind) ? (
                        <label className="evaluation-check-wide">
                          <span>Check {number} file path</span>
                          <input
                            className="field"
                            value={draft.path}
                            placeholder="src/module/file.py"
                            required
                            aria-invalid={!draft.path.trim()}
                            onChange={(e) => update(draft.key, { path: e.target.value })}
                          />
                        </label>
                      ) : (
                        <>
                          <label>
                            <span>Check {number} executable</span>
                            <select className="field" value={draft.executable} onChange={(e) => update(draft.key, { executable: e.target.value })}>
                              {draft.kind === "run_tests" && <option value="">pytest (default)</option>}
                              {executables.map((exe) => <option key={exe} value={exe}>{exe}</option>)}
                            </select>
                          </label>
                          <label className="evaluation-check-wide">
                            <span>Check {number} arguments (space-separated)</span>
                            <input
                              className="field"
                              value={draft.argumentsText}
                              placeholder={draft.kind === "run_tests" ? "-q tests/test_module.py" : "-m mypy src"}
                              onChange={(e) => update(draft.key, { argumentsText: e.target.value })}
                            />
                          </label>
                          <label>
                            <span>Check {number} working directory (optional)</span>
                            <input
                              className="field"
                              value={draft.workingDirectory}
                              placeholder="."
                              onChange={(e) => update(draft.key, { workingDirectory: e.target.value })}
                            />
                          </label>
                          <label>
                            <span>Check {number} timeout in seconds (optional)</span>
                            <input
                              className="field"
                              type="number"
                              inputMode="numeric"
                              min={TIMEOUT_MIN_SECONDS}
                              max={TIMEOUT_MAX_SECONDS}
                              value={draft.timeoutSeconds}
                              placeholder="300"
                              onChange={(e) => update(draft.key, { timeoutSeconds: e.target.value })}
                            />
                          </label>
                        </>
                      )}
                    </div>
                    <div className="btn-row">
                      <button type="button" className="btn-danger" onClick={() => remove(draft.key)}>
                        Remove check {number}
                      </button>
                    </div>
                  </li>
                );
              })}
            </ol>
          )}
          {validationError && <p className="evaluation-checks-error" role="alert">{validationError}</p>}
          <div className="btn-row">
            <button type="button" className="btn-secondary" onClick={() => onChange([...drafts, createDraft("run_tests")])}>
              Add evaluation check
            </button>
          </div>
        </>
      )}
    </section>
  );
}
