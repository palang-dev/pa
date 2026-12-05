// Static checks for the VS Code client: every contributed command is registered, Run is wired to `pac run`,
// and the extension source parses.
const test = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const path = require('node:path');
const { execFileSync } = require('node:child_process');

const root = path.join(__dirname, '..');
const pkg = require('../package.json');
const src = fs.readFileSync(path.join(root, 'src/extension.js'), 'utf8');

test('extension source is syntactically valid', () => {
  assert.doesNotThrow(() => execFileSync(process.execPath, ['--check', path.join(root, 'src/extension.js')]));
});

test('every contributed command is registered by the extension', () => {
  for (const { command } of pkg.contributes.commands) {
    assert.ok(src.includes(`registerCommand('${command}'`), command);
  }
});

test('Run commands call `pac run`, are .pa-only, and show in the editor run menu', () => {
  assert.match(src, /registerCommand\('pa\.run',[^\n]*\['run', '--mode', 'dev'\][^\n]*onlyPa: true/);
  assert.match(src, /registerCommand\('pa\.runProd',[^\n]*\['run', '--mode', 'prod'\][^\n]*onlyPa: true/);
  const runMenu = pkg.contributes.menus['editor/title/run'].map((m) => m.command);
  assert.deepStrictEqual(runMenu, ['pa.run', 'pa.runProd']);
  for (const m of pkg.contributes.menus['editor/title/run']) {
    assert.strictEqual(m.when, 'resourceLangId == pa');
  }
});

test('commands reuse one terminal instead of spawning a new one per run', () => {
  assert.strictEqual((src.match(/createTerminal\(/g) || []).length, 1);
});

test('pa.includePaths is declared, forwarded to pac lsp, triggers restart, and passes -I to CLI commands', () => {
  const prop = pkg.contributes.configuration.properties['pa.includePaths'];
  assert.ok(prop && prop.type === 'array' && Array.isArray(prop.default));
  assert.match(src, /includePaths:\s*resolveIncludePaths\(/);
  assert.match(src, /affectsConfiguration\('pa\.includePaths'\)/);
  assert.match(src, /includeArgs\.push\('-I', dir\)/);
});
