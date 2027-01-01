import * as fs from "fs";
import * as os from "os";
import * as path from "path";
import * as vscode from "vscode";
import { execFile } from "child_process";
import { StudioBackendClient } from "./backend";

function defaultDataRoot(folderName: string): string {
  if (process.platform === "win32") {
    const base = process.env.LOCALAPPDATA || path.join(os.homedir(), "AppData", "Local");
    return path.join(base, folderName);
  }
  const xdg = process.env.XDG_DATA_HOME || path.join(os.homedir(), ".local", "share");
  return path.join(xdg, folderName);
}

function resolveExecutablePath(): string {
  const envOverride = process.env.RELAY_AI_EXECUTABLE;
  if (envOverride && fs.existsSync(envOverride)) {
    return envOverride;
  }
  const ext = process.platform === "win32" ? ".exe" : "";
  const candidates = [
    path.join(defaultDataRoot("RelayAIStudio"), "bin", `relay-ai${ext}`),
    path.join(defaultDataRoot("RzaAI"), "bin", `ai-work${ext}`),
  ];
  for (const candidate of candidates) {
    if (fs.existsSync(candidate)) {
      return candidate;
    }
  }
  return `relay-ai${ext}`;
}

class GitHeadContentProvider implements vscode.TextDocumentContentProvider {
  provideTextDocumentContent(uri: vscode.Uri): Promise<string> {
    const query = new URLSearchParams(uri.query);
    const cwd = query.get("cwd") || "";
    const rel = query.get("path") || "";
    if (!cwd || !rel) {
      return Promise.resolve("");
    }
    return new Promise((resolve) => {
      execFile("git", ["show", `HEAD:${rel}`], { cwd, maxBuffer: 4 * 1024 * 1024 }, (err, stdout) => {
        resolve(err ? "" : stdout);
      });
    });
  }
}

class RelayStudioHost {
  private backend: StudioBackendClient | null = null;
  private webviews = new Set<vscode.Webview>();
  private eventUnsub: (() => void) | null = null;
  private panel: vscode.WebviewPanel | null = null;

  constructor(private readonly context: vscode.ExtensionContext) {}

  private workspaceCwd(): string {
    const folder = vscode.workspace.workspaceFolders?.[0];
    if (folder) {
      return folder.uri.fsPath;
    }
    const active = vscode.window.activeTextEditor?.document.uri.fsPath;
    return active ? path.dirname(active) : process.cwd();
  }

  private getConfig(): { exe: string; uiDir: string } {
    const cfg = vscode.workspace.getConfiguration("relayAiStudio");
    const legacyCfg = vscode.workspace.getConfiguration("rzaAiStudio");
    const exe =
      cfg.get<string>("executablePath") ||
      legacyCfg.get<string>("executablePath") ||
      resolveExecutablePath();
    const configuredUi = cfg.get<string>("uiDir") || legacyCfg.get<string>("uiDir") || "";
    const appUi = path.join(defaultDataRoot("RelayAIStudio"), "studio_ui");
    const legacyUi = path.join(defaultDataRoot("RzaAI"), "studio_ui");
    const bundledUi = path.join(this.context.extensionPath, "media", "studio_ui");
    const uiDir =
      configuredUi && fs.existsSync(path.join(configuredUi, "index.html"))
        ? configuredUi
        : fs.existsSync(path.join(appUi, "index.html"))
        ? appUi
        : fs.existsSync(path.join(bundledUi, "index.html"))
        ? bundledUi
        : legacyUi;
    return { exe, uiDir };
  }

  private getBackend(): StudioBackendClient {
    if (!this.backend) {
      const { exe } = this.getConfig();
      this.backend = new StudioBackendClient(exe, this.workspaceCwd());
      this.eventUnsub = this.backend.onEvent((event) => {
        this.broadcast({ kind: "event", event });
      });
    }
    return this.backend;
  }

