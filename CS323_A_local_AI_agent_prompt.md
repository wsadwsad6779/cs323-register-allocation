# CS323 Register Allocation Experiment — 成员 A 本地 AI Agent 完整开发任务

你现在是我的本地软件工程 Agent。请在**当前工作目录**中实施并实际运行一个用于 CS323 编译原理 Research Report 的可复现 LLVM Register Allocation 实验平台。**不要停留在设计、伪代码或教程**；除非缺少必需系统工具或权限，必须创建代码、执行测试、诊断失败并修正，直到能运行端到端 Smoke Test。完成后给我确切的运行命令、文件路径、真实终端输出、失败或风险以及后续要做的工作。

## 0. 项目背景、职责边界与优先级

三人分工：A（我）是唯一核心代码所有人，负责测试程序生成、调用 Clang/LLVM、寄存器分配器比较、编译统计、Benchmark、数据导出及复现；B 负责文献、实验设计和技术机制审查；C 负责独立验证数据、统计分析和高质量图表。**不要创建或修改 `research/`、`analysis/`、`report/` 中的其他成员文件**。核心代码保存在 A 管理的目录。

本项目截止日期紧，目标是先做出**可靠的完整小实验**，而不是先写论文、实现 LLVM 寄存器分配器或者做很大的框架。不要自行编造任何实验结果、运行日志或论文结论，也不要假装执行了未执行的命令。

目标研究问题：
- RQ1：当真正的机器级寄存器压力增加时，LLVM 中的 Spill/Reload 相关行为如何变化？
- RQ2：在**相同输入 LLVM IR** 与相同目标架构/优化配置下，Greedy 和 Fast Register Allocator 的编译成本与生成代码质量有什么差别？
- RQ3：分配结果如何影响执行时间？哪些差异能用 MIR/汇编解释？

**关键科学规则**：
1. 源码变量数 ≠ 寄存器压力。必须尽可能通过分配前 MIR/虚拟寄存器活跃区间、寄存器类等机器级证据验证；不能直接把生成器参数命名为“已测寄存器压力”。
2. LLVM Greedy 的 InlineSpiller `NumSpills/NumReloads`、VirtRegMap `NumSpillSlots`，与 Fast 的 `NumStores/NumLoads` 指标未必同义。**不得未经确认就放在同一张“Spill Count”图上比较**。先保存各自原始计数、来源、度量定义，等待 B 审查；不能测得时标记 null/unknown，绝不能记成 0。
3. 汇编里的 `mov` / 栈访问不一定是分配器生成的 spill，也可能来自 ABI、prologue、局部数组、callee-saved register、普通内存操作；统计时必须有来源证据及验证，不得简单 grep 全部栈访问便命名为 spill。
4. 固定 Clang/llc 的版本、Target Triple、CPU 特性、优化参数。同一 case 的 Greedy 与 Fast 必须由完全相同的 `.ll` 或 `.bc` 输入生成，验证 SHA-256 一致。
5. 所有 C 测试程序必须避免 undefined behavior（尤其是有符号整数溢出、越界、未初始化变量、无效移位、除零）。建议使用 `uint64_t` 的定义良好的模 2^64 算术，数据来自运行时输入，防止代码被完全常量折叠或删掉。
6. 统计静态代码大小、编译时间、LLVM 内部指标和运行时间时必须标明各自含义，不能混称。

## 1. 必读的官方资料与开源源码（请先访问；离线时说明无法访问，不要凭空引用细节）

