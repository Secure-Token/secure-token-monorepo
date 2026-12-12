import { describe, expect, it } from "vitest";
import { badgeText } from "./notificationUtils";

describe("badgeText", () => {
  it("is empty with nothing unread", () => {
    expect(badgeText(0)).toBe("");
    expect(badgeText(-1)).toBe("");
  });
  it("shows the count", () => {
    expect(badgeText(1)).toBe("1");
    expect(badgeText(99)).toBe("99");
  });
  it("caps at 99+", () => {
    expect(badgeText(100)).toBe("99+");
  });
});
