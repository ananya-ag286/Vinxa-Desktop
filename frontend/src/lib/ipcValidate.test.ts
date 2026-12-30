import { describe, expect, it } from "vitest";
import { InvalidInput, nameKey, suggestionId } from "../../../electron/main/validate";

describe("IPC validators for name suggestions", () => {
  it("accepts a transcript line id or a meeting-window suggestion id, nothing else", () => {
    expect(suggestionId("123e4567-e89b-12d3-a456-426614174000")).toBe("123e4567-e89b-12d3-a456-426614174000");
    expect(suggestionId("mw:remote-3")).toBe("mw:remote-3");
    for (const bad of ["mw:remote-", "mw:remote-1/../x", "mw:remote-1234", "remote-1", "", "../../x", 5, null, undefined]) {
      expect(() => suggestionId(bad)).toThrow(InvalidInput);
    }
  });
  it("accepts an optional bounded name key", () => {
    expect(nameKey(undefined)).toBeUndefined();
    expect(nameKey("rahul sharma")).toBe("rahul sharma");
    for (const bad of ["", "x".repeat(81), 3, {}]) expect(() => nameKey(bad)).toThrow(InvalidInput);
  });
});