1. LLVM `llc` 手册（`--regalloc=basic|fast|greedy|pbqp`、`--stats`、`--save-stats`、`--time-passes`）：https://llvm.org/docs/CommandGuide/llc.html
2. LLVM Code Generator 总览：https://llvm.org/docs/CodeGenerator.html
3. LLVM Machine IR / MIR 格式、`-stop-before` / `-stop-after`：https://llvm.org/docs/MIRLangRef.html
4. LLVM Getting Started / Clang→IR：https://llvm.org/docs/GettingStarted.html
5. 官方 LLVM 源码仓库：https://github.com/llvm/llvm-project
6. Greedy Allocator：https://github.com/llvm/llvm-project/blob/main/llvm/lib/CodeGen/RegAllocGreedy.cpp
7. Fast Allocator：https://github.com/llvm/llvm-project/blob/main/llvm/lib/CodeGen/RegAllocFast.cpp
8. Inline Spiller 的统计定义：https://github.com/llvm/llvm-project/blob/main/llvm/lib/CodeGen/InlineSpiller.cpp
9. VirtRegMap 的 spill-slot 统计：https://github.com/llvm/llvm-project/blob/main/llvm/lib/CodeGen/VirtRegMap.cpp
10. Greedy 的设计背景：https://blog.llvm.org/2011/09/greedy-register-allocation-in-llvm-30.html
11. 直接相关论文：A Detailed Analysis of the LLVM's Register Allocators (SCCC 2012)：https://www.computer.org/csdl/proceedings-article/sccc/2012/2937a190/12OmNwvVrGq
12. 可选微基准框架（不要为了它阻塞项目）：https://github.com/google/benchmark

优先直接使用机器里已经安装的 clang、llc、llvm-size/size、Python 3、标准 C 库，不要默认 clone 整个 llvm-project（非常大）、编译 LLVM 或安装大量依赖。需要管理员权限时停下来，给出具体命令让我确认；不要自行 sudo。若 `llc` 缺失，说明缺什么与如何安装；对 Debian/Ubuntu 可参考 https://apt.llvm.org/，但不要假设本机是 Ubuntu。

## 2. 目录结构和文件权限

创建以下 A 独占结构（根目录 README、Makefile/启动脚本由我即 A 管理；只创建轻量使用说明）：

```text
cs323-register-allocation/
  README.md
  .gitignore
  run.py                         # 统一入口，支持 doctor/smoke/full
  config/experiment.json        # 固定参数、工具路径、版本、种子、重复次数
  contracts/schema.md           # 给 B/C 的稳定数据接口
  src/
    generator.py                # C kernel 工作负载生成
    toolchain.py                # 环境检测/版本与 flag 探测
    compile_cases.py            # C -> LLVM IR -> llc -> .o/.s -> 链接
    pressure_check.py           # MIR/压力证据；标记验证等级
    stats_parser.py             # 可核查的 LLVM stats，保留来源
    bench_harness.c             # C 计时 + 输出校验
    bench_runner.py             # 重复测量/顺序打乱/导出 CSV
    validate_results.py         # 跨 allocator 一致性及数据完整性
  tests/
    test_generator.py
    test_stats_parser.py
    test_schema.py
  examples/
    minimal_kernel.c            # Smoke Test 独立小样例
  data/                         # A 负责生成；不要让 C 修改原始数据
    raw/                        # 原始 logs/MIR/IR/asm/obj，通常 gitignore
    exports/                    # 交付的 CSV、环境和摘要信息
  docs/
    how_to_run.md
    metrics_and_limitations.md
```

**不要动** `research/`、`analysis/`、`report/`；可以建议它们未来如何读取 `data/exports`。不需要本次生成正式图表或最终报告，那是 C 和全组后期任务。

## 3. 统一函数接口及程序生成

所有生成的 case 对外暴露以下符号（C ABI）：

```c
#include <stdint.h>
#include <stddef.h>
uint64_t kernel(const uint64_t *input, size_t n);
```

