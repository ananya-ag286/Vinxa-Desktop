import { IPC } from "../shared/contract";
import * as v from "./validate";

type Register = (channel: string, handler: (...args: unknown[]) => Promise<unknown>) => void;
type Client = { request(method: string, path: string, body: unknown): Promise<unknown> };

export function registerSuggestionActions(handle: Register, backend: Client) {
  function submit(action: "accept" | "dismiss", id: unknown, seg: unknown, key: unknown, revision: unknown, name?: unknown) {
    const suggestion = v.suggestionId(seg);
    const path = `/sessions/${v.sessionId(id)}/speakers/suggestions/${suggestion}/${action}`;
    const body = action === "accept" ? { name: v.speakerName(name) } : {};
    if (!suggestion.startsWith("mw:")) {
      if (key != null || revision != null) throw new v.InvalidInput("Unexpected meeting evidence.");
      return backend.request("POST", path, body);
    }
    const expected = v.nameKey(key);
    if (!expected || typeof revision !== "number" || !Number.isSafeInteger(revision) || revision < 1) {
      throw new v.InvalidInput("Missing or invalid meeting evidence.");
    }
    return backend.request("POST", path, { ...body, expected_name_key: expected, expected_revision: revision });
  }
  handle(IPC.acceptSpeakerSuggestion, (id, seg, name, key, revision) => submit("accept", id, seg, key, revision, name));
  handle(IPC.dismissSpeakerSuggestion, (id, seg, key, revision) => submit("dismiss", id, seg, key, revision));
}
