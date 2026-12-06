<p align="center">
  <a href="https://github.com/palang-dev/pa/blob/main/README.md">English</a> |
  <a href="https://github.com/palang-dev/pa/blob/main/README.zh-CN.md">简体中文</a> |
  <a href="https://github.com/palang-dev/pa/blob/main/README.ja.md"><strong>日本語</strong></a>
</p>

<p align="center">
  <img src="https://raw.githubusercontent.com/palang-dev/pa/main/site/pa-icon-128.png" alt="Pa Programming Language (palang) logo" width="72" height="72" />
</p>

<h1 align="center">Pa — AIネイティブ・システム言語</h1>

<p align="center">
  <strong>Python 構文。LLVM ネイティブ速度。ゼロコピー Python 連携。コードが少ないほど、APIコストも下がる。</strong><br/>
  <strong>Pa Programming Language (<code>palang</code>)</strong> — 約 <strong>25 MB</strong> の自己完結型 wheel、サブ秒 AOT コンパイル、依存ゼロの Python 拡張（<code>.so</code>/<code>.pyd</code>）、単体ネイティブバイナリ。
</p>

<p align="center">
  <a href="https://pypi.org/project/pa-compiler/"><img src="https://img.shields.io/pypi/v/pa-compiler?style=flat-square&color=C4B5FD&labelColor=111113" alt="PyPI version" /></a>
  <a href="https://pypi.org/project/pa-compiler/"><img src="https://img.shields.io/pypi/pyversions/pa-compiler?style=flat-square&color=52525B&labelColor=111113" alt="Python 3.10-3.14" /></a>
  <a href="https://github.com/palang-dev/pa/blob/main/LICENSE"><img src="https://img.shields.io/github/license/palang-dev/pa?style=flat-square&color=52525B&labelColor=111113" alt="MIT License" /></a>
  <a href="https://palang.dev/ja/"><img src="https://img.shields.io/badge/docs-palang.dev-C4B5FD?style=flat-square&labelColor=111113" alt="Documentation" /></a>
</p>

<p align="center">
  <a href="https://palang.dev/ja/">Website</a> ·
  <a href="https://palang.dev/ja/quickstart.html">Quickstart</a> ·
  <a href="https://palang.dev/ja/libpa.html">libpa</a> ·
  <a href="https://palang.dev/architecture.html">Architecture (EN)</a> ·
  <a href="https://palang.dev/diagnostics.html">Diagnostics (EN)</a> ·
  <a href="https://github.com/palang-dev/pa/blob/main/CHANGELOG.md">Changelog</a>
</p>

---

## クイック意思決定ガイド

Pa は、**AI が記述したネイティブ計算カーネルやスタンドアロンツールを、人間が数秒でホワイトボックス監査できること**を目的として設計されています。

### Pa を選ぶべきケース

1. **AI と協業してコードを書くのが好き** — AST 自動修正（`pac check --fix`）、構造化 JSON 修復チケット（`pac check --ai-diagnostic --compact`）、同梱 Agent Skills（`pac skill --install`）からなる **AIネイティブ・ワークフロー** により、コーディングエージェントがネイティブコードを決定論的に生成・単発自己修復できます。
2. **数秒でホワイトボックス監査したい** — **100% 標準 Python 構文**（`ast.parse` 互換）かつ**関数本体への型アノテーション不要**。呼び出し側の明示的な `mut(...)`、コンパイラ強制の可読性・複雑度ガードレール、VS Code の LSP ホバーメモリ監査カードにより、ロジックとメモリ配置を一目で検証できます。
3. **省メモリかつ高速に動かしたい** — **フラット連続メモリレイアウト**（スタック配列、RAII `Vec`、フラット CSR `Vec[Vec[T]]`、`PyBUF_READ` によるゼロコピー `span[T]`）と **AOT LLVM `-O2` + ループ融合**。GC 停止や JIT ウォームアップはなく、本番配布する `.so`/`.pyd` は依存ゼロで約50 KB、単体バイナリのピーク RSS は約1.7 MB に収まります。
4. **デフォルトの安全性と機密データの漏えい防止を重視する** — プログラム全体の**静的型推論**と**決定論的 RAII 自動メモリ管理**（生ポインタは `PA_E006` でデフォルト禁止）、コンパイル時の借用・`@parallel` データ競合検出（`PA_E041`/`PA_E042`）に加え、**機密データ保護とキャッシュ隔離機構**を標準搭載：最適化で消去されない `zeroize(mut(buf))`、定数時間比較 `ct_eq(a, b)`、本番障害ダンプのデフォルト秘匿化、`0700` プライベート隔離された Fast Lane `.so` キャッシュ（シンボリックリンクや共有書き込みパスを拒否）、`.paw` 静的セキュリティ監査（`PA_E091`）。
5. **新しい開発体験を積極的に取り入れたい** — 数 GB 規模のネイティブ SDK や煩雑なライフタイム／FFI ボイラープレート、遅いコールドビルドから解放され、約 **25 MB** の単一 wheel とサブ秒 AOT コンパイルで AI 時代に最適化されたネイティブ開発を体験できます。