  public restartBackend(): void {
    if (this.eventUnsub) {
      this.eventUnsub();
      this.eventUnsub = null;
    }
    if (this.backend) {
      this.backend.dispose();
      this.backend = null;
    }
    this.broadcast({ kind: "backendRestart" });
    vscode.window.showInformationMessage("Relay AI Studio backend restarted.");
  }

  public broadcast(msg: Record<string, unknown>): void {
    for (const wv of this.webviews) {
      wv.postMessage(msg);
    }
  }

  public pushIdeContext(): void {
    const editor = vscode.window.activeTextEditor;
    const activeFile = editor && editor.document.uri.scheme === "file" ? editor.document.uri.fsPath : null;
    const selection =
      editor && !editor.selection.isEmpty ? editor.document.getText(editor.selection).slice(0, 8000) : null;
    const activeTerm = vscode.window.activeTerminal?.name
      ? `Active terminal: ${vscode.window.activeTerminal.name}`
      : null;
    this.broadcast({
      kind: "ideContext",
      context: {
        active_file: activeFile,
        selection,
        terminal_output: activeTerm,
      },
    });
  }

  public buildHtml(webview: vscode.Webview): string {
    const { uiDir } = this.getConfig();
    const indexPath = path.join(uiDir, "index.html");
    const stylesUri = webview.asWebviewUri(vscode.Uri.file(path.join(uiDir, "styles.css")));
    const scriptUri = webview.asWebviewUri(vscode.Uri.file(path.join(uiDir, "app.js")));
    let html = fs.readFileSync(indexPath, "utf8");
    const csp = [
      `default-src 'none'`,
      `style-src ${webview.cspSource} 'unsafe-inline'`,
      `script-src ${webview.cspSource}`,
      `img-src ${webview.cspSource} data: blob:`,
      `font-src ${webview.cspSource}`,
    ].join("; ");
    html = html.replace(
      "<head>",
      `<head>\n  <meta http-equiv="Content-Security-Policy" content="${csp}">`
    );
    html = html.replace('href="styles.css"', `href="${stylesUri.toString()}"`);
    html = html.replace('src="app.js"', `src="${scriptUri.toString()}"`);
    return html;
  }

  public attachWebview(webview: vscode.Webview): () => void {
    const { uiDir } = this.getConfig();
    webview.options = {
      enableScripts: true,
      localResourceRoots: [
        vscode.Uri.file(uiDir),
        vscode.Uri.file(path.join(this.context.extensionPath, "media")),
      ],
    };
    this.webviews.add(webview);

    const sub = webview.onDidReceiveMessage(async (msg) => {
      if (!msg || typeof msg !== "object") {
        return;
      }
      if (msg.kind === "rpc") {
        try {
          const result = await this.getBackend().call(String(msg.method), msg.params || {});
          webview.postMessage({ kind: "rpcResult", id: msg.id, result });
        } catch (err) {
          webview.postMessage({
            kind: "rpcResult",
            id: msg.id,
            error: err instanceof Error ? err.message : String(err),
          });
        }
      } else if (msg.kind === "hostAction") {
        await this.handleHostAction(webview, String(msg.action), msg.payload || {});
      }
    });

    webview.html = this.buildHtml(webview);
    return () => {
      sub.dispose();
      this.webviews.delete(webview);
    };
  }

