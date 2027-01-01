declare module "vscode" {
  export interface Disposable { dispose(): any; }
  export class Uri {
    readonly scheme: string;
    readonly fsPath: string;
    readonly query: string;
    toString(): string;
    static file(path: string): Uri;
    static parse(value: string): Uri;
  }
  export enum ViewColumn { Active = -1, Beside = -2, One = 1 }
  export interface WebviewOptions { enableScripts?: boolean; localResourceRoots?: readonly Uri[]; }
  export interface Webview {
    options: WebviewOptions;
    html: string;
    readonly cspSource: string;
    asWebviewUri(localResource: Uri): Uri;
    postMessage(message: any): Thenable<boolean>;
    onDidReceiveMessage(listener: (e: any) => any): Disposable;
  }
  export interface WebviewView {
    readonly webview: Webview;
    onDidDispose(listener: () => any): Disposable;
  }
  export interface WebviewViewProvider {
    resolveWebviewView(webviewView: WebviewView): void | Thenable<void>;
  }
  export interface WebviewPanel {
    readonly webview: Webview;
    reveal(viewColumn?: ViewColumn): void;
    onDidDispose(listener: () => any): Disposable;
  }
  export interface ExtensionContext {
    readonly extensionPath: string;
    readonly subscriptions: { dispose(): any }[];
  }
  export interface TextDocumentContentProvider {
    provideTextDocumentContent(uri: Uri): string | Thenable<string>;
  }
  export interface TextDocument { readonly uri: Uri; getText(range?: any): string; }
  export interface Selection { readonly isEmpty: boolean; }
  export interface TextEditor { readonly document: TextDocument; readonly selection: Selection; }
  export interface Terminal { readonly name: string; }
  export interface WorkspaceFolder { readonly uri: Uri; }
  export interface WorkspaceConfiguration { get<T>(section: string): T | undefined; }
  export namespace workspace {
    export const workspaceFolders: readonly WorkspaceFolder[] | undefined;
    export function getConfiguration(section?: string): WorkspaceConfiguration;
    export function registerTextDocumentContentProvider(scheme: string, provider: TextDocumentContentProvider): Disposable;
    export function openTextDocument(uri: Uri): Thenable<TextDocument>;
  }
  export namespace window {
    export const activeTextEditor: TextEditor | undefined;
    export const activeTerminal: Terminal | undefined;
    export function showInformationMessage(message: string): Thenable<string | undefined>;
    export function showOpenDialog(options?: {
      canSelectFiles?: boolean;
      canSelectFolders?: boolean;
      canSelectMany?: boolean;
      openLabel?: string;
      defaultUri?: Uri;
    }): Thenable<Uri[] | undefined>;
    export function showTextDocument(document: TextDocument, options?: { preview?: boolean }): Thenable<TextEditor>;
    export function createWebviewPanel(viewType: string, title: string, showOptions: ViewColumn, options?: { enableScripts?: boolean; retainContextWhenHidden?: boolean }): WebviewPanel;
    export function registerWebviewViewProvider(viewId: string, provider: WebviewViewProvider, options?: { webviewOptions?: { retainContextWhenHidden?: boolean } }): Disposable;
    export function onDidChangeActiveTextEditor(listener: (e: TextEditor | undefined) => any): Disposable;
    export function onDidChangeTextEditorSelection(listener: (e: any) => any): Disposable;
  }
  export namespace commands {
    export function registerCommand(command: string, callback: (...args: any[]) => any): Disposable;
    export function executeCommand<T = unknown>(command: string, ...rest: any[]): Thenable<T>;
  }
  export namespace env {
    export const clipboard: { writeText(value: string): Thenable<void> };
  }
}

declare module "fs" {
  export function existsSync(path: string): boolean;
  export function readFileSync(path: string, encoding: string): string;
}

declare module "os" {
  export function homedir(): string;
}

declare module "path" {
  export function join(...paths: string[]): string;
  export function dirname(p: string): string;
}

declare module "child_process" {
  export interface Writable { writable: boolean; write(data: string, encoding: string, cb?: (err?: Error | null) => void): boolean; end(): void; }
  export interface Readable { on(event: string, listener: (...args: any[]) => void): this; }
  export interface ChildProcessWithoutNullStreams {
    readonly stdin: Writable;
    readonly stdout: Readable;
    readonly stderr: Readable;
    readonly killed: boolean;
    readonly exitCode: number | null;
    kill(): boolean;
    on(event: string, listener: (...args: any[]) => void): this;
    once(event: string, listener: (...args: any[]) => void): this;
  }
  export function spawn(command: string, args: readonly string[], options?: any): ChildProcessWithoutNullStreams;
  export function execFile(file: string, args: readonly string[], options: any, cb: (err: Error | null, stdout: string) => void): void;
}

declare module "readline" {
  export interface Interface { on(event: "line", listener: (input: string) => void): this; }
  export function createInterface(options: { input: any; crlfDelay?: number }): Interface;
}

declare const process: { cwd(): string; platform: string; env: Record<string, string | undefined> };
declare function setTimeout(callback: (...args: any[]) => void, ms?: number): any;
declare function clearTimeout(id: any): void;
declare interface Buffer { toString(encoding?: string): string; }
declare interface Thenable<T> extends PromiseLike<T> {}
declare class URLSearchParams {
  constructor(init?: string);
  get(name: string): string | null;
}
