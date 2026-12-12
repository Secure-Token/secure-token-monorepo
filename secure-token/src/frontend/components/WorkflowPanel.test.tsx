import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { StateNote, UsageTable } from "./WorkflowPanel";

describe("WorkflowPanel pieces", () => {
  it("never renders missing usage as zero", () => {
    const html = renderToStaticMarkup(
      <UsageTable rows={[{ stage: "IMPLEMENTATION", provider: "anthropic", execution_class: "CENTRAL", calls: 3,
                           failed_calls: 1, actual_tokens: 1200, estimated_tokens: 0, missing_usage_calls: 2 }]} />,
    );
    expect(html).toContain("usage MISSING for 2 call(s)");
    expect(html).toContain("1 failed");
  });

  it("distinguishes forbidden, not found, empty and error states", () => {
    expect(renderToStaticMarkup(<StateNote state={{ kind: "FORBIDDEN" }} empty="none" />)).toContain("do not have access");
    expect(renderToStaticMarkup(<StateNote state={{ kind: "NOT_FOUND" }} empty="none" />)).toContain("Not found");
    expect(renderToStaticMarkup(<StateNote state={{ kind: "EMPTY" }} empty="Nothing yet" />)).toContain("Nothing yet");
    expect(renderToStaticMarkup(<StateNote state={{ kind: "ERROR", message: "boom" }} empty="" />)).toContain("Error: boom");
    expect(renderToStaticMarkup(<StateNote state={{ kind: "READY", data: [] }} empty="" />)).toBe("");
  });
});
