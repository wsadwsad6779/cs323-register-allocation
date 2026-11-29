# CS323 寄存器分配实验平台（成员 A）

面向 CS323 编译原理 Research Report 的可复现 LLVM 寄存器分配实验平台。

本目录由 **成员 A（核心代码）** 独占维护。`research/`、`analysis/`、`report/` 属于 B/C，
本项目的任何脚本都不会写入那些目录。

> **给 B/C 的最短路径**：先读 [§7 数据契约](#7-数据契约给-bc) 和
> [contracts/schema.md](contracts/schema.md)，再读
> [docs/metrics_and_limitations.md](docs/metrics_and_limitations.md)（指标定义与已知偏差）。
> 所有图表所需数据已聚合在 `data/exports/latest/chart_data.json`。

---

## 1. 一句话概览

**同一份 LLVM IR** → 四个寄存器分配器（greedy / fast / basic / pbqp）→ 测
机器级寄存器压力、spill 行为、编译成本、代码尺寸与运行时间。

| 项目 | 规模 |
|---|---|
| 用例（case） | **120**（2 workload family × 3 压力档 × 20 seed） |
| 编译配置 | **480**（120 case × 4 分配器） |
| 运行样本 | **4800**（480 配置 × 10 独立 trial） |
| 额外实验 | **30** 行寄存器数量消融（ablation） |
| 单元测试 | **103** 个，全通过 |

---

## 2. 环境要求与安装

| 组件 | 本机版本 | 说明 |
|---|---|---|
| 系统 | WSL2 Ubuntu 26.04.1，kernel 6.18.58.1-microsoft-standard-WSL2 | Windows 下必须在 WSL2 里跑 |
| CPU | Intel Core Ultra 7 255HX，x86_64，20 逻辑核 | |
| clang | 21.1.8 (`/usr/bin/clang`) | **必须与 llc 主版本一致**，doctor 会强制校验 |
| llc | **21.1.8 断言版** (`/home/asus/llvm-build/bin/llc`) | 见 §2.1，普通发行版**没有** `-stats` |
| llvm-size | 21.1.8 | 用于 `text_section_bytes` |
| Python | 3.14.4 | 只用标准库，无需 pip 安装 |

### 2.1 为什么需要「断言版」llc（关键）

LLVM 的 `-stats` 只在 **assertions 开启**的构建里可用。发行版 `llvm` 包是 release
构建，`llc --help-hidden` 会写 `available with Asserts`，实际执行却什么都不输出。

本机已从 LLVM 21 release 分支本地构建了一个断言版 llc（约 25 分钟，产物 78 MB，
装在 `$HOME` 下，**不需要 sudo**），并在 `config/experiment.json` 里指向它：

```json
"toolchain": { "llc": "/home/asus/llvm-build/bin/llc" }
```

验证：

```bash
python3 run.py --mode doctor     # 应看到 [PASS] llc:stats: -stats
/home/asus/llvm-build/bin/llc --version   # 应为 "Optimized build with assertions"
```

**换一台机器怎么办**：直接跑

```bash
bash scripts/install_assert_llvm.sh --check   # 只看现状，不改动系统
bash scripts/install_assert_llvm.sh           # 构建并安装（约 30 分钟 / 10 GB）
```

脚本会自动读取当前 llc 主版本、clang 同分支源码、只构建 `llc`/`clang`/`llvm-size`，
并用 `-stats` 实测确认成功后才提示你改配置。**无需修改任何项目代码。**

### 2.2 若没有 clang/llc

```bash
sudo apt-get update
sudo apt-get install -y clang llvm llvm-dev lld
```

需要 sudo，属于系统级操作，请自行执行。`doctor` 会按检测到的 OS 打印对应安装建议。

---

## 3. 五条命令

```bash
cd cs323-register-allocation

python3 run.py --mode doctor      # 检查工具链/探测 llc 能力，不产出实验数据
python3 run.py --mode smoke       # 极小端到端（2 case），约 15 秒
python3 run.py --mode full        # 完整矩阵（120 case × 4 分配器），约 56 分钟
python3 run.py --mode ablation    # 寄存器数量消融实验，约 5 分钟
python3 -m unittest discover -s tests -v   # 单元测试（101 个）
```

| 模式 | 产出 | 退出码含义 |
|---|---|---|
| `doctor` | `data/raw/doctor/<时间戳>/doctor.json` | 0=PASS，1=有 FAIL 项 |
| `smoke` | `data/exports/latest/`（小样本） | 0=全部校验通过 |
| `full` | `data/exports/latest/` + `data/exports/runs/<run_id>/` | 0=成功，**2=部分成功**（见 `run_summary.json`） |
| `ablation` | `data/exports/ablation/` | 0=成功 |
| `validate` | 重新校验指定目录：`--mode validate --validate-dir <dir>` | 0=通过，2=有问题 |

`full` 与 `ablation` 互不覆盖：ablation 的 target triple 不同，**绝不并入主矩阵。**

---

## 4. 实验设计

### 4.1 两族 workload

所有 case 暴露同一 C ABI：

```c
#include <stdint.h>
#include <stddef.h>
uint64_t kernel(const uint64_t *input, size_t n);
```

| family | 构造方式 | 压力来源 |
|---|---|---|
| `arithmetic` | K 个独立累加器在循环体内互相折叠（每个折叠一个 seed 派生的伙伴），跨越循环回边保持活跃 | 无分支，纯算术依赖链 |
| `branch` | K 个累加器在数据相关分支的两侧分别更新 | 控制流 + 活跃区间跨越基本块 |

**无 UB 保证**（有单元测试强制校验）：全部使用 `uint64_t`（mod 2⁶⁴ 良定义）、
移位量均为 1..63 的编译期常量、无除法/取模、无未初始化读、数组下标仅在界内、
不使用 `volatile`、kernel 内无任何 I/O。

### 4.2 压力档与 seed

`config/experiment.json → matrix.level_pressure = {low: 4, medium: 12, high: 24}`。

⚠️ 这个数字是**生成器参数 `target_pressure`**（期望同时存活的累加器个数），
**不是**测量值。真实机器级压力由 §5 的 MIR 分析给出。

seed = 1..20。seed 不只改常量，还改变**依赖拓扑**（每个累加器折叠的伙伴由
`sha256(family:seed:index)` 决定），因此 20 个 seed 是结构上独立的重复实验，
而不是同一个 kernel 换魔数。

### 4.3 四分配器

| 分配器 | `-regalloc=` | spill 计数 | 可否与其它直接比较 |
|---|---|---|---|
| `greedy` | `greedy` | `NumSpills` / `NumReloads` / `NumSpillSlots` / `NumSpilledLRs` / `NumRemat` / `NumEvicted` | **可与 basic、pbqp 直接比较** |
| `basic` | `basic` | 同上（同一套 VirtRegMap/InlineSpiller 机制） | **可与 greedy、pbqp 直接比较** |
| `pbqp` | `pbqp` | 同上 | **可与 greedy、basic 直接比较** |
| `fast` | `fast` | `NumStores` / `NumLoads` / `NumCoalesced` | ❌ **仅自身可比** |

`greedy`/`fast` 是 RQ2 的主角；`basic`/`pbqp` 是参照系，用来判断 greedy 是
「在贪心类里不错」还是「绝对意义上不错」——结论是后者不成立，见 §6。

---

## 5. 指标定义（这是最容易出错的部分）

全部定义、算法、来源与已知偏差在
**[docs/metrics_and_limitations.md](docs/metrics_and_limitations.md)**。此处只列要点。

### 5.1 寄存器压力（RQ1）

`measured_pressure` = 对 **pre-RA MIR** 做**后向活跃变量数据流分析**后，
主导寄存器类同时存活的虚拟寄存器峰值。

- **不是** C 变量个数
- **不是** `target_pressure`
- **不是** MIR 虚拟寄存器总数（那是下限，不是峰值）

实现细节：x86 别名类（`gr8/gr16/gr32/gr64` 及其 `_nosp`/`_with_sub_8bit` 变体）
合并为同一压力集；`%446.sub_32bit` 与 `%446` 视为同一虚拟寄存器；
**排除**只由 `MOV64ri/MOV32ri` 定义的常量寄存器（LLVM 会把循环不变量hoist进寄存器，
不排除会把压力虚高约一倍）。两个数字都导出：`measured_pressure`（已排除）
与 `detail.pressure_including_constants`（未排除）。

> 坑：`llc -stop-before=<机器 pass>` 在 LLVM 21 返回的是 **LLVM IR 而非 MIR**。
> 真正可用的是 `-print-before=<pass>` / `-print-after=<pass>`（输出到 stderr）。
> doctor 会探测并记录实际可用的机制。

### 5.2 Spill（RQ1/RQ2）

两个独立来源，**绝不混用**：

| 来源 | 列名 | 语义 |
|---|---|---|
| LLVM 原生统计 | `greedy_num_spills` 等 | InlineSpiller 把寄存器操作数改写成 spill 代码的次数 |
| post-RA MIR（PEI 之前） | `mir_spill_stores/loads/slots` | 分配器自己生成的 `%stack.N` 栈访问条数 |

两者的**实证偏差**（同一批构建上同时测量，见 `validation_report.json →
spill_metric_cross_validation`）：

| 压力档 | 原生 spills | MIR 代理 | 偏差 | 完全一致 |
|---|---|---|---|---|
| low | 0.00 | 0.00 | **+0.00** | **40 / 40** |
| medium | 7.03 | 7.83 | +0.80 | 22 / 40 |
| high | 54.02 | 65.50 | **+11.47** | 12 / 40 |

整体 r = 0.986。**结论：低压力下代理精确，高压力下高估 11.5，
所以主指标必须用原生存数，代理只能作为交叉验证。**

### 5.3 编译成本（RQ2）

| 列名 | 含义 | 用途 |
|---|---|---|
| `llc_wall_ms` | 整个 llc 进程的墙钟时间 | ❌ 不要用于比较分配器：约 85% 是进程启动开销 |
| `llc_process_baseline_ms` | 实测的固定启动成本（本机约 24 ms 中位数） | 扣除基准 |
| `llc_wall_net_ms` | 上面的差值（负数则置空） | 净编译工作量 |
| **`ra_pass_ms`** | **同一构建五次分配器 pass 墙钟时间的中位数**（`llc --time-passes`） | 按组比较分配器时使用 |
| `ra_pass_ms_samples` | 每个构建的原始分配器 pass 计时 | 复核构建中位数 |

`config/experiment.json` 的 `codegen.llc_timing_trials=5` 控制主实验重复次数。
先对每个构建的五次输出取中位数，再对同一工作负载、压力档和分配器的 20 个构建中位数取中位数。
这与报告、`chart_data.json` 和 `validation_report.json` 的比较口径一致。
现有导出从原始样本离线重算。计时输出的分辨率为 0.1 ms，`0.0` 表示低于分辨率。
读数不齐时，构建中位数留空，原始可用读数仍然保留。

### 5.4 代码质量

| 列名 | 含义 | 备注 |
|---|---|---|
| `frame_size_bytes` | 栈帧总字节数（PEI 统计） | **最直观、且与分配器计数语义无关**，四者之间最安全的可比量 |
| `machine_instrs` | 打印的机器指令数 | 指令数代理 |
| `text_section_bytes` | `.text*` 段大小（llvm-size） | 机器码尺寸 |
| `object_file_bytes` | 整个 `.o` 文件 | 含 ELF 头/符号/重定位，小函数下几乎无意义 |

### 5.5 运行时间（RQ3）

- 高精度单调时钟 `CLOCK_MONOTONIC_RAW`（每个 calibration 行的 `clock` 字段自报）
- **附加周期计数**：x86 `rdtsc`。本机 TSC 为 invariant TSC（实测 2.880 GHz、
  200 ms 采样间漂移 0.00%），因此 `cycles_per_call` 可在分配器间直接比较
- 每次 trial 是**独立进程调用**，greedy/fast 顺序按 trial 随机交错，
  `order_index` 记录真实执行顺序
- 校正：harness 先预热，再两轮标定使单样本约 80 ms；进程启动不计入样本
- 正确性：一次**独立的非计时调用**产生 `checksum`，并与**独立构建的 reference 二进制**
  比对。四个分配器的 checksum 完全相同（120/120 case）

---

## 6. 实测结果（20 seed 均值，全部来自真实运行）

### 6.1 压力阶梯（受控变量）

| family | low (target 4) | medium (12) | high (24) |
|---|---|---|---|
| arithmetic | 8.0 ± 0.00 | 16.0 ± 0.00 | 28.0 ± 0.00 |
| branch | 7.5 ± 0.69 | 15.0 ± 0.00 | 27.0 ± 0.00 |

标准差几乎为 0 —— 压力是**受控变量**，不是噪声。比 target 多出的 3~4 个是循环/索引临时值。

### 6.2 四分配器：spill / 栈帧 / RA 时间

| family | level | 指标 | greedy | fast¹ | basic | pbqp |
|---|---|---|---|---|---|---|
| arithmetic | low | spills | 0.0 | 28.6 | 0.0 | 0.0 |
| | | frame B | 48 | **185** | 48 | 48 |
| | | RA ms | 0.2 | 0.1 | 0.1 | 0.4 |
| arithmetic | medium | spills | 3.9 | 53.0 | 8.2 | **3.4** |
| | | frame B | 76 | **308** | 65 | 68 |
| | | RA ms | 1.2 | 0.1 | 0.4 | 1.5 |
| arithmetic | high | spills | 43.3 | 88.5 | 40.2 | **37.6** |
| | | frame B | 230 | **436** | 171 | 172 |
| | | RA ms | 2.1 | 0.1 | 0.4 | 1.8 |
| branch | low | spills | 0.0 | 34.9 | 0.0 | 0.0 |
| | | frame B | 47 | **137** | 48 | 47 |
| | | RA ms | 0.1 | <0.1 | 0.1 | 0.2 |
| branch | medium | spills | 10.2 | 76.5 | 6.0 | **4.7** |
| | | frame B | 90 | **295** | 74 | 74 |
| | | RA ms | 0.7 | 0.1 | 0.2 | 0.75 |
| branch | high | spills | 64.8 | 138.3 | 47.2 | **37.0** |
| | | frame B | 250 | **422** | 177 | 177 |
| | | RA ms | 2.2 | 0.1 | 0.5 | 1.8 |

¹ fast 的计数是 `NumStores`，与前三者的 `NumSpills` **不是同一指标**，仅作参考，绝不参与平均。

RA ms 一列按每组 20 个构建的中位数汇总。低压力的 29 个构建中位数低于 0.1 ms，其中 Fast 有 22 个、Basic 有 7 个。

1. **PBQP 在高压的原生 spill 计数最少**（branch 37.0 vs greedy 64.8），两个工作负载的 RA 时间组中位数都是 1.8 ms。
2. 高压力 Branch 中，Basic 的原生 spill 计数和分配耗时均低于 Greedy。两者的 RA 时间组中位数分别为 0.5 和 2.2 ms。报告同时比较 MIR 栈访问和代码大小。
3. **Fast 的栈帧是其他三者的 1.9–4.1 倍**，这是逐指令驱逐的直接物理代价。

高压力 Branch 的 Greedy/Fast 分配耗时组中位数之比为 22。Fast 的读数在 0.1 ms 分辨率处，因此该比值只能作粗略比较。低压力 Branch 中 Fast 的组中位数低于分辨率，验证报告将该组比值留空。

### 6.3 运行时：哪些差异是真的（95% bootstrap，20 seed）

| family | level | fast/greedy 中位数 | 20 个 seed 中可区分 | 结论 |
|---|---|---|---|---|
| arithmetic | low | 0.976 | 2 / 20 | **噪声** |
| arithmetic | medium | 0.990 | 1 / 20 | **噪声** |
| arithmetic | high | 1.009 | 4 / 20 | **噪声** |
| branch | low | **2.558** | **20 / 20** | **真实，差距大** |
| branch | medium | **1.685** | **20 / 20** | **真实** |
| branch | high | **1.157** | **18 / 20** | **真实** |

**诚实结论**：fast 只在 `branch` 族显著更慢。`arithmetic` 族虽然 fast 的 spill 明显更多，
但运行时差异统计上不可区分 —— 长依赖链是延迟受限的，额外栈流量被掩盖。
这个因果解释目前仍是**假设**，需对照 `cases/arithmetic_*/fast/*_post_ra.mir` 验证后才能写进报告。

### 6.4 RQ3：spill 与运行时间的关联

Pearson r（按分配器分别计算，避免混淆）：
**greedy 0.729 / fast 0.885**（仅对有原生 spill 计数的分配器计算）。

这是**关联而非因果**：活跃值更多的 case 本身工作量也更大。

### 6.5 消融实验：寄存器数量 ↓ → spill ↑（因果验证）

同一份 IR，只改目标（16 个 vs 8 个通用寄存器），greedy 分配器，5 seed：

| level | x86_64 spills | i386 spills | 倍数 | x86_64 栈帧 | i386 栈帧 | x86_64 `.text` | i386 `.text` |
|---|---|---|---|---|---|---|---|
| low | 0.0 | **19.2** | ∞ | 48 B | 54 B | 367 B | 833 B |
| medium | 4.6 | **64.6** | **14.1×** | 78 B | 141 B | 990 B | 2244 B |
| high | 43.0 | **130.8** | **3.0×** | 230 B | 262 B | 2124 B | 4531 B |

这是「寄存器文件缩小 → spill 增加」的**直接因果证据**（不是相关性），
并且顺带说明 32 位代码尺寸约翻倍。

---

## 7. 数据契约（给 B/C）

**完整字段表、类型、单位、缺失值规则：**
**[contracts/schema.md](contracts/schema.md)**（当前 `contract_version = 3`）。

### 7.1 三个主 CSV（`data/exports/latest/`）

| 文件 | 行数 | 粒度 |
|---|---|---|
| `manifest.csv` | 120 | 每个 case 一行（含 IR 哈希、机器级压力） |
| `compile_results.csv` | 480 | 每个 (case, 分配器) 一行（约 72 列） |
| `runtime_results.csv` | 4800 | 每个 trial 一行（含 `cycles_per_call`） |

### 7.2 缺失值规则（务必遵守）

**空字段 = 未知／未测量，永远不等于 0。**

唯一的例外是 `zero_inference_applied = True` 的行：llc 对值为 0 的统计行
**完全不输出**，所以低压力 greedy 没有任何 spill 行。这些零由 llc 必然打印的
witness 计数器（`Number of registers assigned`、`Number of interval joins performed`）
**证明**分配器确实运行过，才判定为已验证的 0。共 40 行属于此类，
每行都带 `zero_inference_reason` 与 `zero_inference_witnesses` 供审计。

### 7.3 现成的聚合数据（省去你自己算）

| 文件 | 内容 |
|---|---|
| `chart_data.json` | 24 个编译序列 × 10 指标 + 480 个运行时序列，每点带 `n`/`sd`/`ci95` |
| `run_summary.json` | 计数、证据等级、四类统计检验、全部失败记录 |
| `validation_report.json` | 完整性检查（含 RA 样本中位数核对）和 3 类分析（见 §7.4） |
| `environment.json` | 工具绝对路径/版本、CPU、flags、进程基线、stats 能力探测原文 |
| `toolchain_probe.json` | llc 能力探测的原始输出 |

### 7.4 `validation_report.json` 中的三类分析

| 键 | 用途 |
|---|---|
| `allocator_cost` | 每组的 RA 耗时中位数、低于 0.1 ms 的构建数、基于组中位数的分配器比值和压力增长 |
| `spill_metric_cross_validation` | 原生统计 vs MIR 代理的逐档偏差（§5.2 的数据来源） |
| `spill_runtime_association` | spill 与运行时间的 Pearson r（分分配器） |

### 7.5 画图时必须遵守的规则

1. **不要把 fast 的 spill 与其它三者放同一坐标轴**，除非在图注里明确写
   「fast 为 `NumStores`，其余为 `NumSpills`，非同一指标」。
   要跨四者比较，请用 `frame_size_bytes` 或 `text_section_bytes`。
2. **每个点都要带离散度**（`sd` 或 95% CI）。`chart_data.json` 已提供。
3. **`runtime_statistics.cases_indistinguishable_from_noise`** 里的 case
   不得描述为「更快」或「更慢」。
4. RA 耗时比较用 `compile_series[组].ra_pass_ms.median`。`llc_wall_net_ms` 另行报告扣除启动基线后的整个编译过程耗时。

### 7.6 推荐的 charts（数据都已就绪）

| 图 | 数据源 | 看点 |
|---|---|---|
| 压力阶梯 vs target | `manifest.csv` | 受控变量验证（sd≈0） |
| spill vs 压力，四分配器分组柱状图 | `chart_data.json → compile_series` | 高压下 basic/pbqp 优于 greedy |
| **分配耗时和代码大小**（`ra_pass_ms` 与 `text_section_bytes`） | `compile_results.csv` 和各组中位数 | 观察分配成本与代码大小的权衡 |
| 栈帧大小 vs 压力 | `frame_size_bytes` | fast 的物理代价 |
| 运行时间 + 95% CI 误差棒 | `runtime_series` | branch 族差异明显，arithmetic 无差异 |
| spill vs 运行时间散点 + r | `spill_runtime_association` | RQ3 |
| 消融：16 vs 8 寄存器 | `data/exports/ablation/ablation_results.csv` | 因果证据 |

---

## 8. 目录结构

```
cs323-register-allocation/          ← 按任务书 §2 要求，代码在本子目录下
  README.md                         ← 本文件
  .gitignore
  run.py                            ← 统一入口：doctor/smoke/full/ablation/unit/validate
  config/experiment.json            ← 固定参数、矩阵、目标、消融配置
  contracts/schema.md               ← 给 B/C 的数据接口（contract v3）
  src/
    generator.py                    ← C kernel 生成（确定性、无 UB）
    toolchain.py                    ← 工具发现/版本解析/进程调用/llc 基线测量
    compile_cases.py                ← C→IR→llc→obj/asm/MIR→链接，含能力探测
    pressure_check.py               ← MIR 解析与活跃变量压力分析
    stats_parser.py                 ← LLVM 统计与 --time-passes 解析、可比性规则、零推断
    bench_harness.c                 ← 计时 harness（独立编译单元，无 LTO，含 rdtsc）
    bench_runner.py                 ← 交错测量、原始样本、bootstrap 统计
    validate_results.py             ← 跨分配器一致性与完整性检查
  tests/                            ← 101 个单元测试
  examples/minimal_kernel.c         ← doctor 用的小样例
  scripts/install_assert_llvm.sh    ← 构建断言版 LLVM 的脚本
  data/
    raw/runs/<run_id>/              ← 完整原始证据（git-ignored，132 MB）
    exports/latest/                 ← 交付数据（已提交）
    exports/runs/<run_id>/          ← 每次运行的不可变快照
    exports/ablation/               ← 消融实验结果
  docs/
    how_to_run.md                   ← 详细操作与排错
    metrics_and_limitations.md      ← 指标定义、来源、已知偏差（B 必读）
```

> **架构说明**：代码在 `cs323-register-allocation/` 子目录而非仓库根目录，
> 这是任务书 §2 的明确要求（「创建以下 A 独占结构」），也便于与 B/C 的
> `research/`、`analysis/`、`report/` 隔离。当前结构符合规范。

---

## 9. 每次运行的原始证据

```
data/raw/runs/<run_id>/cases/<case_id>/
  <case_id>.c                 生成的源码
  <case_id>.ll                四个分配器共用的唯一 IR
  ir.sha256                   IR 哈希
  clang_ir.log
  greedy/  basic/  pbqp/  fast/
      <alloc>.o               目标文件
      <alloc>.s               汇编（供人工审查）
      <alloc>_pre_ra.mir      RA 前 MIR
      <alloc>_post_ra.mir     RA 后、PEI 前 MIR（spill 证据来源）
      stats_<alloc>.txt       LLVM -stats 原始输出
      time_passes_<alloc>_*.txt
      llc_<alloc>.log
      bench                   链接好的可执行文件
  runtime/<alloc>/trialNN_raw.txt   每个 trial 的原始 JSON 输出
  runtime/reference/                参考二进制的 checksum
```

---

## 10. 已知限制（写报告时必须提及）

完整版见 [docs/metrics_and_limitations.md §8](docs/metrics_and_limitations.md)。

| # | 限制 | 影响／缓解 |
|---|---|---|
| 1 | `arithmetic` 族运行时差异在噪声内（52/120 组 CI 含 1.0） | 不能宣称加速；但编译成本差异显著，叙事仍完整 |
| 2 | fast 的 spill 计数与其它三者语义不同 | 已用独立列隔离；跨四者比较请用 `frame_size_bytes` |
| 3 | MIR 代理在高压高估 +11.47 | 主指标用原生存数，代理仅作交叉验证 |
| 4 | fast 的 RA 时间（0.04–0.2 ms）逼近 0.1 ms 计时器分辨率 | 比值有效，绝对值应表述为「处于或低于分辨率」 |
| 5 | 单机测量、未锁频 | 已用 95% bootstrap CI 与噪声判定显式标注；绝对时间不可移植 |
| 6 | `measured_pressure` 未按寄存器宽度加权 | x86 别名已合并；细粒度见 `detail.live_peak_by_class` |
| 7 | 32 位消融改变了 ABI/调用约定，不止寄存器数量 | 这是消融的**已知混杂因素**，结论只能限定在「寄存器文件更小」这一层面 |

---

## 11. 排错

| 现象 | 原因 | 处理 |
|---|---|---|
| `FATAL: clang and/or llc not found` | 未安装或不在 PATH | 见 §2.2，或改 `config.toolchain.*` |
| `FATAL: clang/llc major version mismatch` | 版本混用 | 装同主版本，或分别指向匹配的二进制 |
| `llc:stats` 报 WARN | 用的是发行版 llc | 执行 §2.1 的断言版构建 |
| `text_section_bytes` 为空 | 无 `llvm-size` 也无 GNU `size` | `sudo apt-get install -y llvm` |
| `pressure_verified = false` | 无法导出 MIR | 看 `doctor.json → llc_caps`，其中记录了尝试过的 pass 名 |
| 某 trial `valid=false` | 崩溃/超时/checksum 不符 | 查该行的 `error_log_path` |
| `RESULT: PARTIAL SUCCESS`（退出码 2） | 有 case 失败 | 读 `run_summary.json → failures` 与 `validation.failed_checks` |
| `full` 太慢 | 20 seed × 4 分配器 | 减 `matrix.seeds`（CLI 仍覆盖整个矩阵结构） |

---

## 12. 当前状态

| 项 | 结果 |
|---|---|
| 单元测试 | **103 / 103** 通过 |
| `doctor` | PASS（含 `llc:stats`） |
| `smoke` | PASS（8/8 编译、24/24 trial、0 error 0 warning） |
| `full` | PASS — 120 case / **480/480** 编译 / **4800/4800** 有效 trial / **480/480** 原生统计 / 0 error 0 warning |
| `ablation` | PASS — 30 行，全部有统计，同一 IR |
| 完整性检查 | **13 / 13** 通过 |
| Git | **未提交**，全部改动在工作区，待 A 审核后 commit |

### 交付物位置

| 内容 | 位置 | 是否入库 |
|---|---|---|
| 最新一次导出（便捷镜像） | `data/exports/latest/`（9 个文件，3.9 MB） | ✅ 是 |
| **该次实验的不可变快照** | `data/exports/runs/full_20261123T175725/`（**9 个文件**：3 个 CSV + 6 个元数据） | ✅ 是 |
| 消融实验 | `data/exports/ablation/` + `data/exports/runs/ablation_20261123T190347/` | ✅ 是 |
| **原始证据压缩包** | `data/exports/releases/full_20261123T175725_raw_evidence.zip`（**28 MB，15623 个文件**） | ✅ 是 |
| 原始证据目录树 | `data/raw/runs/<run_id>/`（约 132 MB 未压缩） | ❌ git-ignored |

**关于原始证据**：`data/raw/` 因体积被 git-ignore，但**压缩包已生成并入库**，
包含了检查 spill 指令所需的全部文件：每个 kernel 的 `.c`、共享 `.ll`、
RA 前/后 MIR、`.s` 汇编、LLVM `-stats` 原始输出、每次 runtime trial 的原始 JSON。

```
data/exports/releases/full_20261123T175725_raw_evidence.zip   28 MB
  sha256: 2386e6040dea69aad1a61045262ac54959fd7810b65256fc3ddbd9885ea7b5d3
  └─ full_20261123T175725/
       MANIFEST.txt        每个文件的 SHA-256 与字节数
       MANIFEST.sha256     可直接 `sha256sum -c MANIFEST.sha256` 校验
       raw/                data/raw/runs/<run_id>/ 的完整树
       exports/            该次实验的 9 个导出文件（快照）
```

重新生成（例如换了 run 之后）：

```bash
bash scripts/package_raw_evidence.sh --list                    # 看有哪些 run
bash scripts/package_raw_evidence.sh full_20261123T175725      # 打包指定 run
```

脚本会自动生成逐文件 SHA-256 清单、校验 zip 完整性，并输出发布命令建议。
**不需要安装 `zip`/`unzip`**（改用 Python 标准库，避免系统级改动）。

### 发布到 GitHub Release 的建议（可选）

28 MB 完全可以直接提交进仓库，但更规范的做法是挂 Release：

```bash
gh release create v1.0 \
  data/exports/releases/full_20261123T175725_raw_evidence.zip \
  data/exports/releases/full_20261123T175725_raw_evidence.zip.sha256 \
  --notes 'Raw MIR / assembly / LLVM stats evidence for run full_20261123T175725'
```

然后在报告里引用下载链接即可。若不想用 Release，直接把 zip 提交进仓库也没问题。
