<p align="center">
  <a href="https://github.com/palang-dev/pa/blob/main/README.md">English</a> |
  <a href="https://github.com/palang-dev/pa/blob/main/README.zh-CN.md"><strong>简体中文</strong></a> |
  <a href="https://github.com/palang-dev/pa/blob/main/README.ja.md">日本語</a>
</p>

<p align="center">
  <img src="https://raw.githubusercontent.com/palang-dev/pa/main/site/pa-icon-128.png" alt="Pa Programming Language (palang) logo" width="72" height="72" />
</p>

<h1 align="center">Pa — AI 原生系统语言</h1>

<p align="center">
  <strong>标准 Python 语法，直出 LLVM 原生机器码。更少的代码意味着更少的账单。</strong><br/>
  <strong>Pa Programming Language (<code>palang</code>)</strong> 通过单个 <strong>~25 MB</strong> 自包含 wheel 分发，兼顾亚秒级 AOT 编译、零依赖 <code>.so</code>/<code>.pyd</code> Python 扩展与独立部署。
</p>

<p align="center">
  <a href="https://pypi.org/project/pa-compiler/"><img src="https://img.shields.io/pypi/v/pa-compiler?style=flat-square&color=C4B5FD&labelColor=111113" alt="PyPI version" /></a>
  <a href="https://marketplace.visualstudio.com/items?itemName=palang-dev.pa-lang"><img src="https://img.shields.io/visual-studio-marketplace/v/palang-dev.pa-lang?style=flat-square&label=VS%20Code&color=C4B5FD&labelColor=111113" alt="VS Code Marketplace" /></a>
  <a href="https://open-vsx.org/extension/palang-dev/pa-lang"><img src="https://img.shields.io/open-vsx/v/palang-dev/pa-lang?style=flat-square&label=Open%20VSX&color=52525B&labelColor=111113" alt="Open VSX" /></a>
  <a href="https://pypi.org/project/pa-compiler/"><img src="https://img.shields.io/pypi/pyversions/pa-compiler?style=flat-square&color=52525B&labelColor=111113" alt="Python 3.10-3.14" /></a>
  <a href="https://github.com/palang-dev/pa/blob/main/LICENSE"><img src="https://img.shields.io/github/license/palang-dev/pa?style=flat-square&color=52525B&labelColor=111113" alt="MIT License" /></a>
  <a href="https://palang.dev/zh/"><img src="https://img.shields.io/badge/docs-palang.dev-C4B5FD?style=flat-square&labelColor=111113" alt="Documentation" /></a>
</p>

<p align="center">
  <a href="https://palang.dev/zh/">官网</a> ·
  <a href="https://palang.dev/zh/quickstart.html">快速上手</a> ·
  <a href="https://palang.dev/zh/libpa.html">libpa</a> ·
  <a href="https://palang.dev/architecture.html">架构规范 (EN)</a> ·
  <a href="https://palang.dev/diagnostics.html">诊断参考 (EN)</a> ·
  <a href="https://github.com/palang-dev/pa/blob/main/CHANGELOG.md">更新日志</a>
</p>

---

## Pa 适合你吗？

### 适用场景

1. **用 AI Agent 编写底层或核心逻辑** — 内置 Agent Skills、AST 自动修复（`pac check --fix`）和结构化 JSON 诊断，减少模型在编译报错上的多轮试错。
2. **需要快速审查 AI 生成的原生代码** — 兼容标准 Python 语法（`ast.parse`）且函数体无类型注解。控制流一目了然，需要确认内存布局或释放时机时通过 VS Code LSP 悬停查看。
3. **对执行速度、冷启动和内存占用敏感** — 扁平连续内存排布、零拷贝 Python 互通、AOT LLVM `-O2` 编译。无 GC 停顿与 JIT 预热，产出的 `.so` 扩展体积约 50 KB。
4. **重视内存安全与边界隔离** — 静态类型推导、确定性 RAII 内存释放、编译期防数据竞争的 `@parallel`，配合 `zeroize` 内存擦除、`ct_eq`、日志脱敏及 `0700` 本地缓存隔离。
5. **希望保持轻量化工具链** — 无需配置数 GB 的重型编译环境，通过约 25 MB 的 `pip install` 即可编译原生二进制或扩展模块。

