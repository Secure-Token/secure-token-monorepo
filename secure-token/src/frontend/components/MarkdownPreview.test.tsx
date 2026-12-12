import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { MarkdownPreview } from "./MarkdownPreview";

const html = (md: string) => renderToStaticMarkup(createElement(MarkdownPreview, { markdown: md }));

describe("MarkdownPreview links and images", () => {
  it("embeds only our own API images and keeps links safe", () => {
    expect(html("![d](/api/v1/projects/p/designs/a/content)")).toContain('<img class="md-image" src="/api/v1/projects/p/designs/a/content"');
    expect(html("![x](https://evil.example/t.png)")).not.toContain("<img");
    expect(html("[docs](https://example.com/a)")).toContain('rel="noopener noreferrer"');
    expect(html("[x](javascript:alert(1))")).not.toContain("href");
  });
});
