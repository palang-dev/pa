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
  <a href="https://marketplace.visualstudio.com/items?itemName=palang-dev.pa-lang"><img src="https://img.shields.io/visual-studio-marketplace/v/palang-dev.pa-lang?style=flat-square&label=VS%20Code&color=C4B5FD&labelColor=111113" alt="VS Code Marketplace" /></a>
  <a href="https://open-vsx.org/extension/palang-dev/pa-lang"><img src="https://img.shields.io/open-vsx/v/palang-dev/pa-lang?style=flat-square&label=Open%20VSX&color=52525B&labelColor=111113" alt="Open VSX" /></a>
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

## Pa は向いている？

### 向いているケース

1. **AI エージェントでコアロジックや低レイヤー処理を書く** — 同梱 Agent Skills・AST 自動修正（`pac check --fix`）・構造化 JSON 診断により、コンパイルエラーに伴うモデルの無駄な試行錯誤を削減。
2. **AI が生成したネイティブコードを素早くレビューしたい** — 標準 Python 構文（`ast.parse`）互換かつ関数本体への型アノテーション不要。制御フローが一目で追え、メモリ配置や解放タイミングは VS Code の LSP ホバーで確認可能。
3. **実行速度・コールドスタート・メモリ消費にシビア** — フラットな連続メモリ配置、ゼロコピー Python 連携、AOT LLVM `-O2` コンパイル。GC 停止や JIT ウォームアップはなく、出力される `.so` 拡張は約 50 KB。
4. **メモリ安全性と境界隔離を重視する** — 静的型推論、決定論的 RAII 解放、コンパイル時にデータ競合を防ぐ `@parallel` に加え、`zeroize`・`ct_eq`・本番ログの自動秘匿化・`0700` ローカルキャッシュ隔離を標準搭載。
5. **ツールチェインを軽量に保ちたい** — 数 GB の重いビルド環境は不要。約 25 MB の `pip install` だけでネイティブバイナリや Python 拡張をビルド可能。

### 向いていないケース

1. **純粋な手書きによる低レイヤー開発を好む** — Pa は「AI 生成＋人間レビュー」のワークフロー特化設計のため、厳格な静的制約や動的機能の禁止は自由な手書きには窮屈に感じやすい。
2. **一般的な Web・I/O 中心のバックエンドサービス** — ルーティング・認証・DB 連携といった I/O 処理は FastAPI・Node.js・Go が適任。計算負荷の高いホットループがボトルネックになった箇所だけ Pa で高速化するのが現実的。