### Pa を選ばない方がよいケース

1. **人間がゼロから手書きする純粋なコーディング体験を重視する場合** — Pa は **AI 生成＋人間のホワイトボックス監査** に特化しており、自由度の高い手書きの書き心地よりも、厳格なコンパイラ・ガードレールと機械可読な修復ループを優先しています。
2. **一般的な Web／ネットワークバックエンド開発** — I/O バウンドな API ルーティング、認証、サービスオーケストレーションは FastAPI・Node.js・Go などのフレームワークが適任です。エッジ層はそれらのフレームワークに任せ、Pa は背後の**高負荷なコア計算カーネル**（`--shared` 拡張または `.paw` ブリッジ経由）に専念させてください。

> 再現可能な速度・Peak RSS・ゼロコピー境界ベンチマークは [benchmarks](https://github.com/palang-dev/pa/tree/main/benchmarks) および [palang.dev/ja/](https://palang.dev/ja/) を参照してください。

### Python ネイティブエコシステムにおける位置づけ

| ツール | 主な設計フォーカス | 最適なワークロード |
| --- | --- | --- |
| **Cython** | CPython C-API への直接アクセスと段階的な `cdef` 型付け | 既存 C/C++ ライブラリのラップや CPython 内部構造の直接操作 |
| **Numba** | NumPy と密結合した実行時 LLVM JIT コンパイル | JIT ウォームアップを許容できる配列中心の数値計算 |
| **Rust (PyO3)** | 明示的所有権・ライフタイム・Cargo を備えた本格システム言語 | システムプログラミング専門チームが保守する大規模ネイティブ基盤 |
| **Pa** | 100% 標準 Python 構文、関数本体アノテーション不要、決定論的 RAII、AOT LLVM `-O2`、構造化 JSON 診断 | AIネイティブ開発、分岐の多いホットループ、文字列／バイト処理カーネル、軽量・依存ゼロの拡張または CLI バイナリ |

---

## クイックスタート

Linux x86-64、macOS（arm64 / x86-64）、Windows x64、および CPython 3.10–3.14 に対応しています。約 **25 MB** の単一 wheel で、自己完結型の軽量 LLVM ツールチェイン（`clang` + `lld`）、`pac` CLI、LSP サーバーが一括インストールされます。

### 1. インストールと環境チェック

```bash
pip install pa-compiler
pac doctor
```

### 2. `hello.pa` を作成

`.pa` ファイルはすべて標準 Python 構文です。戻り値型（`-> T`）だけを宣言し、関数本体には型アノテーションを書きません：

```python
def sum_squares(n) -> int:
    total = 0
    for i in range(n):
        total += i * i
    return total


def main() -> int:
    print(sum_squares(100000))
    return 0
```

### 3. ネイティブ実行

```bash
pac run hello.pa               # dev モード（境界チェック有効・一時成果物を自動削除）
pac run --mode prod hello.pa   # prod モード（AOT LLVM -O2 最適化）
```

### 4. 次のステップ（任意）

- **Python 内でインプレース高速化**（NumPy / `array` / `memoryview` に対して `from pa_lang import pa`）：
  ```python
  from pa_lang import pa

  total = pa.reduce(lambda acc, x: acc + x * x, buf, 0.0)
  ```
- **依存ゼロの `.so` / `.pyd` 拡張をビルド**：
  ```bash
  pac build --shared --mode prod kernel.pa -o pa_kernel.so
  ```
- **同梱 [`libpa.*` ネイティブ標準ライブラリ](https://palang.dev/ja/libpa.html#stdlib)で Python 不要の単体バイナリを構築**（17 モジュール：`bytes`/`string`/`vec`/`map`/`arena`/`json`/`csv`/`io`/`env`/`cli`/`math`/`stats`/`rand`/`hash`/`time`/`http`/`net`、`pac sig libpa.json` で API 参照可）。
- **AI コーディングスキル導入と構造化自己修復チェック**：
  ```bash
  pac skill --install claude     # cursor, codex, copilot, antigravity にも対応
  pac check --fix hello.pa && pac check --ai-diagnostic --compact hello.pa
  ```

`.paw` Python ブリッジ、ビルド済み [`libpa`](https://github.com/palang-dev/libpa) wheel、`@parallel` マルチコア並列ループ、`--bundle` 配布の詳細は [クイックスタートガイド](https://palang.dev/ja/quickstart.html) をご覧ください。

<p align="center">
  <img src="https://raw.githubusercontent.com/palang-dev/pa/main/site/lsp-hover.png" alt="VS Code で Pa の変数にホバー表示されたメモリ監査カード：LLVM レイアウト、128 B サイズ、8 B ストライド、スタック配置、循環的複雑度" width="760" />
</p>

---

## リポジトリ構成

```text
pa/
├── pa_lang/
│   ├── types.py, validator.py, infer.py   # フロントエンド：サブセット検査、@parallel PA_E042、型推論、エスケープ解析
│   ├── paw.py, diagnostics.py, autofix.py # .paw リンタ、AI JSON 修復チケット、AST --fix パス
│   ├── codegen.py, build.py, toolchain.py # Pure-Python LLVM IR (_ir/)、同梱軽量 LLVM / llvmlite、@export
│   ├── runtime_core.c, runtime_bridge.c   # RAII 障害/出力コア、pthread/Win32 プール、組込み CPython .paw ブリッジ
│   ├── runtime_interop.h                  # 双方向ゼロコピー Buffer Protocol・__array_interface__ v3・DLPack（PaBuffer/PaCSR）
│   ├── runtime_stdlib.c, stdlib/libpa/    # 同梱 Python 不要ネイティブ標準ライブラリ（17 .pa モジュール + runtime/std_*.c）
│   ├── cli.py, doctor.py, skills_cmd.py   # `pac` CLI: run, check, build, sig, doctor, bundle, skill
│   ├── lsp_server.py                      # 自動リロード対応 LSP サーバー（インレイヒント、ホバーメモリ監査カード）
│   ├── pa/                                # Python Fast Lane（`from pa_lang import pa` + 0700 隔離キャッシュ）
│   └── skills/                            # wheel 同梱の英語単一ソース SKILL.md アセット
├── scripts/                               # 軽量 LLVM ビルダー、wheel サイズ検証、サイト／診断／多言語ビルドスクリプト
├── skills/                                # AI Skills ソース（pa-coder, pa-py, py-to-pa, cpp-to-pa, core_cheatsheet, rules/）
├── vscode-pa/                             # VS Code 拡張（TextMate 文法、LSP クライアント、文法テスト）
├── examples/                              # pipeline_demo, hashlib_pa（Python 移植）, raytracer（C++ 移植）
├── benchmarks/                            # 再現可能な速度・ゼロコピー境界・Peak RSS・Token ベンチマーク
├── site/                                  # palang.dev 静的サイト（EN/ZH/JA 展示ページ、分割アーキテクチャ、診断リファレンス）
└── tests/                                 # Pytest スイート（フロントエンド、コード生成、並列、堅牢化、LSP、doctor、skill）
```

---

## ソースからのビルドとテスト

```bash
git clone https://github.com/palang-dev/pa.git && cd pa
uv venv --python 3.12 .venv        # または Python.h と共有 libpython を含む CPython 3.10–3.14
source .venv/bin/activate
pip install -e ".[dev]"

pac doctor                         # 同梱/システム LLVM、C リンカ、Python.h、共有 libpython を確認
pac check examples tests           # Pa フロントエンド静的チェックを実行
pytest -q                          # コンパイラ、ランタイム、並列、LSP、doctor、CLI の全テストを実行
(cd vscode-pa && npm test)         # VS Code TextMate 文法テストを実行
```

---

## 現在のステータスとロードマップ

**現在（`v0.1.2` alpha + `main`）：**
- **対応環境**：Linux x86-64、macOS（arm64 / x86-64）、Windows x64、CPython 3.10–3.14。プラットフォーム wheel にホスト向け軽量 LLVM ツールチェイン（`clang` + `lld`）を同梱し、ソースインストール時は `llvmlite` / システム `clang` / `gcc` / MSVC `cl` へ自動フォールバックします。
- **実装済み機能**：アノテーションレス `.pa` コンパイラ（`int`/`uint`/`float`/`bool`、明示幅 `int32`/`uint8`/`uint32`/`uint64`/`float32` および短縮エイリアス `i32`/`u8`/`u32`/`u64`/`f32`、`**`、ゼロコピー `str_view` スライス、`@struct`、スタック／RAII `Vec`、フラット CSR `Vec[Vec[T]]`、`String`、`libm`、`@parallel`/`parallel()` データ並列ループと静的競合検査 `PA_E042`、`zeroize(mut(buf))`、`ct_eq(a, b)`、マルチファイル `.pa` モジュールインポート）、Python Fast Lane（`from pa_lang import pa`）、双方向境界検査・静的セキュリティ監査（`PA_E091`）付き `.paw` ゼロコピー CPython ブリッジ、Python Buffer Protocol・`__array_interface__` v3・DLPack v0.8/v1.0 による `--shared` / `--abi3` 双方向ゼロコピー NumPy/AI 連携（`PaBuffer` / `PaCSR` 返却および連続 `ndarray` のインプレース処理）、`--bounds-check` / `--allow-unsafe`、`pac check --fix` / `--ai-diagnostic --compact`、`pac sig`、`pac doctor` / `pac bundle`、`pac skill`、`pac lsp`、VS Code 拡張。

**予定：**
- [`libpa`](https://github.com/palang-dev/libpa) エコシステム（`levenshtein-pa`、`utm-pa`、`kdtree-pa`、`bm25-pa`）の拡充（ビルド済み Python 高速化 wheel および純粋 `.pa` ライブラリ）。
- *(低優先度)* `@struct` 内に再帰的 RAII デストラクタ付き `Vec` フィールドを持つ機能（現状はフラット SoA 配列または CSR `Vec[Vec[T]]` を推奨）。

**非目標（Non-goals）：**
- `libpython` を静的リンクした単一自己完結バイナリ生成——標準 Python 配布物（特に Windows/macOS）はポータブルな `libpython.a` を同梱しておらず、NumPy 等のサードパーティ C 拡張は動的 `libpython` を必要とするためです。自己完結ディレクトリ配布には `pac build --bundle --with-stdlib` を使用してください。

---

## ライセンス

MIT — 詳細は [LICENSE](https://github.com/palang-dev/pa/blob/main/LICENSE) を参照してください。リリース手順は [RELEASING.md](https://github.com/palang-dev/pa/blob/main/RELEASING.md) に記載されています。
