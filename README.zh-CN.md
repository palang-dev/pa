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

## 快速决策指南

Pa 专为 **AI 编写、人类可在数秒内完成白盒审计的原生算力内核与独立工具** 而设计。

### 什么时候选择 Pa

1. **喜欢用 AI 写代码** — 围绕 **AI-Native 工作流** 打造：内置 AST 零 Token 自动修复（`pac check --fix`）、结构化 JSON 修复工单（`pac check --ai-diagnostic --compact`）以及随包内置的 Agent Skills（`pac skill --install`），让编码智能体确定性地编写并单轮自愈原生代码。
2. **想秒级白盒审计代码** — **100% 标准 Python 语法**（兼容 `ast.parse`），**函数体零类型注解**，调用侧显式标注 `mut(...)`，配合编译器强制的可读性/复杂度护栏与 VS Code LSP 悬停内存审计卡片，审查者一眼即可看清核心逻辑与内存布局。
3. **希望代码省内存、跑得快** — **拍扁连续内存布局**（栈数组、RAII `Vec`、扁平 CSR `Vec[Vec[T]]`、基于 `PyBUF_READ` 的零拷贝 `span[T]`）配合 **AOT LLVM `-O2` 编译与循环融合**——无 GC 停顿、无 JIT 预热，产出的 `.so`/`.pyd` 零依赖且仅约 ~50 KB，独立二进制峰值 RSS 低至 ~1.7 MB。
4. **希望代码默认安全且防敏感信息泄露** — 全程序**静态类型推导**与**确定性 RAII 自动内存管理**（默认禁用裸指针 `PA_E006`），编译期借用与 `@parallel` 数据竞争拦截（`PA_E041`/`PA_E042`），并内置**敏感信息防泄露与缓存隔离清理机制**：不可被优化消除的 `zeroize(mut(buf))` 内存擦除、常量时间字节比较 `ct_eq(a, b)`、生产模式故障快照默认脱敏、`0700` 私有隔离的快车道 `.so` 缓存（拒绝符号链接或同组/全局可写目录）以及 `.paw` 静态安全审计（`PA_E091`）。
5. **愿意接受新鲜事物** — 告别动辄数 GB 的底层 SDK、繁琐的生命周期/FFI 样板代码与漫长的冷编译等待，仅需安装单个 **~25 MB** wheel，即可体验面向 AI 时代的顺滑原生开发流程。

### 什么时候不建议选择 Pa

1. **追求纯粹人类从零手写编码体验** — Pa 专为 **AI 生成 + 人类白盒审计** 设计，优先保证严格的编译器护栏、收敛的语法子集与机器可读的修复闭环，而非迎合自由奔放的纯手工编写习惯。
2. **常规 Web / 网络应用后端服务** — I/O 密集型的接口路由、鉴权与业务编排应交给 FastAPI、Node.js 或 Go 等成熟后端框架；Pa 专注承担它们背后的**核心算力内核**（通过 `--shared` 扩展或 `.paw` 桥接调用）。

> 需要复现速度、Peak RSS 与零拷贝跨界评测数据？请查看 [benchmarks](https://github.com/palang-dev/pa/tree/main/benchmarks) 与 [palang.dev/zh/](https://palang.dev/zh/)。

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
pip install pa-compiler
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
pac run hello.pa               # dev 模式（带越界检查，运行后自动清理）
pac run --mode prod hello.pa   # prod 模式（AOT LLVM -O2 优化）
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
- **使用内置 [`libpa.*` 原生标准库](https://palang.dev/zh/libpa.html#stdlib)构建零 Python 独立程序**（17 个模块：`bytes`/`string`/`vec`/`map`/`arena`/`json`/`csv`/`io`/`env`/`cli`/`math`/`stats`/`rand`/`hash`/`time`/`http`/`net`，可通过 `pac sig libpa.json` 速查签名）。
- **安装内置 AI Skills 并运行结构化自愈检查**：
  ```bash
  pac skill --install claude     # 也支持：cursor, codex, copilot, antigravity
  pac check --fix hello.pa && pac check --ai-diagnostic --compact hello.pa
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
│   ├── runtime_stdlib.c, stdlib/libpa/    # 内置零 Python 原生标准库（17 个 .pa 模块 + runtime/std_*.c）
│   ├── cli.py, doctor.py, skills_cmd.py   # `pac` CLI: run, check, build, sig, doctor, bundle, skill
│   ├── lsp_server.py                      # 自动重载 LSP 服务（内联类型提示、悬停内存审计卡片）
│   ├── pa/                                # Python 原地快车道（`from pa_lang import pa` + 0700 私有缓存）
│   └── skills/                            # 随 wheel 打包分发的纯英文 SKILL.md 资产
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

**当前版本（`v0.1.2` alpha + `main`）：**
- **支持平台**：Linux x86-64、macOS（arm64 / x86-64）、Windows x64，CPython 3.10–3.14；平台 wheel 内置宿主架构裁剪版 LLVM 工具链（`clang` + `lld`），源码安装自动回退至 `llvmlite` / 系统 `clang` / `gcc` / MSVC `cl`。
- **已包含能力**：零函数体注解 `.pa` 编译器（`int`/`uint`/`float`/`bool`、显式位宽 `int32`/`uint8`/`uint32`/`uint64`/`float32` 及短别名 `i32`/`u8`/`u32`/`u64`/`f32`、`**`、零拷贝 `str_view` 切片、`@struct`、栈/RAII `Vec`、扁平 CSR `Vec[Vec[T]]`、`String`、`libm`、`@parallel`/`parallel()` 数据并行循环与编译期竞争检查 `PA_E042`、`zeroize(mut(buf))`、`ct_eq(a, b)`、多文件 `.pa` 模块导入）、Python 原地快车道（`from pa_lang import pa`）、带双向海关校验与静态安全审计（`PA_E091`）的 `.paw` 零拷贝 CPython 桥接、基于 Python Buffer Protocol / `__array_interface__` v3 / DLPack v0.8–v1.0 的 `--shared` / `--abi3` 双向零拷贝 NumPy/AI 内存互通（`PaBuffer` / `PaCSR` 零拷贝导出与连续 `ndarray` 原地接管）、`--bounds-check` / `--allow-unsafe`、`pac check --fix` / `--ai-diagnostic --compact`、`pac sig`、`pac doctor` / `pac bundle`、`pac skill`、`pac lsp` 以及 VS Code 扩展。

**后续规划：**
- 持续扩充 [`libpa`](https://github.com/palang-dev/libpa) 生态（`levenshtein-pa`、`utm-pa`、`kdtree-pa`、`bm25-pa`），提供零编译安装的 Python 加速 wheel 与纯 `.pa` 静态库。
- *(低优先级)* 支持 `@struct` 内嵌递归 RAII 析构的 `Vec` 字段（当前推荐使用扁平 SoA 数组或 CSR `Vec[Vec[T]]`）。

**明确不做（Non-goals）：**
- 静态链接 `libpython` 生成单文件自包含二进制——标准 Python 发行版（尤其是 Windows/macOS）不提供可移植的 `libpython.a`，且 NumPy 等第三方 C 扩展依赖动态 `libpython`。如需自包含目录分发，请使用 `pac build --bundle --with-stdlib`。

---

## 开源协议

MIT — 详见 [LICENSE](https://github.com/palang-dev/pa/blob/main/LICENSE)。发版流程见 [RELEASING.md](https://github.com/palang-dev/pa/blob/main/RELEASING.md)。