> 詳しい実測数値は [benchmarks](https://github.com/palang-dev/pa/tree/main/benchmarks) と [palang.dev/ja/](https://palang.dev/ja/) へどうぞ。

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
pip install pa-compiler          # すぐ使える構成：pa-compiler-core + pa-toolchain（軽量 LLVM 19 同梱）
# バイナリを入れたくない場合（約 350 KB の純 Python 版、システムの clang/gcc または [llvmlite] を利用）：
# pip install pa-compiler-core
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
pac run hello.pa               # dev モード：セルフホスト pac_mini 高速パス（約 5 ms コンパイル・一時成果物を自動削除）
pac run --mode auto hello.pa   # auto モード：高速バックエンド / LLVM -O2 の自動ルーティング
pac run --mode prod hello.pa   # prod モード：AOT LLVM -O2 最適化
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
- **同梱 [`libpa.*` ネイティブ標準ライブラリ](https://palang.dev/ja/libpa.html#stdlib)で Python 不要の単体バイナリを構築**（21 モジュール：`bytes`/`string`/`vec`/`map`/`arena`/`compress`/`table`/`json`/`csv`/`io`/`path`/`process`/`env`/`cli`/`math`/`stats`/`rand`/`hash`/`time`/`http`/`net`、`pac sig libpa.json` で API 参照可）。
- **Python 不要セルフホストコンパイラバックエンド（`bootstrap/pac_mini.pa`、3世代ビット一致固定点、ピーク RSS `< 100 MB`）**：POSIX 環境の純 Pa 向け `check`/`run`/`build`/`test`/`sig`/`init` は標準で `pac_mini` 高速パスを使用します（同梱 `pa-toolchain` LLVM 連携、ゼロ libc `--backend fast` / `--target` クロス出力に対応、`.paw` ブリッジ時は自動的に Python バックエンドへフォールバック、`--python-backend` または `PA_NATIVE=0` で切替可。単体 POSIX 配布物は `scripts/build_standalone_pac.py` で生成できます）：
  ```bash
  pac init my_app && pac test my_app/main.pa
  pac check hello.pa && pac build --mode auto hello.pa -o hello
  pac build --target aarch64-linux hello.pa -o hello_arm64
  ```
- **AI コーディングスキル導入と構造化自己修復チェック**：
  ```bash
  pac skill --install claude     # cursor, codex, copilot, antigravity にも対応
  pac check --fix hello.pa && pac check --ai-diagnostic --compact hello.pa
  ```
- **エディタ拡張機能をインストール**（[VS Code Marketplace](https://marketplace.visualstudio.com/items?itemName=palang-dev.pa-lang) · [Open VSX](https://open-vsx.org/extension/palang-dev/pa-lang) — VS Code / Cursor / Antigravity / VSCodium 対応）：
  ```bash
  code --install-extension palang-dev.pa-lang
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
│   ├── runtime_stdlib.c, stdlib/libpa/    # 同梱 Python 不要ネイティブ標準ライブラリ（20 .pa モジュール + runtime/std_*.c）
│   ├── cli.py, native_backend.py          # `pac` CLI（build/run/check/test/sig/init/doctor/bundle/skill）と既定セルフホスト連携
│   ├── doctor.py, skills_cmd.py           # 環境診断・バンドル配布・AI スキルインストーラ
│   ├── lsp_server.py                      # 自動リロード対応 LSP サーバー（インレイヒント、ホバーメモリ監査カード）
│   ├── pa/                                # Python Fast Lane（`from pa_lang import pa` + 0700 隔離キャッシュ）
│   └── skills/                            # wheel 同梱の英語単一ソース SKILL.md アセット
├── bootstrap/                             # 純 Pa セルフホストコンパイラ（`pac_mini.pa`、3世代ビット一致固定点）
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

**現在（`v0.2.0` alpha + `main`）：**
- **対応環境**：Linux x86-64 / ARM64、macOS（arm64 / x86-64）、Windows x64、CPython 3.10–3.14。プラットフォーム wheel として `pa-toolchain`（ホスト向け軽量 LLVM 19 `clang` + `lld` および POSIX 向けビルド済み `pac_mini`）を提供し、ソースインストール時は `llvmlite` / システム `clang` / `gcc` / MSVC `cl` へ自動フォールバックします。
- **実装済み機能**：アノテーションレス `.pa` コンパイラ（`int`/`uint`/`float`/`bool`、明示幅 `int32`/`uint8`/`uint32`/`uint64`/`float32` および短縮エイリアス `i32`/`u8`/`u32`/`u64`/`f32`、`**`、ゼロコピー `str_view` スライス、`@struct`、スタック／RAII `Vec`、フラット CSR `Vec[Vec[T]]`、`String`、`libm`、`@parallel`/`parallel()` データ並列ループと静的競合検査 `PA_E042`、`zeroize(mut(buf))`、`ct_eq(a, b)`、マルチファイル `.pa` モジュールインポート）、Python Fast Lane（`from pa_lang import pa`）、双方向境界検査・静的セキュリティ監査（`PA_E091`）付き `.paw` ゼロコピー CPython ブリッジ、Python Buffer Protocol・`__array_interface__` v3・DLPack v0.8/v1.0 による `--shared` / `--abi3` 双方向ゼロコピー NumPy/AI 連携（`PaBuffer` / `PaCSR` 返却および連続 `ndarray` のインプレース処理）、`--bounds-check` / `--allow-unsafe`、`pac check --fix` / `--ai-diagnostic --compact`、`pac sig`、`pac doctor` / `pac bundle`、`pac skill`、`pac lsp`、VS Code 拡張。

**予定：**
- [`libpa`](https://github.com/palang-dev/libpa) エコシステム（`levenshtein-pa`、`utm-pa`、`kdtree-pa`、`bm25-pa`）の拡充（ビルド済み Python 高速化 wheel および純粋 `.pa` ライブラリ）。
- *(低優先度)* `@struct` 内に再帰的 RAII デストラクタ付き `Vec` フィールドを持つ機能（現状はフラット SoA 配列または CSR `Vec[Vec[T]]` を推奨）。

**非目標（Non-goals）：**
- `libpython` を静的リンクした単一自己完結バイナリ生成——標準 Python 配布物（特に Windows/macOS）はポータブルな `libpython.a` を同梱しておらず、NumPy 等のサードパーティ C 拡張は動的 `libpython` を必要とするためです。自己完結ディレクトリ配布には `pac build --bundle --with-stdlib` を使用してください。

---

## ライセンス

MIT — 詳細は [LICENSE](https://github.com/palang-dev/pa/blob/main/LICENSE) を参照してください。リリース手順は [RELEASING.md](https://github.com/palang-dev/pa/blob/main/RELEASING.md) に記載されています。
