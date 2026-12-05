// Minimal VS Code client for the Pa language server (`pac lsp`).
// Inlay hints, hover memory-audit cards, diagnostics, go-to-definition, completion and document symbols
// are all served by the server; this file launches/restarts it and wires the Run / Build / Check commands.
const vscode = require('vscode');
const path = require('path');
const fs = require('fs');
const { LanguageClient } = require('vscode-languageclient/node');

let client;

function resolvePac() {
  const configured = vscode.workspace.getConfiguration('pa').get('pacPath');
  if (configured && configured !== 'pac') return configured;
  for (const folder of vscode.workspace.workspaceFolders || []) {
    for (const rel of ['.venv/bin/pac', 'venv/bin/pac', '.venv/Scripts/pac.exe']) {
      const candidate = path.join(folder.uri.fsPath, rel);
      if (fs.existsSync(candidate)) return candidate;
    }
  }
  return 'pac';
}

function resolveIncludePaths(docUri) {
  const configured = vscode.workspace.getConfiguration('pa', docUri).get('includePaths', []);
  if (!Array.isArray(configured)) return [];
  const folder = (docUri && vscode.workspace.getWorkspaceFolder(docUri)) || (vscode.workspace.workspaceFolders || [])[0];
  const root = folder ? folder.uri.fsPath : null;
  const out = [];
  for (const raw of configured) {
    if (typeof raw !== 'string') continue;
    let p = raw.trim();
    if (!p) continue;
    if (root && p.includes('${workspaceFolder}')) {
      p = p.replace(/\$\{workspaceFolder\}/g, root);
    }
    if (root && !path.isAbsolute(p)) {
      p = path.resolve(root, p);
    }
    if (!out.includes(p)) out.push(p);
  }
  return out;
}

async function startClient() {
  const command = resolvePac();
  const cfg = vscode.workspace.getConfiguration('pa');
  client = new LanguageClient(
    'pac',
    'Pa Language Server',
    { command, args: ['lsp'] },
    {
      documentSelector: [{ language: 'pa' }, { language: 'paw' }],
      initializationOptions: {
        hintDetail: cfg.get('inlayHints.detail', 'off'),
        includePaths: resolveIncludePaths(),
      }
    }
  );
  try {
    await client.start();
  } catch (err) {
    vscode.window.showErrorMessage(
      `Pa: could not start "${command} lsp" (${err.message}). Install with \`pip install -e .\` and/or set "pa.pacPath".`
    );
  }
}

let paTerminal;

function quote(arg) {
  return /^[\w@%+=:,./\\-]+$/.test(arg) ? arg : `"${arg.replace(/"/g, '\\"')}"`;
}

function sharedTerminal() {
  if (!paTerminal || paTerminal.exitStatus !== undefined) {
    paTerminal = vscode.window.createTerminal('pac');
  }
  return paTerminal;
}

function runInTerminal(args, { onlyPa = false } = {}) {
  const editor = vscode.window.activeTextEditor;
  const allowed = onlyPa ? ['pa'] : ['pa', 'paw'];
  if (!editor || !allowed.includes(editor.document.languageId)) {
    vscode.window.showWarningMessage(onlyPa ? 'Pa: open a .pa file first (.paw modules are not directly runnable).' : 'Pa: open a .pa file first.');
    return;
  }
  editor.document.save().then(() => {
    const term = sharedTerminal();
    term.show(true);
    const includeArgs = [];
    for (const dir of resolveIncludePaths(editor.document.uri)) {
      includeArgs.push('-I', dir);
    }
    term.sendText([quote(resolvePac()), ...args, ...includeArgs.map(quote), quote(editor.document.fileName)].join(' '));
  });
}

async function activate(context) {
  context.subscriptions.push(
    vscode.commands.registerCommand('pa.restartServer', async () => {
      if (client) await client.stop();
      await startClient();
    }),
    vscode.commands.registerCommand('pa.run', () => runInTerminal(['run', '--mode', 'dev'], { onlyPa: true })),
    vscode.commands.registerCommand('pa.runProd', () => runInTerminal(['run', '--mode', 'prod'], { onlyPa: true })),
    vscode.commands.registerCommand('pa.buildDev', () => runInTerminal(['build', '--mode', 'dev'])),
    vscode.commands.registerCommand('pa.buildProd', () => runInTerminal(['build', '--mode', 'prod'])),
    vscode.commands.registerCommand('pa.check', () => runInTerminal(['check', '--ai-diagnostic'])),
    vscode.window.onDidCloseTerminal((t) => { if (t === paTerminal) paTerminal = undefined; })
  );
  context.subscriptions.push(
    vscode.workspace.onDidChangeConfiguration(async (e) => {
      if (e.affectsConfiguration('pa.inlayHints.detail') || e.affectsConfiguration('pa.pacPath') || e.affectsConfiguration('pa.includePaths')) {
        if (client) await client.stop();
        await startClient();
      }
    })
  );
  await startClient();
}

async function deactivate() {
  if (client) await client.stop();
}

module.exports = { activate, deactivate, resolvePac, resolveIncludePaths };