### 不适用场景

1. **偏好纯手工编写底层代码** — Pa 为「AI 生成 + 人类审查」工作流设计，严格的静态约束和禁用动态特性对纯手写会显得束手束脚。
2. **常规 Web 或 I/O 密集型后端服务** — 路由、鉴权、数据库交互等 I/O 场景使用 FastAPI、Node.js 或 Go 更合适；出现计算密集型热点循环时再引入 Pa 加速即可。

> 想看完整实测数据？速度、Peak RSS 与零拷贝基准都在 [benchmarks](https://github.com/palang-dev/pa/tree/main/benchmarks) 和 [palang.dev/zh/](https://palang.dev/zh/)。

### Pa 在 Python 原生生态中的定位

| 工具 | 核心设计侧重点 | 最适用场景 |
| --- | --- | --- |
| **Cython** | 直接操作 CPython C-API 与渐进式 `cdef` 类型标注 | 封装现有 C/C++ 库或直接操作 CPython 内部对象 |
| **Numba** | 与 NumPy 深度集成的运行时 LLVM JIT 编译 | 面向数组的数值与科学计算（可接受 JIT 冷启动预热） |
| **Rust (PyO3)** | 具备显式所有权、生命周期与 Cargo 生态的完整系统语言 | 由专业系统编程团队长期维护的大型原生基础设施 |
| **Pa** | 100% 标准 Python 语法、零函数体注解、确定性 RAII、AOT LLVM `-O2` 与结构化 JSON 诊断 | AI 原生开发流、高分支热循环、字符串/字节处理内核、轻量零依赖扩展或独立 CLI 二进制 |

---

## 快速开始

支持 Linux x86-64、macOS（arm64 / x86-64）与 Windows x64，以及 CPython 3.10–3.14。单个 **~25 MB** wheel 即可安装自包含裁剪版 LLVM 工具链（`clang` + `lld`）、`pac` CLI 与 LSP 服务器。

### 1. 安装与环境检查

```bash
pip install pa-compiler          # 开箱即用：自动安装 pa-compiler-core + pa-toolchain（内置裁剪 LLVM 19）
# 若不希望安装任何预编译二进制（~350 KB 纯 Python，配合系统 clang/gcc 或 [llvmlite]）：
# pip install pa-compiler-core
pac doctor
```

### 2. 编写 `hello.pa`

每个 `.pa` 文件都是标准 Python 语法——只需声明函数返回类型（`-> T`），函数体内部无需任何类型注解：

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

### 3. 直接原生运行

```bash
pac run hello.pa               # dev 模式：默认自举 pac_mini 零 libc 快路径（~5 ms 编译，运行后自动清理）
pac run --mode auto hello.pa   # auto 模式：快后端 / LLVM -O2 分层自动路由
pac run --mode prod hello.pa   # prod 模式：AOT LLVM -O2 优化
```

### 4. 下一步（可选）

- **在 Python 中原地加速**（`from pa_lang import pa`，支持 NumPy / `array` / `memoryview`）：
  ```python
  from pa_lang import pa

  total = pa.reduce(lambda acc, x: acc + x * x, buf, 0.0)
  ```
- **编译零依赖 `.so` / `.pyd` 扩展模块**：
  ```bash
  pac build --shared --mode prod kernel.pa -o pa_kernel.so
  ```
- **使用内置 [`libpa.*` 原生标准库](https://palang.dev/zh/libpa.html#stdlib)构建零 Python 独立程序**（21 个模块：`bytes`/`string`/`vec`/`map`/`arena`/`compress`/`table`/`json`/`csv`/`io`/`path`/`process`/`env`/`cli`/`math`/`stats`/`rand`/`hash`/`time`/`http`/`net`，可通过 `pac sig libpa.json` 速查签名）。
- **零 Python 自举编译器后端（`bootstrap/pac_mini.pa`，三代比特一致固定点，自举峰值内存 `< 100 MB`）**：POSIX 平台下纯 Pa 的 `check`/`run`/`build`/`test`/`sig`/`init` 默认接入 `pac_mini` 快路径（内置衔接 `pa-toolchain` 裁剪 LLVM、支持零 libc `--backend fast` 与 `--target` 跨架构直出，遇到 `.paw` 桥接自动回退 Python 后端，也可用 `--python-backend` 或 `PA_NATIVE=0` 切回；源码目录可通过 `scripts/build_standalone_pac.py` 构建零 Python 独立 POSIX 安装包）：
  ```bash
  pac init my_app && pac test my_app/main.pa
  pac check hello.pa && pac build --mode auto hello.pa -o hello
  pac build --target aarch64-linux hello.pa -o hello_arm64
  ```
- **安装内置 AI Skills 并运行结构化自愈检查**：
  ```bash
  pac skill --install claude     # 也支持：cursor, codex, copilot, antigravity
  pac check --fix hello.pa && pac check --ai-diagnostic --compact hello.pa
  ```
- **安装编辑器插件**（[VS Code Marketplace](https://marketplace.visualstudio.com/items?itemName=palang-dev.pa-lang) · [Open VSX](https://open-vsx.org/extension/palang-dev/pa-lang)，支持 VS Code / Cursor / Antigravity / VSCodium）：
  ```bash
  code --install-extension palang-dev.pa-lang
  ```

关于 `.paw` Python 桥接、预编译 [`libpa`](https://github.com/palang-dev/libpa) wheel、`@parallel` 多核并行循环以及 `--bundle` 打包分发，请参阅完整 [快速开始指南](https://palang.dev/zh/quickstart.html)。

<p align="center">
  <img src="https://raw.githubusercontent.com/palang-dev/pa/main/site/lsp-hover.png" alt="VS Code 中展示 Pa 变量的悬停内存审计卡片：LLVM 布局、128 B 大小、8 B 元素步长、栈存储与圈复杂度" width="760" />
</p>

---

## 仓库目录结构

```text
pa/
├── pa_lang/
│   ├── types.py, validator.py, infer.py   # 前端：子集校验、@parallel PA_E042、类型推导与逃逸分析
│   ├── paw.py, diagnostics.py, autofix.py # .paw 静态检查、AI JSON 修复工单与 AST --fix 自动修复
│   ├── codegen.py, build.py, toolchain.py # 纯 Python LLVM IR (_ir/)、内置裁剪 LLVM / llvmlite、@export
│   ├── runtime_core.c, runtime_bridge.c   # RAII 故障/打印核心、pthread/Win32 线程池与内嵌 CPython .paw 桥接
│   ├── runtime_interop.h                  # 双向零拷贝 Buffer Protocol、__array_interface__ v3 与 DLPack（PaBuffer/PaCSR）
│   ├── runtime_stdlib.c, stdlib/libpa/    # 内置零 Python 原生标准库（20 个 .pa 模块 + runtime/std_*.c）
│   ├── cli.py, native_backend.py          # `pac` CLI（build/run/check/test/sig/init/doctor/bundle/skill）与默认自举原生后端
│   ├── doctor.py, skills_cmd.py           # 环境诊断、跨机打包与 AI Skill 安装器
│   ├── lsp_server.py                      # 自动重载 LSP 服务（内联类型提示、悬停内存审计卡片）
│   ├── pa/                                # Python 原地快车道（`from pa_lang import pa` + 0700 私有缓存）
│   └── skills/                            # 随 wheel 打包分发的纯英文 SKILL.md 资产
├── bootstrap/                             # 纯 Pa 自举编译器（`pac_mini.pa`，三代比特一致固定点）
├── scripts/                               # 裁剪 LLVM 构建脚本、wheel 体积守卫、官网/诊断页/多语言构建脚本
├── skills/                                # AI Skills 源码（pa-coder, pa-py, py-to-pa, cpp-to-pa, core_cheatsheet, rules/）
├── vscode-pa/                             # VS Code 扩展（TextMate 语法高亮、LSP 客户端、语法测试）
├── examples/                              # pipeline_demo, hashlib_pa（Python 移植）, raytracer（C++ 移植）
├── benchmarks/                            # 可复现的速度、零拷贝跨界、Peak RSS 与 Token 基准套件
├── site/                                  # palang.dev 静态官网（含 EN/ZH/JA 展示页、拆分架构页与诊断参考）
└── tests/                                 # Pytest 测试套件（前端、代码生成、并行、加固、LSP、doctor、skill）
```

---

## 从源码构建与测试

```bash
git clone https://github.com/palang-dev/pa.git && cd pa
uv venv --python 3.12 .venv        # 或任意带 Python.h 与共享 libpython 的 CPython 3.10–3.14
source .venv/bin/activate
pip install -e ".[dev]"

pac doctor                         # 检查内置/系统 LLVM、C 链接器、Python.h 与共享 libpython
pac check examples tests           # 运行 Pa 前端静态检查
pytest -q                          # 运行编译器、运行时、并行、LSP、doctor 与 CLI 测试套件
(cd vscode-pa && npm test)         # 运行 VS Code TextMate 语法测试
```

---

## 当前状态与路线图

**当前版本（`v0.2.0` alpha + `main`）：**
- **支持平台**：Linux x86-64 / ARM64、macOS（arm64 / x86-64）、Windows x64，CPython 3.10–3.14；平台 wheel 分发 `pa-toolchain`（内置宿主架构裁剪版 LLVM 19 `clang` + `lld` 与 POSIX 预编译自举 `pac_mini`），源码安装自动回退至 `llvmlite` / 系统 `clang` / `gcc` / MSVC `cl`。
- **已包含能力**：零函数体注解 `.pa` 编译器（`int`/`uint`/`float`/`bool`、显式位宽 `int32`/`uint8`/`uint32`/`uint64`/`float32` 及短别名 `i32`/`u8`/`u32`/`u64`/`f32`、`**`、零拷贝 `str_view` 切片、`@struct`、栈/RAII `Vec`、扁平 CSR `Vec[Vec[T]]`、`String`、`libm`、`@parallel`/`parallel()` 数据并行循环与编译期竞争检查 `PA_E042`、`zeroize(mut(buf))`、`ct_eq(a, b)`、多文件 `.pa` 模块导入）、Python 原地快车道（`from pa_lang import pa`）、带双向海关校验与静态安全审计（`PA_E091`）的 `.paw` 零拷贝 CPython 桥接、基于 Python Buffer Protocol / `__array_interface__` v3 / DLPack v0.8–v1.0 的 `--shared` / `--abi3` 双向零拷贝 NumPy/AI 内存互通（`PaBuffer` / `PaCSR` 零拷贝导出与连续 `ndarray` 原地接管）、`--bounds-check` / `--allow-unsafe`、`pac check --fix` / `--ai-diagnostic --compact`、`pac sig`、`pac doctor` / `pac bundle`、`pac skill`、`pac lsp` 以及 VS Code 扩展。

**后续规划：**
- 持续扩充 [`libpa`](https://github.com/palang-dev/libpa) 生态（`levenshtein-pa`、`utm-pa`、`kdtree-pa`、`bm25-pa`），提供零编译安装的 Python 加速 wheel 与纯 `.pa` 静态库。
- *(低优先级)* 支持 `@struct` 内嵌递归 RAII 析构的 `Vec` 字段（当前推荐使用扁平 SoA 数组或 CSR `Vec[Vec[T]]`）。

**明确不做（Non-goals）：**
- 静态链接 `libpython` 生成单文件自包含二进制——标准 Python 发行版（尤其是 Windows/macOS）不提供可移植的 `libpython.a`，且 NumPy 等第三方 C 扩展依赖动态 `libpython`。如需自包含目录分发，请使用 `pac build --bundle --with-stdlib`。

---

## 开源协议

MIT — 详见 [LICENSE](https://github.com/palang-dev/pa/blob/main/LICENSE)。发版流程见 [RELEASING.md](https://github.com/palang-dev/pa/blob/main/RELEASING.md)。
