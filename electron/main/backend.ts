// Owns the Python backend child process, the authenticated loopback REST client and the event WebSocket.
// The per-launch token lives only here (never sent to renderers, never in URLs or logs).
import { spawn, type ChildProcess } from "node:child_process";
import { randomBytes } from "node:crypto";
import { EventEmitter } from "node:events";
import { existsSync } from "node:fs";
import { join } from "node:path";
import WebSocket from "ws";
import type { ApiErrorDetail, BackendStatus, EventEnvelope } from "../shared/contract";

export class BackendError extends Error {
  constructor(public detail: ApiErrorDetail, public status: number) {
    super(detail.message);
  }
}

const unavailable = (message = "The Vinxa background service is not running."): ApiErrorDetail => ({
  code: "BACKEND_UNAVAILABLE", message, retryable: true, request_id: null,
});

export interface BackendOptions {
  repoRoot: string;
  dataDir: string;
  dev: boolean;
}

export class Backend extends EventEmitter {
  status: BackendStatus = "stopped";
  error: string | null = null;
  eventsConnected = false;
  private child: ChildProcess | null = null;
  private token = randomBytes(32).toString("base64url");
  private port = 0;
  private ws: WebSocket | null = null;
  private wsRetry = 0;
  private stopping = false;

  constructor(private opts: BackendOptions) {
    super();
  }

  private pythonPath(): string {
    return join(this.opts.repoRoot, "backend", ".venv", "Scripts", "python.exe");
  }

  start(): Promise<void> {
    const python = this.pythonPath();
    if (!existsSync(python)) {
      this.setStatus("failed", "Python environment not found at backend\\.venv. Run the setup steps in README.");
      return Promise.reject(new Error(this.error ?? "backend missing"));
    }
    this.setStatus("starting", null);
    const args = ["-m", "app.main", "--data-dir", this.opts.dataDir];
    if (this.opts.dev) args.push("--dev");
    // Developer replay variables are only forwarded in unpackaged dev runs.
    const env: NodeJS.ProcessEnv = { ...process.env, PYTHONUNBUFFERED: "1", PYTHONIOENCODING: "utf-8" };
    if (!this.opts.dev) {
      delete env.VINXA_DEV_REPLAY_MIC;
      delete env.VINXA_DEV_REPLAY_SYSTEM;
    }
    const child = spawn(python, args, {
      cwd: join(this.opts.repoRoot, "backend"),
      env,
      stdio: ["pipe", "pipe", "pipe"],
      windowsHide: true,
      shell: false,
    });
    this.child = child;
    child.stdin?.write(`${this.token}\n`); // stdin stays open: closing it tells the backend to exit
    child.stderr?.on("data", (d: Buffer) => process.stderr.write(`[backend] ${d}`));

    return new Promise((resolve, reject) => {
      let buffer = "";
      const timeout = setTimeout(() => {
        this.setStatus("failed", "The background service did not start in time.");
        reject(new Error("backend start timeout"));
      }, 30_000);
      child.stdout?.on("data", (d: Buffer) => {
        buffer += d.toString("utf8");
        let nl: number;
        while ((nl = buffer.indexOf("\n")) >= 0) {
          const line = buffer.slice(0, nl).trim();
          buffer = buffer.slice(nl + 1);
          if (line.startsWith("VINXA_READY ")) {
            try {
              this.port = Number(JSON.parse(line.slice(12)).port);
            } catch {
              continue;
            }
            clearTimeout(timeout);
            this.setStatus("ready", null);
            this.connectEvents();
            resolve();
          } else if (line.startsWith("VINXA_FATAL")) {
            clearTimeout(timeout);
            this.setStatus("failed", line.includes("already running")
              ? "Another copy of Vinxa is already using your sessions. Close it and restart Vinxa."
              : "The background service failed to start.");
            reject(new Error(line));
          }
        }
      });
      child.on("exit", (code) => {
        clearTimeout(timeout);
        this.child = null;
        this.ws?.terminate();
        if (!this.stopping) {
          this.setStatus("failed", `The background service stopped unexpectedly (exit ${code ?? "?"}).`);
          reject(new Error("backend exited"));
        } else {
          this.setStatus("stopped", null);
        }
      });
    });
  }

  private setStatus(status: BackendStatus, error: string | null) {
    this.status = status;
    this.error = error;
    this.emit("status");
  }

  async request<T>(method: string, path: string, body?: unknown): Promise<T> {
    if (this.status !== "ready") throw new BackendError(unavailable(this.error ?? undefined), 503);
    let res: Response;
    try {
      res = await fetch(`http://127.0.0.1:${this.port}/api/v1${path}`, {
        method,
        headers: { Authorization: `Bearer ${this.token}`, ...(body !== undefined ? { "Content-Type": "application/json" } : {}) },
        body: body !== undefined ? JSON.stringify(body) : undefined,
      });
    } catch {
      throw new BackendError(unavailable(), 503);
    }
    if (res.status === 204) return undefined as T;
    const contentType = res.headers.get("content-type") ?? "";
    if (!contentType.includes("application/json")) {
      if (!res.ok) throw new BackendError(unavailable("Unexpected response from the background service."), res.status);
      return (await res.text()) as T;
    }
    const json = (await res.json()) as { error?: ApiErrorDetail };
    if (!res.ok) {
      throw new BackendError(json.error ?? { code: "INTERNAL_ERROR", message: "Something went wrong.", retryable: true, request_id: null }, res.status);
    }
    return json as T;
  }

  async requestText(path: string): Promise<{ text: string; filename: string | null }> {
    if (this.status !== "ready") throw new BackendError(unavailable(), 503);
    const res = await fetch(`http://127.0.0.1:${this.port}/api/v1${path}`, { headers: { Authorization: `Bearer ${this.token}` } });
    if (!res.ok) {
      const json = (await res.json().catch(() => ({}))) as { error?: ApiErrorDetail };
      throw new BackendError(json.error ?? unavailable("Export failed."), res.status);
    }
    return { text: await res.text(), filename: res.headers.get("x-suggested-filename") };
  }

  private connectEvents() {
    if (this.stopping || this.status !== "ready") return;
    const ws = new WebSocket(`ws://127.0.0.1:${this.port}/api/v1/events`, {
      headers: { Authorization: `Bearer ${this.token}` },
      perMessageDeflate: false,
    });
    this.ws = ws;
    ws.on("open", () => {
      this.wsRetry = 0;
      this.eventsConnected = true;
      this.emit("status");
    });
    ws.on("message", (data) => {
      try {
        this.emit("event", JSON.parse(data.toString()) as EventEnvelope);
      } catch {
        /* ignore malformed */
      }
    });
    ws.on("close", () => {
      this.eventsConnected = false;
      this.emit("status");
      if (this.stopping || this.status !== "ready") return;
      const delay = Math.min(5000, 250 * 2 ** this.wsRetry++);
      setTimeout(() => this.connectEvents(), delay);
    });
    ws.on("error", () => ws.close());
  }

  /** Bounded shutdown: closing stdin makes the backend stop recording, save and exit. */
  async stop(): Promise<void> {
    this.stopping = true;
    this.ws?.close();
    const child = this.child;
    if (!child) return;
    await new Promise<void>((resolve) => {
      const kill = setTimeout(() => {
        child.kill();
        resolve();
      }, 6000);
      child.once("exit", () => {
        clearTimeout(kill);
        resolve();
      });
      child.stdin?.end();
    });
  }
}
