import type { ApiErrorDetail, IpcResult, VinxaBridge } from "../../../electron/shared/contract";

declare global {
  interface Window {
    vinxa?: VinxaBridge;
  }
}

export class BridgeError extends Error {
  constructor(public detail: ApiErrorDetail) {
    super(detail.message);
  }
}

export function getBridge(): VinxaBridge | null {
  return typeof window !== "undefined" && window.vinxa ? window.vinxa : null;
}

export function bridge(): VinxaBridge {
  const b = getBridge();
  if (!b) throw new BridgeError({ code: "NO_BRIDGE", message: "Vinxa must be opened as the desktop app.", retryable: false, request_id: null });
  return b;
}

/** Unwraps an IPC result, throwing a BridgeError with a user-presentable message on failure. */
export async function call<T>(p: Promise<IpcResult<T>>): Promise<T> {
  const r = await p;
  if (!r.ok) throw new BridgeError(r.error);
  return r.data;
}

export function errorMessage(e: unknown): string {
  if (e instanceof BridgeError) return e.detail.message;
  return "Something went wrong. Try again.";
}