  private async handleHostAction(
    webview: vscode.Webview,
    action: string,
    payload: Record<string, unknown>
  ): Promise<void> {
    if (action === "ready" || action === "requestIdeContext") {
      this.pushIdeContext();
      return;
    }
    if (action === "copyText" && typeof payload.text === "string") {
      await vscode.env.clipboard.writeText(payload.text);
      return;
    }
    if (action === "pickAttachment") {
      const uris = await vscode.window.showOpenDialog({
        canSelectFiles: true,
        canSelectFolders: true,
        canSelectMany: true,
        openLabel: "Attach to Relay AI Studio",
        defaultUri: vscode.Uri.file(this.workspaceCwd()),
      });
      if (uris) {
        for (const u of uris) {
          webview.postMessage({ kind: "attachedFile", path: u.fsPath });
        }
      }
      return;
    }
    if (action === "openFile" && typeof payload.path === "string") {
      const doc = await vscode.workspace.openTextDocument(vscode.Uri.file(payload.path));
      await vscode.window.showTextDocument(doc, { preview: false });
      return;
    }
    if (action === "openDiff" && typeof payload.path === "string") {
      const cwd = this.workspaceCwd();
      const rel = String(payload.path);
      const rightUri = vscode.Uri.file(path.join(cwd, rel));
      const leftUri = vscode.Uri.parse(
        `relay-git-head:/${encodeURIComponent(rel)}?cwd=${encodeURIComponent(cwd)}&path=${encodeURIComponent(rel)}`
      );
      await vscode.commands.executeCommand("vscode.diff", leftUri, rightUri, `Relay Diff: ${rel}`);
    }
  }

  public openEditorPanel(): void {
    if (this.panel) {
      this.panel.reveal(vscode.ViewColumn.Beside);
      return;
    }
    this.panel = vscode.window.createWebviewPanel(
      "relayAiStudio.panel",
      "Relay AI Studio",
      vscode.ViewColumn.Beside,
      { enableScripts: true, retainContextWhenHidden: true }
    );
    const detach = this.attachWebview(this.panel.webview);
    this.panel.onDidDispose(() => {
      detach();
      this.panel = null;
    });
  }

  public async prefillPrompt(text: string): Promise<void> {
    await vscode.commands.executeCommand("relayAiStudio.chatView.focus");
    this.pushIdeContext();
    this.broadcast({ kind: "prefillPrompt", text });
  }

  public dispose(): void {
    if (this.eventUnsub) {
      this.eventUnsub();
    }
    if (this.backend) {
      this.backend.dispose();
    }
    this.webviews.clear();
  }
}

class RelayStudioViewProvider implements vscode.WebviewViewProvider {
  constructor(private readonly host: RelayStudioHost) {}

  resolveWebviewView(webviewView: vscode.WebviewView): void {
    const detach = this.host.attachWebview(webviewView.webview);
    webviewView.onDidDispose(detach);
  }
}

export function activate(context: vscode.ExtensionContext): void {
  const host = new RelayStudioHost(context);
  const provider = new RelayStudioViewProvider(host);

  context.subscriptions.push(
    host,
    vscode.workspace.registerTextDocumentContentProvider("relay-git-head", new GitHeadContentProvider()),
    vscode.window.registerWebviewViewProvider("relayAiStudio.chatView", provider, {
      webviewOptions: { retainContextWhenHidden: true },
    }),
    vscode.window.onDidChangeActiveTextEditor(() => host.pushIdeContext()),
    vscode.window.onDidChangeTextEditorSelection(() => host.pushIdeContext()),
    vscode.commands.registerCommand("relayAiStudio.openPanel", () => host.openEditorPanel()),
    vscode.commands.registerCommand("relayAiStudio.restartBackend", () => host.restartBackend()),
    vscode.commands.registerCommand("relayAiStudio.askSelection", () => {
      host.prefillPrompt("Explain and review @selection in @active-file");
    }),
    vscode.commands.registerCommand("relayAiStudio.reviewFile", () => {
      host.prefillPrompt("/review @active-file");
    }),
    vscode.commands.registerCommand("relayAiStudio.attachFile", async () => {
      await vscode.commands.executeCommand("relayAiStudio.chatView.focus");
      const uris = await vscode.window.showOpenDialog({
        canSelectFiles: true,
        canSelectFolders: true,
        canSelectMany: true,
      });
      if (uris) {
        for (const u of uris) {
          host.broadcast({ kind: "attachedFile", path: u.fsPath });
        }
      }
    })
  );
}

export function deactivate(): void {
  // Disposables clean up backend process automatically
}
