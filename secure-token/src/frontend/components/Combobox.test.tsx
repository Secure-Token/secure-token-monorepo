import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { Combobox } from "./Combobox";

const render = (value = "", options = [{ value: "u1", label: "Ada", detail: "ada@x.io" }]) =>
  renderToStaticMarkup(createElement(Combobox, { options, value, onChange: () => undefined,
    placeholder: "Click to see everyone", label: "Person to add", emptyText: "Everyone is a member" }));

describe("Combobox", () => {
  it("is an accessible combobox with a search placeholder", () => {
    const html = render();
    expect(html).toContain('role="combobox"');
    expect(html).toContain("Click to see everyone");
  });
  it("shows the picked option in place of the placeholder", () => {
    expect(render("u1")).toContain("Ada · ada@x.io");
  });
});
