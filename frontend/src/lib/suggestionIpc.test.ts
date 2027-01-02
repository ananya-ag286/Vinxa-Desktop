import { beforeEach, expect, it, vi } from "vitest";
import type { VinxaBridge } from "../../../electron/shared/contract";
import { registerSuggestionActions } from "../../../electron/main/suggestions";
import { InvalidInput } from "../../../electron/main/validate";

const { handlers, expose } = vi.hoisted(() => ({
  handlers: new Map<string, (...args: unknown[]) => Promise<unknown>>(),
  expose: vi.fn(),
}));
vi.mock("electron", () => ({
  contextBridge: { exposeInMainWorld: expose },
  ipcRenderer: { invoke: (channel: string, ...args: unknown[]) => handlers.get(channel)!(...args) },
}));
import "../../../electron/preload/index";

const bridge: VinxaBridge = expose.mock.calls[0]![1];
const request = vi.fn(async () => ({}));
const id = "123e4567-e89b-12d3-a456-426614174000";
const base = `/sessions/${id}/speakers/suggestions`;
const mw = "mw:remote-1";

beforeEach(() => {
  request.mockClear();
  registerSuggestionActions((channel, fn) => handlers.set(channel, fn), { request });
});

it("routes real preload calls through the main handlers with the displayed evidence", async () => {
  await bridge.acceptSpeakerSuggestion(id, mw, "Priya N.", "priya nair", 7);
  await bridge.dismissSpeakerSuggestion(id, mw, "priya nair", 7);
  const evidence = { expected_name_key: "priya nair", expected_revision: 7 };
  expect(request.mock.calls).toEqual([
    ["POST", `${base}/${mw}/accept`, { ...evidence, name: "Priya N." }],
    ["POST", `${base}/${mw}/dismiss`, evidence],
  ]);
});

it("preserves introduction payloads", async () => {
  await bridge.acceptSpeakerSuggestion(id, id);
  await bridge.dismissSpeakerSuggestion(id, id);
  expect(request.mock.calls).toEqual([
    ["POST", `${base}/${id}/accept`, { name: null }],
    ["POST", `${base}/${id}/dismiss`, {}],
  ]);
});

it("rejects malformed actions before backend access", () => {
  const cases: [string, string?, number?][] = [
    [mw], [mw, "priya"], [mw, undefined, 2], [mw, " ", 1], [mw, "a/b", 1], [mw, "a".repeat(81), 1],
    [id, "priya", 2], ["mw:remote-0", "x", 2], ["mw:remote-1/../x", "x", 2], ["-".repeat(36)],
  ];
  for (const revision of [0, -1, NaN, Infinity, 1.2, 2 ** 53]) cases.push([mw, "priya", revision]);
  for (const [seg, key, revision] of cases) {
    expect(() => bridge.acceptSpeakerSuggestion(id, seg, undefined, key, revision)).toThrow(InvalidInput);
    expect(() => bridge.dismissSpeakerSuggestion(id, seg, key, revision)).toThrow(InvalidInput);
  }
  expect(request).not.toHaveBeenCalled();
});