要求：
- 设计两种 family：`arithmetic`（多个独立且互相交错使用的临时值、长 live range）；`branch`（输入相关分支并保留多个中间结果）。每个 case 使用同名 `kernel`，分别编译链接为独立可执行文件。
- 三档 `low/medium/high`，例如使用不同的**预期同时存活值数量**作为可调生成参数；先尝试 `[4, 12, 24]`，实际效果以 MIR/机器级证据为准，若被优化掉则调整生成策略。
- 每档固定三个随机种子，`seed=[1,2,3]`。初版完整矩阵：2 families × 3 target levels × 3 seeds × 2 allocators = 36 编译配置。
- 加入运行时输入依赖，所有输出均依赖核心计算；避免 dead code elimination、自动向量化导致不同实验意图或不小心测到内存读写而不是寄存器压力。不能使用 `volatile` 大量强行制造内存访问伪装为寄存器压力；也不要往被测 kernel 中加入会扭曲 RA 的 I/O。
- 保证 C99/C11 合法、没有 UB。为不同 case 制作静态测试/校验，必要时用 UBSan 做独立检查（不能把 sanitizer 的构建结果用于性能测量）。
- 对每个 case 输出 C 源代码和固定 seed/参数的 manifest。基于同一 `.ll` 对比分配器；IR 文件要存原样并计算 SHA-256。
- Benchmark harness 使用固定且确定性的运行时数组输入，输入长度严格为正并满足生成器的索引约束；比较不同 allocator 输出 checksum 是否一致。独立的参考实现或小规模 C 基准用于检查核心算法结果，不只比较编译器间的一致性。

## 4. Clang/LLVM 编译流程（必须真实执行并验证 flag）

- 先执行 `clang --version`、`llc --version`、`llc --help`、`llc --help-hidden`、`uname -m`、`python3 --version`，记录原始输出到 env 文件。检查 Clang/llc **主版本匹配**以及 IR 能否被 llc 识别；若不一致优先寻找带版本号的 clang/llc，不能悄悄继续一个不兼容组合。
- 对 case `clang -O2 -S -emit-llvm case.c -o case.ll` 生成统一 IR（必要时补充合理且一致的 flags，并记录）；对所有分配器必须重用同一个输入文件而非分别从 C 重新编译。
- 使用 `llc -O=2 -regalloc=greedy -filetype=obj case.ll -o greedy.o`、`llc -O=2 -regalloc=fast -filetype=obj case.ll -o fast.o`。以上是待探测的示例，必须以本机 `llc --help` 和实际运行成功为准。分别保存汇编 `.s` 用于审查；同一对比固定 triple / `-mcpu` / `-mattr` 和完整命令。
- 对 `kernel.o` 与统一 `bench_harness.o` 链接，绝不启用 LTO。Harness 不能和 kernel 放在同一个全程序优化单元，避免链接时优化消除测试。
- `compile_ms` 记录某条 llc 进程的 wall-clock time（多个重复、至少保存每次记录），**不要称它是 register allocation pass time**。可选使用 `--time-passes` 分析 pass 耗时，但可靠性、可用性需检测。
- 二进制大小要区分 `object_file_bytes`（整个 .o 文件）和 `text_section_bytes`（机器代码 `.text`，使用 llvm-size/size 读取）。无相应工具则字段空，不得伪造。
- 对 `--stats` / `--save-stats` 做功能探测；如果编译器没有启用 stats 或输出不存在，明确记录 `stats_available=false` 和原因。不要把 missing stats 转成 0；保存 stderr/stdout/原始 JSON。

## 5. 寄存器压力与 Spill 的严格验证

**重要：这是研究中最容易出错的环节。**

