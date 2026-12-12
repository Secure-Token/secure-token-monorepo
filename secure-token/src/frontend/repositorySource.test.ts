import { describe, expect, it } from "vitest";
import { repositorySourcePayload } from "./repositorySource";

describe("repository connection source selection", () => {
  it("routes an HTTPS git link to the remote checkout input", () => {
    expect(repositorySourcePayload(" https://github.com/acme/product.git ")).toEqual({
      repository_url: "https://github.com/acme/product.git",
    });
  });

  it("routes an absolute local checkout to the local path input", () => {
    expect(repositorySourcePayload(" D:\\workspace\\product ")).toEqual({
      repository_path: "D:\\workspace\\product",
    });
  });
});
