# Pa (`palang`) 长期路线图（Long-Term Roadmap）

> 本文件记录 Pa 在当前编译器与工具链主线稳定落地之后的长期演进规划，不阻塞当前核心编译器开发与发布节奏。

---

## 长期专项：纯 Pa 零依赖本地推理内核 & 内置代码小模型 `pa-nano`

### 定位与触发前提

- **目标**：依托 Pa 自举 `--backend fast` 的零 libc、毫秒编译、原生 SIMD 与多线程能力，打造纯 Pa 编写的零依赖本地 Transformer 推理引擎，并在后期挂载基于 Pa 黄金语料微调的 4-bit 量化内置代码小模型 `pa-nano`，实现完全本地化、零云端成本的 `pac` 诊断自愈与代码补全。
- **启动前提**：等待 Pa 编译器核心、语言规范、`libpa.*` 标准库与 `--ai-diagnostic` 诊断格式完全稳定落地后再正式启动，避免过早耦合 ABI 或让微调模型学到过期语法。

---

### 前置阶段：融入主线的 3 项通用编译器底座

以下能力属于通用系统语言基础设施，优先自然融入 Pa 编译器主线演进（而非为单个应用临时定制）：

1. **常驻零 libc `futex` 线程池**（升级 `bootstrap/pa_dev_mt.pa` / `pa_arm64_mt.pa`）
   - 将 `parallel(n)` 从每次 `SYS_mmap` + `SYS_clone` + `SYS_munmap` 升级为常驻 worker 池。
   - 降低并行触发阈值（从当前 `N >= 1024` 放宽至如 `N >= 32`），支持中小维度矩阵向量乘的低开销多核并行。
2. **`bytes_view` 零拷贝数值读取原语**
   - 配合 Stage 14 已落地的 `fs_mmap_ro`，补充 `bytes_f32_at` / `bytes_f64_at` / `bytes_i32_at` / `bytes_u16_at` 等零拷贝读取原语，实现大型二进制权重与数据文件的毫秒级冷启动映射。
3. **`f32` 与低比特量化 SIMD 微内核**（扩展 `bootstrap/pa_dev_simd.pa` / `pa_arm64_simd.pa`）
   - 在现有 4×8 AVX2+FMA `f64` 矩阵乘与 NEON 内核基础上，补充无堆分配偏移点积与 `F32` / `Q4_0`（及 `Q4_0 × Q8_0` 整数点积）MatVec 微内核，榨干多核内存带宽。

---

### 第一阶段：纯 Pa 零依赖微型 Transformer 推理内核

- **架构选型：直接采用 LLaMA / Qwen2.5 统一架构**（避免从 GPT-2 起步导致二期重写）
  - 核心算子：纯 Pa `fast_exp`（无 `libm` 依赖的多项式逼近）、RMSNorm、RoPE（初始化预计算 `sin`/`cos` 表）、SwiGLU、GQA（Grouped-Query Attention）、KV-Cache、可选 QKV bias 与 `tie_word_embeddings` 开关。
  - 内存策略：启动时一次性静态预分配 `RunState`（activations + KV-Cache），推理循环全程 **0 堆分配**，天然契合 bump arena。
- **权重格式（极简零拷贝 `.pagg`）**
  - 128B 对齐 header（维度、层数、头数、`rope_theta`、量化类型、flags）+ 64B 对齐 raw tensor 块，直接由 `fs_mmap_ro` 映射；配轻量 Python 脚本将 HuggingFace `safetensors` / LoRA merge 权重一键量化导出。
- **验证里程碑**
  1. **M1（架构与精度闭环）**：以 F32 跑通开源超小权重（如 `stories260K` / `stories15M`），对齐参考实现 logits 误差 `< 1e-4`。
  2. **M2（量化与多核加速）**：接入常驻零 libc 线程池与 `Q4_0` AVX2+FMA MatVec 内核，量化版 `stories15M` 同机对标 `llama2.c`（`gcc -O3 -march=native -fopenmp`）。
  3. **M3（挂载官方代码底座）**：纯 Pa 实现 Byte-Level BPE Tokenizer（复用 SSE2 SwissTable `FastMap`）与 Chat/FIM 模板，零依赖单文件可执行程序直接跑通官方 `Qwen2.5-Coder-0.5B` Q4_0（~290 MB）。

---

### 第二阶段：微调内置小模型 `pa-nano`

- **基座与体积**：先以 `Qwen2.5-Coder-0.5B-Instruct`（Q4_0 ~290 MB，4 核 CPU 预期 25–60 tok/s）跑通闭环，后续无缝切换同架构 `Qwen2.5-Coder-1.5B-Instruct`（Q4_0 ~900 MB）。
- **核心本地场景**（聚焦 0.5B–1.5B 甜蜜点）：
  1. **`pac check --ai-diagnostic --compact` 本地闭环自愈**：输入单根因票据 + 局部代码窗 → 生成 `SEARCH/REPLACE` 补丁 → 本地编译器验证，实现零云端 Token 消耗的离线自愈。
  2. **IDE 本地 FIM（Fill-in-the-Middle）代码补全**：利用 Qwen2.5-Coder 原生 FIM 能力提供低延迟本地补全。
  3. **Python / C++ 小函数向 Pa 局部迁移**。
- **训练与部署管线**：黄金语料 LoRA 微调 → 合并权重 → 4-bit 量化导出 `.pagg` → 直接挂载进第一阶段纯 Pa 推理内核。

---

### 现阶段零成本伏笔（随主线日常沉淀）

- 日常开发、`token_bench` 评测与 AI 修错过程中，将 **100% 通过 `pac check --strict` + 单测** 的高质量 Pa 源码，以及真实的 `(compact 诊断票据 → 局部修复补丁)` 轨迹顺手归档沉淀，为第二阶段 `pa-nano` 储备高纯度拒绝采样语料。
