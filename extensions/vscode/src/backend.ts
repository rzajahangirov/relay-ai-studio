import { ChildProcessWithoutNullStreams, spawn } from "child_process";
import * as readline from "readline";

export interface RpcEventListener {
  (event: Record<string, unknown>): void;
}

interface PendingRequest {
  resolve: (value: unknown) => void;
  reject: (reason: Error) => void;
  timer: ReturnType<typeof setTimeout>;
}

export class StudioBackendClient {
  private proc: ChildProcessWithoutNullStreams | null = null;
  private nextId = 1;
  private pending = new Map<number, PendingRequest>();
  private listeners = new Set<RpcEventListener>();
  private stderrTail: string[] = [];

  constructor(
    private readonly executablePath: string,
    private readonly workspaceCwd: string
  ) {}

  public onEvent(listener: RpcEventListener): () => void {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  }

  public ensureStarted(): void {
    if (this.proc && !this.proc.killed && this.proc.exitCode === null) {
      return;
    }
    this.stderrTail = [];
    const child = spawn(this.executablePath, ["studio", "--cwd", this.workspaceCwd], {
      cwd: this.workspaceCwd,
      stdio: ["pipe", "pipe", "pipe"],
      windowsHide: true,
    });
    this.proc = child;

    const rl = readline.createInterface({ input: child.stdout, crlfDelay: Infinity });
    rl.on("line", (line) => {
      if (this.proc !== child) return;
      const trimmed = line.trim();
      if (!trimmed) {
        return;
      }
      let msg: Record<string, unknown>;
      try {
        msg = JSON.parse(trimmed);
      } catch {
        return;
      }
      if (msg.method === "studio/event" && msg.params && typeof msg.params === "object") {
        for (const fn of this.listeners) {
          try {
            fn(msg.params as Record<string, unknown>);
          } catch {
            // ignore UI listener errors
          }
        }
        return;
      }
      const id = typeof msg.id === "number" ? msg.id : null;
      if (id !== null && this.pending.has(id)) {
        const entry = this.pending.get(id)!;
        this.pending.delete(id);
        clearTimeout(entry.timer);
        if (msg.error && typeof msg.error === "object") {
          const errMsg = String((msg.error as Record<string, unknown>).message || "Studio backend error");
          entry.reject(new Error(errMsg));
        } else {
          entry.resolve(msg.result);
        }
      }
    });

    child.stderr.on("data", (chunk: Buffer) => {
      const text = chunk.toString("utf8").trim();
      if (text) {
        this.stderrTail.push(text);
        if (this.stderrTail.length > 10) {
          this.stderrTail.shift();
        }
      }
    });

    child.on("exit", (code) => {
      if (this.proc !== child) return;
      const tail = this.stderrTail.join(" | ");
      const reason = new Error(`Relay AI Studio backend exited (${code ?? "terminated"})${tail ? ": " + tail : ""}`);
      this.proc = null;
      this.failPending(reason);
    });

    child.on("error", (err) => {
      if (this.proc !== child) return;
      this.proc = null;
      this.failPending(err);
    });
  }

  public call(method: string, params: Record<string, unknown> = {}): Promise<unknown> {
    this.ensureStarted();
    const child = this.proc;
    if (!child || !child.stdin.writable) {
      return Promise.reject(new Error("Relay AI Studio backend process is not writable."));
    }
    const id = this.nextId++;
    const payload = JSON.stringify({ jsonrpc: "2.0", id, method, params }) + "\n";
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => {
        this.pending.delete(id);
        reject(new Error("Relay AI Studio backend request timed out."));
      }, 55000);
      this.pending.set(id, { resolve, reject, timer });
      child.stdin.write(payload, "utf8", (err) => {
        if (err && this.pending.has(id)) {
          this.pending.delete(id);
          clearTimeout(timer);
          reject(err);
        }
      });
    });
  }

  public dispose(): void {
    const child = this.proc;
    this.proc = null;
    if (child) {
      try {
        child.stdin.end();
      } catch {
        // ignore
      }
      const timer = setTimeout(() => {
        if (child.exitCode === null) child.kill();
      }, 5000);
      child.once("exit", () => clearTimeout(timer));
    }
    this.failPending(new Error("Relay AI Studio backend was closed."));
  }

  private failPending(reason: Error): void {
    for (const request of this.pending.values()) {
      clearTimeout(request.timer);
      request.reject(reason);
    }
    this.pending.clear();
  }
}