1. 尝试用 `llc -stop-before=<经探测的分配阶段>` 导出分配前 MIR，先参照官方 MIR 文档验证实际 pass 名称及该命令可用。不要写死版本相关的隐藏 pass 名称并假装成功。
2. 对每一个压力档位保存至少一个 MIR 样本。若能可靠提取机器级 live interval / pressure analysis 的最大同时活跃寄存器单元，记录 `measured_pressure`、单位、解析来源和算法；若无法从当前工具可靠导出，就只保留预设压力参数 `target_pressure` 与 `pressure_verified=false`，另附 MIR 供 B 人工审查。**不能把 MIR 虚拟寄存器数量简单等同于 peak pressure，也不能用 C 变量个数代替 measured pressure。**
3. 原始 stats 可能有 `NumSpills`, `NumReloads`, `NumSpillSlots`，Fast 可能是 `NumStores`, `NumLoads`。按工具/分配器分别命名字段并记录对应 LLVM 统计名称、源码位置；未建立语义可比性前，禁止直接画跨 allocator 的 spill count 对比。
4. 优先保留真实的分配前/后的 MIR、统计输出、`.s`、对应具体 case 的说明，使 B 可以核实 Spill/Reload。不要将所有栈操作粗暴归类为 spill。若不能可靠归因，将 `spill_count_verified=false`，不要强行生成结论。
5. 如果压力档位未呈现有效差异，程序生成器应调整有意义的活跃区间设计，再重新运行 Smoke Test；**若最终仍不能可靠确认，必须明确报告风险并把“压力递增”标记为未验证，不可以给出假的成功信息。**

## 6. Benchmark 设计与正确性校验

- 使用单独的 `bench_harness.c`，标准 C API，固定种子产生输入，打印机器可解析的单行 JSON（至少：checksum、calls、elapsed_ns、ns_per_call、valid）。用高精度单调时钟（Linux 可用 `clock_gettime(CLOCK_MONOTONIC_RAW)` 或 PORTABLE_MONOTONIC，须实际探测并验证编译）。
- 预热独立于正式测量；调整调用次数，使每个正式样本时间足够长（例如目标大于 50–100 ms），降低测量误差；不把进程启动时间算进每次 kernel 的时间。
- 对每组至少 10 次独立 trial。保存每次原始时长、调用次数、标准化 ns/call、校验和，C 会自己进行中位数、误差条等统计。
- 每个 case 的 Greedy/Fast 采用完全相同的输入、相同 `n`、相同调用次数/参数；跨 allocator 比对 checksum。可随机化或交替 allocator 的测量次序，记录顺序与环境；避免一方总在机器升温后执行。所有结果校验失败时，该记录必须标 `valid=false`，不能进入正式比较。
- 注意防止 `kernel` 被 DCE 或编译成常数：从外部输入读取，noinline 或独立目标文件，校验结果被真正使用。必要时检查生成机器码内容。
- 给每个子进程配置超时、明确退出码与错误日志，不能在某些 case 失败时静默地跳过；失败记录写入错误摘要。

## 7. 交付给 B/C 的数据格式（稳定契约）

在 `contracts/schema.md` 解释字段类型/单位/缺失值、计算方法与数据源，并实际导出以下文件到 `data/exports/latest/`：

**`manifest.csv`**：`case_id,family,target_pressure,seed,source_path,ir_path,ir_sha256,pressure_verified,measured_pressure,pressure_method,pressure_evidence_path`

**`compile_results.csv`**：`run_id,case_id,allocator,trial,clang_version,llc_version,target_triple,target_cpu,ir_sha256,llc_wall_ms,object_file_bytes,text_section_bytes,stats_available,stats_source,greedy_num_spills,greedy_num_reloads,fast_num_stores,fast_num_loads,spill_slots,spill_count_verified,status,error_log_path`

**`runtime_results.csv`**：`run_id,case_id,allocator,trial,order_index,input_seed,input_size,calls,elapsed_ns,ns_per_call,checksum,valid,status,error_log_path`

此外保存：
- `environment.json`：操作系统、CPU、架构、工具绝对路径及版本、优化 flags、目标 triple/cpu、配置快照、时间戳、Git commit hash（如果存在）；
- `run_summary.json`：样本数量、成功/失败数量、缺失统计、checksum mismatch、证据等级、生成文件路径；
- `raw/` 下原始 C/LLVM IR/MIR/汇编/对象文件、终端日志，按 case/allocator/trial 分开，便于审查。

