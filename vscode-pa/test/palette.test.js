// Colour policy: standard tokens (keywords, types, functions, numbers, strings, comments) follow the user's theme —
// i.e. mainstream colours. Violet is reserved for Pa-only vocabulary: compiler intrinsics, decorators and .paw FFI calls.
// Dark/Light-named themes get a violet tuned for their background; every other theme is left untouched.
const test = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const path = require('node:path');
const vsctm = require('vscode-textmate');
const oniguruma = require('vscode-oniguruma');

const root = path.join(__dirname, '..');
const pkg = require('../package.json');
const defaults = pkg.contributes.configurationDefaults;
const tokenCust = defaults['editor.tokenColorCustomizations'];
const semCust = defaults['editor.semanticTokenColorCustomizations'];
const VIOLET = { '[*Dark*]': '#A78BFA', '[*Light*]': '#7C3AED' };

// Same minimal TextMate resolver as before: descendant selectors, longest scope wins, then deepest position.
function resolve(rules, stack) {
  let best = { score: [-1, -1], fg: '(theme default)', style: '' };
  for (const rule of rules) {
    for (const sel of [].concat(rule.scope)) {
      const parts = sel.split(' ');
      const last = parts[parts.length - 1];
      let from = 0;
      let ok = true;
      for (const part of parts.slice(0, -1)) {
        const at = stack.findIndex((s, i) => i >= from && (s === part || s.startsWith(part + '.')));
        if (at < 0) { ok = false; break; }
        from = at + 1;
      }
      if (!ok) continue;
      stack.forEach((scope, depth) => {
        if (depth >= from && (scope === last || scope.startsWith(last + '.'))) {
          const score = [last.length, depth];
          if (score[0] > best.score[0] || (score[0] === best.score[0] && score[1] >= best.score[1])) {
            best = { score, fg: rule.settings.foreground, style: rule.settings.fontStyle || '' };
          }
        }
      });
    }
  }
  return best;
}

test('no background, no theme, no global override; only Dark/Light buckets', () => {
  const text = JSON.stringify(pkg.contributes);
  assert.ok(!('themes' in pkg.contributes));
  assert.ok(!/editor\.background|workbench\.colorCustomizations/.test(text));
  assert.deepStrictEqual(Object.keys(tokenCust).sort(), ['[*Dark*]', '[*Light*]']);
  assert.deepStrictEqual(Object.keys(semCust).sort(), ['[*Dark*]', '[*Light*]']);
});

test('only violet is used, and only the Pa-specific rules exist (everything else follows the theme)', () => {
  for (const [key, violet] of Object.entries(VIOLET)) {
    const colours = new Set(tokenCust[key].textMateRules.map((r) => r.settings.foreground));
    assert.deepStrictEqual([...colours], [violet]);
    assert.strictEqual(tokenCust[key].textMateRules.length, 2);
    assert.deepStrictEqual(semCust[key].rules, { 'function.paw:pa': violet, 'function.paw:paw': violet });
  }
});

test('rules are scoped to source.pa / source.paw / :pa / :paw so other languages are untouched', () => {
  for (const key of Object.keys(tokenCust)) {
    for (const rule of tokenCust[key].textMateRules) {
      for (const sel of [].concat(rule.scope)) assert.match(sel, /^source\.paw? /, sel);
    }
  }
  for (const key of Object.keys(semCust)) {
    for (const sel of Object.keys(semCust[key].rules)) assert.match(sel, /:(pa|paw)$/, sel);
  }
});

test('violet has readable contrast on white (light) and #1E1E1E (dark)', () => {
  const lum = (hex) => {
    const [r, g, b] = [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16) / 255)
      .map((v) => (v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4));
    return 0.2126 * r + 0.7152 * g + 0.0722 * b;
  };
  const contrast = (a, b) => { const [x, y] = [lum(a), lum(b)].sort((p, q) => q - p); return (x + 0.05) / (y + 0.05); };
  assert.ok(contrast(VIOLET['[*Light*]'], '#FFFFFF') >= 4.5);
  assert.ok(contrast(VIOLET['[*Dark*]'], '#1E1E1E') >= 4.5);
});

test('real grammar: intrinsics and decorators are violet in .pa and .paw; types, calls and keywords are not touched', async () => {
  const wasm = fs.readFileSync(path.join(root, 'node_modules/vscode-oniguruma/release/onig.wasm')).buffer;
  await oniguruma.loadWASM(wasm);
  const registry = new vsctm.Registry({
    onigLib: Promise.resolve({
      createOnigScanner: (p) => new oniguruma.OnigScanner(p),
      createOnigString: (s) => new oniguruma.OnigString(s),
    }),
    loadGrammar: async (scope) => {
      const file = { 'source.pa': 'pa', 'source.paw': 'paw' }[scope];
      if (!file) return null;
      const p = path.join(root, `syntaxes/${file}.tmLanguage.json`);
      return vsctm.parseRawGrammar(fs.readFileSync(p, 'utf8'), p);
    },
  });
  for (const grammarScope of ['source.pa', 'source.paw']) {
    const g = await registry.loadGrammar(grammarScope);
    for (const [key, violet] of Object.entries(VIOLET)) {
      const rules = tokenCust[key].textMateRules;
      const colour = (line, text) => {
        const { tokens } = g.tokenizeLine(line, vsctm.INITIAL);
        const at = line.indexOf(text);
        const t = tokens.find((tk) => tk.startIndex <= at && at < tk.endIndex);   // token covering the text
        return resolve(rules, t.scopes);
      };
      for (const fn of ['mut', 'span', 'copy', 'alloc', 'free']) {
        const r = colour(`y = ${fn}(a, 1)`, fn);
        assert.strictEqual(r.fg, violet, fn);
        assert.strictEqual(r.style, 'bold', fn);
      }
      assert.strictEqual(colour('@struct', 'struct').fg, violet);
      assert.strictEqual(colour('@export', 'export').fg, violet);
      assert.strictEqual(colour('@struct', '@').fg, violet);
      for (const [line, text] of [['    x: u8', 'u8'], ['def f(a: Vec[u8]):', 'Vec'], ['x = spanner(1)', 'spanner'],
                                  ['span = 3', 'span']]) {
        assert.strictEqual(colour(line, text).fg, '(theme default)', `${line} / ${text}`);
      }
    }
  }
});
