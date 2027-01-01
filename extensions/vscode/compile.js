const fs = require("fs");
const os = require("os");
const path = require("path");

function resolveTypeScript() {
  if (process.env.TYPESCRIPT_LIB && fs.existsSync(process.env.TYPESCRIPT_LIB)) {
    return require(process.env.TYPESCRIPT_LIB);
  }
  try {
    return require("typescript");
  } catch {
    // Fall back to locally installed VS Code / Antigravity IDE bundled TypeScript
  }
  const localAppData = process.env.LOCALAPPDATA || path.join(os.homedir(), "AppData", "Local");
  const candidates = [
    path.join(localAppData, "Programs", "Antigravity IDE", "resources", "app", "extensions", "node_modules", "typescript", "lib", "typescript.js"),
    path.join(localAppData, "Programs", "Microsoft VS Code", "resources", "app", "extensions", "node_modules", "typescript", "lib", "typescript.js"),
    "/usr/share/code/resources/app/extensions/node_modules/typescript/lib/typescript.js",
    "/Applications/Visual Studio Code.app/Contents/Resources/app/extensions/node_modules/typescript/lib/typescript.js",
  ];
  for (const candidate of candidates) {
    if (fs.existsSync(candidate)) {
      return require(candidate);
    }
  }
  throw new Error("TypeScript compiler not found. Install typescript via npm or set TYPESCRIPT_LIB.");
}

const ts = resolveTypeScript();
const configPath = path.join(__dirname, "tsconfig.json");
const configFile = ts.readConfigFile(configPath, ts.sys.readFile);
if (configFile.error) {
  console.error(ts.flattenDiagnosticMessageText(configFile.error.messageText, "\n"));
  process.exit(1);
}
const parsed = ts.parseJsonConfigFileContent(configFile.config, ts.sys, __dirname);
const program = ts.createProgram(parsed.fileNames, parsed.options);
const emitResult = program.emit();
const diagnostics = ts.getPreEmitDiagnostics(program).concat(emitResult.diagnostics);

for (const d of diagnostics) {
  const msg = ts.flattenDiagnosticMessageText(d.messageText, "\n");
  if (d.file && d.start !== undefined) {
    const { line, character } = ts.getLineAndCharacterOfPosition(d.file, d.start);
    console.error(`${d.file.fileName}(${line + 1},${character + 1}): ${msg}`);
  } else {
    console.error(msg);
  }
}

if (diagnostics.length > 0 || emitResult.emitSkipped) {
  process.exit(1);
}
console.log(`Compiled ${parsed.fileNames.length} TypeScript files cleanly to out/`);