同一 run 应可追溯到每条命令及其输入文件，所有实验值来自真实工具执行。禁止把 mock 数据放进正式 results；如果为了测试绘图接口生成示例，必须放在 `tests/fixtures/` 并明确 `SYNTHETIC`。

## 8. 一键执行入口和测试标准

提供统一 Python CLI：

```bash
python3 run.py --mode doctor
python3 run.py --mode smoke
python3 run.py --mode full
```

可选 Makefile 包装，但上面的命令必须工作。

- `doctor`：检测工具、版本是否一致、基本示例是否可编译及链接、必须的参数是否可用；不生成假的实验数据。缺少依赖时给出清楚、针对检测到的 OS 的安装建议；需要 sudo/管理员权限时停止请求用户确认。
- `smoke`：只用两种压力参数、至少一个 family、单个 seed、两个 allocator 完成 C → LLVM IR → llc → object → link → run → correct output → CSV，一并验证 stats/MIR 能力。正常完成后打印文件路径及验证等级。
- `full`：执行约定的 2 family × 3 pressure × 3 seed × 2 allocator = 36 个编译配置，每组 10 次性能 trial（如预算不足先降低，但 CLI 能覆盖完整矩阵），生成 CSV、raw logs、元数据与摘要。出现失败需在 summary 中详细保留原因，非零退出码或清晰报告 partial success，不可宣称全部成功。
- 环境需要 Linux x86_64 优先；macOS 和 Windows/WSL 可支持则说明，但不要牺牲首选平台稳定性。Windows 本机如复杂，明确推荐 WSL2。
- 请为数据格式、代码生成和统计解析写 `unittest`。`smoke` 与完整流程需要真实工具集成测试；至少运行 `python3 -m unittest discover -s tests -v` 并展示输出。
- `.gitignore` 排除编译产物、大型 raw logs、虚拟环境、临时文件；保留脚本、版本说明、少量关键可复现样例以及有代表性的干净结果摘要。不能把大型 LLVM 源码下载进项目。

## 9. 实施方式：自主执行，不要停在概念建议

按以下顺序连续做：
1. `ls`/检查当前项目结构，避免误删已有文件。检测本机 OS、clang/llc/toolchain。
2. 访问官方资料，基于实际 LLVM 版本确认选项；维护 `docs/metrics_and_limitations.md` 链接与指标来源。
3. 建立上述代码和接口（先 smoke 最小路径，后完整矩阵）。
4. 实际执行单元测试、`doctor`、`smoke`；每次遇到失败先读 stderr，定位后修改**本项目 A 负责的文件**并重试。不要在没有运行过测试的情况下说“已经跑通”。
5. `smoke` 成功且可靠性检查基本可行之后，运行 `full`，或受时间限制运行一个小批次并明确后续需要补跑的命令。保留每次运行与失败日志。
6. 写 `README.md` 和 `docs/how_to_run.md`：依赖、可复现命令、CSV 路径、故障排查；向 B/C 输出数据字典。
7. 给我一份最终中文验收报告：**哪些功能真正测试通过、工具版本、smoke/full 成功多少组、哪些数据经过验证、哪些指标不可比较、日志及 CSV 路径、还有哪些真实风险。**

## 10. 必须停止并向我确认的情况

- 需要 sudo、修改系统包源、下载/构建体积巨大的 LLVM 或安装 GPU 驱动；
- Clang/llc 主版本不兼容而找不到对应版本；
- 没有足够工具支持所需统计，且你无法通过验证方案说明其正确性；
- 要修改其他人的 `research/`、`analysis/`、`report/` 目录；
- 要上传数据、访问私有 GitHub 仓库或执行 `git push` / 覆盖远端分支（没有授权不要操作）。

**最终优先级是：实验可信度 > 端到端可运行 > 可复现性 > 样本规模 > 代码美观。现在从检查本地环境与项目目录开始，立即动手创建代码并实际运行。**
