# LLVM 寄存器分配实验（CS323 编译原理 Research Report）

在 **同一份 LLVM IR** 下比较 LLVM 21.1.8 的四个寄存器分配器
（`greedy` / `fast` / `basic` / `pbqp`），测量机器级寄存器压力、溢出行为、
代码尺寸、分配耗时与运行时间，并给出可复现的数据导出与图表脚本。


---

## 1. 仓库结构与阅读顺序

| 路径 | 内容 | 说明 |
|---|---|---|
| [cs323-register-allocation/](cs323-register-allocation/) | 实验平台（生成器、编译流水线、测量、导出） | 代码入口 [run.py](cs323-register-allocation/run.py) |
| [cs323-register-allocation/contracts/schema.md](cs323-register-allocation/contracts/schema.md) | CSV 字段契约：类型、单位、缺失值规则 | 读数据前必看 |
| [cs323-register-allocation/docs/metrics_and_limitations.md](cs323-register-allocation/docs/metrics_and_limitations.md) | 每个指标的来源、算法与已知偏差 | 写报告前必看 |
| [cs323-register-allocation/docs/how_to_run.md](cs323-register-allocation/docs/how_to_run.md) | 环境安装、命令、排错 | 复现前必看 |
| [research/](research/) | 文献矩阵、相关工作、实验设计 | 中文内部文档 |
| [report/](report/) | LaTeX 论文、绘图脚本、图与数值摘要 | 见 [report/README.md](report/README.md) |

核心数据在 [cs323-register-allocation/data/exports/](cs323-register-allocation/data/exports/)：

```
data/exports/latest/                 最新一次导出的镜像
data/exports/runs/<run_id>/          每次运行的不可变快照（引用数据时用这里）
data/exports/ablation/               寄存器文件消融实验（独立，不与主矩阵合并）
```

---

## 2. 实验规模

| 项目 | 规模 |
|---|---|
| 工作负载族 | 2（`arithmetic`、`branch`） |
| 压力档 | 3（`low` / `medium` / `high`） |
| 每个组合的 seed | 20（改变常量**与依赖拓扑**，不是同一 kernel 换魔数） |
| 用例 | **120** |
| 编译配置（用例 × 分配器） | **480** |
| 运行时间样本（每配置 10 次独立进程） | **4800** |
| 消融实验 | 30 行（1 family × 3 档 × 5 seed × 2 目标） |

主实验 run：`full_20261123T175725`（2026-11-23，耗时 3368 s）；
消融 run：`ablation_20261123T190347`。

---

## 3. 实验设计要点

所有用例暴露同一个 C ABI，由 `clang -O2` 生成**唯一一份** `.ll`，四个分配器
共用，SHA-256 逐用例校验：

```c
#include <stdint.h>
#include <stddef.h>
uint64_t kernel(const uint64_t *input, size_t n);
```

* `arithmetic`：K 个累加器在直线型循环体内互相折叠，跨回边保持活跃。
* `branch`：K 个累加器在输入相关分支两侧更新，活跃区间跨越基本块。
* 生成参数 `level_pressure = {low: 4, medium: 12, high: 24}` 是**累加器个数**，
  不是测得的压力。真实压力由 pre-RA MIR 的反向活跃性数据流分析给出。
* 全部使用 `uint64_t`（mod 2⁶⁴ 无 UB）、常量移位、无除法、无数组越界、
  无 `volatile`、kernel 内无 I/O；`-fno-vectorize -fno-slp-vectorize
  -fno-unroll-loops` 防止循环被改写。
* 固定 `-mtriple=x86_64-pc-linux-gnu -mcpu=x86-64`，`llc -O=2`，无 LTO。

---

## 4. 指标定义（摘要）

完整定义见 [docs/metrics_and_limitations.md](cs323-register-allocation/docs/metrics_and_limitations.md)。

| 指标 | 来源 | 含义 |
|---|---|---|
| `measured_pressure` | pre-RA MIR 反向活跃性 | 主寄存器类同时存活的虚拟寄存器峰值（已剔除 `MOV64ri` 常量寄存器） |
| `greedy/basic/pbqp_num_spills` | LLVM `-stats` | InlineSpiller 改写的溢出操作数（三者可互比） |
| `fast_num_stores/loads` | LLVM `-stats` | Fast 逐指令驱逐的存储/恢复（**语义不同，不可与上者同轴**） |
| `mir_spill_stores/loads/slots` | post-RA、PEI 前 MIR | 分配器自己生成的 `%stack.N` 栈访问条数（四分配器结构上可比） |
| `frame_size_bytes` | PEI 统计 | 栈帧总字节（跨分配器最安全的可比重） |
| `text_section_bytes` | `llvm-size` | `.text` 段大小（代码尺寸主指标） |
| `ra_pass_ms` | `llc --time-passes` | 分配 pass 墙钟时间，每次构建 5 次取中位数，组内再取 20 个构建中位数 |
| `ns_per_call` / `cycles_per_call` | `CLOCK_MONOTONIC_RAW` / `rdtsc` | 每次调用耗时；进程启动与预热不计入 |

**缺失值约定**：CSV 空字段表示「未知/未测」，永不等于 0。llc 对值为 0 的
统计行完全不输出，因此低压力下无溢出行由见证计数器
（`NumIntervalJoins`、`NumRegistersAssigned`）反推为「已验证的 0」，
共 120 行带 `zero_inference_applied=True` 与对应理由。

---

## 5. 主要结果

以下数值全部取自 `data/exports/runs/full_20261123T175725/`，按组中位数汇总
（每组 20 个 seed）。

### 5.1 压力阶梯（操控检查）

| family | low | medium | high |
|---|---|---|---|
| arithmetic | 8.0 ± 0.00 | 16.0 ± 0.00 | 28.0 ± 0.00 |
| branch | 7.55 ± 0.69 | 15.0 ± 0.00 | 27.0 ± 0.00 |

标准差接近 0：压力是受控变量。比 `target_pressure` 多出的 3–4 个是循环/索引临时值。

### 5.2 溢出与代码尺寸

| family | 档 | 指标 | greedy | fast | basic | pbqp |
|---|---|---|---|---|---|---|
| arithmetic | low | 原生 spill¹ | 0 | 29 | 0 | 0 |
| | | 栈帧 B | 48 | 192 | 48 | 48 |
| | | `.text` B | 367 | 670 | 396 | 386 |
| arithmetic | medium | 原生 spill¹ | 4 | 53 | 8 | 4 |
| | | 栈帧 B | 72 | 312 | 64 | 72 |
| | | `.text` B | 990 | 1411 | 1178 | 1083 |
| arithmetic | high | 原生 spill¹ | 43 | 88.5 | 40 | 37 |
| | | 栈帧 B | 232 | 440 | 168 | 168 |
| | | `.text` B | 2114 | 2490 | 2516 | 2376 |
| branch | low | 原生 spill¹ | 0 | 35 | 0 | 0 |
| | | 栈帧 B | 48 | 136 | 48 | 48 |
| | | `.text` B | 409 | 777 | 418 | 412 |
| branch | medium | 原生 spill¹ | 10 | 76 | 5.5 | 4 |
| | | 栈帧 B | 88 | 292 | 72 | 72 |
| | | `.text` B | 1069 | 1656 | 1184 | 1096 |
| branch | high | 原生 spill¹ | 65 | 138 | 47 | 37 |
| | | 栈帧 B | 248 | 424 | 176 | 176 |
| | | `.text` B | 2311 | 3043 | 2654 | 2396 |

¹ fast 为 `NumStores`，其余为 `NumSpills`；不同事件定义，不参与同一平均。

### 5.3 分配 pass 耗时（`ra_pass_ms` 组中位数）

| family | low | medium | high |
|---|---|---|---|
| greedy | 0.2 / 0.1 | 1.2 / 0.7 | 2.1 / 2.2 |
| fast | 0.1 / 0.0 | 0.1 / 0.1 | 0.1 / 0.1 |
| basic | 0.1 / 0.1 | 0.4 / 0.2 | 0.4 / 0.5 |
| pbqp | 0.4 / 0.2 | 1.5 / 0.75 | 1.8 / 1.8 |

（每格为 arithmetic / branch）。计时分辨率 0.1 ms；480 个构建中有 29 个组中位数
低于分辨率（fast 22、basic 7），这些读数只能表述为「处于或低于 0.1 ms」。

### 5.4 运行时间：fast / greedy 配对比值

| family | 档 | 比值中位数 | 20 个 seed 中可区分 | 结论 |
|---|---|---|---|---|
| arithmetic | low | 0.976 | 2 / 20 | 与 1 不可区分 |
| arithmetic | medium | 0.990 | 1 / 20 | 与 1 不可区分 |
| arithmetic | high | 1.009 | 4 / 20 | 与 1 不可区分 |
| branch | low | **2.558** | **20 / 20** | 真实差异 |
| branch | medium | **1.685** | **20 / 20** | 真实差异 |
| branch | high | **1.157** | **18 / 20** | 真实差异 |

120 个用例中有 55 个的 95% bootstrap 区间包含 1.0
（`run_summary.json → runtime_statistics.cases_indistinguishable_from_noise`），
这些用例不能表述为「更快」或「更慢」。

`arithmetic` 族 fast 的溢出明显更多但运行时间无差异。**这是待验证的假设**
（长依赖链受延迟限制），需对照 `fast/*_post_ra.mir` 才能写成机制解释。

### 5.5 溢出与运行时间的关联（RQ3）

按分配器分别计算 Pearson r：greedy 0.729、fast 0.885（n = 120 组）。
这是关联而非因果：活跃值更多的用例本身工作量也更大。

### 5.6 寄存器文件消融（16 vs 8 个通用寄存器，greedy，5 seed）

| 档 | x86_64 spill | i386 spill | x86_64 栈帧 | i386 栈帧 | x86_64 `.text` | i386 `.text` |
|---|---|---|---|---|---|---|
| low | 0.0 | 19.2 | 48 B | 54 B | 367 B | 833 B |
| medium | 4.6 | 64.6 | 78 B | 141 B | 990 B | 2244 B |
| high | 43.0 | 130.8 | 230 B | 262 B | 2124 B | 4531 B |

**已知混杂因素**：i386 目标同时改变 ABI、调用约定与指针宽度，因此结论只能
表述为「更小的寄存器文件（32 位目标）溢出更多」，不能当作纯粹寄存器数量的
因果实验。

---

## 6. 复现

```bash
cd cs323-register-allocation

python3 run.py --mode doctor      # 检查工具链与 llc 能力，不产出实验数据
python3 run.py --mode smoke       # 端到端小样本（2 case × 4 分配器），约 15 秒
python3 run.py --mode full        # 主矩阵 120 × 4，约 56 分钟
python3 run.py --mode ablation    # 消融实验，约 5 分钟
python3 run.py --mode validate --validate-dir data/exports/latest
python3 -m unittest discover -s tests -v
```

环境要求：Linux x86_64（Windows 下用 WSL2）。`clang` 与 `llc` **主版本必须
一致**，`doctor` 会强制校验。`llc -stats` 仅在启用断言（`LLVM_ENABLE_ASSERTIONS`）
的构建中可用，发行版二进制不会输出任何统计；本机使用自建的断言版：
`/home/asus/llvm-build/bin/llc`（记录于 `config/experiment.json`）。
换机器时执行 `bash scripts/install_assert_llvm.sh` 重建，或接受原生 spill
列留空（post-RA MIR 代理仍然可用）。

记录本次运行的环境：

| 项 | 值 |
|---|---|
| 系统 | WSL2，Ubuntu 26.04.1，kernel 6.18.58.1-microsoft-standard-WSL2 |
| CPU | Intel Core Ultra 7 255HX（Arrow Lake），20 逻辑核 |
| clang | `/usr/bin/clang`，Ubuntu clang 21.1.8（release） |
| llc | `/home/asus/llvm-build/bin/llc`，LLVM 21.1.8（assertions） |
| llvm-size | `/usr/bin/llvm-size`，21.1.8 |
| Python | 3.14.4（仅标准库） |

---

## 7. 数据与图表

| 文件 | 内容 |
|---|---|
| `manifest.csv` | 120 行，每用例一行（IR 哈希、机器级压力） |
| `compile_results.csv` | 480 行，每（用例, 分配器）一行 |
| `runtime_results.csv` | 4800 行，每 trial 一行 |
| `chart_data.json` | 预聚合序列，每点带 `n` / `sd` / `ci95` |
| `run_summary.json` | 计数、证据等级、统计检验、失败记录 |
| `validation_report.json` | 完整性与一致性检查，及三类分析 |
| `environment.json` | 工具路径/版本、CPU、flags、进程启动基线 |

论文图表由 [report/analyze.py](report/analyze.py) 从
`data/exports/runs/full_20261123T175725/` 的三个 CSV 重新生成：

```bash
cd report
python analyze.py     # 需要 numpy、matplotlib、reportlab、svglib
```

**画图约束**

1. `fast` 的 `NumStores/NumLoads` 不得与非 fast 的 `NumSpills/NumReloads`
   放在同一坐标轴；跨四者比较请用 `frame_size_bytes` 或 `text_section_bytes`。
2. 每个点都要带离散度（`sd` 或 95% CI）。
3. `cases_indistinguishable_from_noise` 中的用例不得描述为更快/更慢。
4. 比较分配耗时用 `ra_pass_ms` 的组中位数，并标注 0.1 ms 分辨率。
5. 消融数据不与主矩阵合并。

原始证据（每个用例的 `.c`、共享 `.ll`、pre/post-RA MIR、`.s`、`-stats` 原始
输出、每次 trial 的 JSON）约 132 MB，未入库；`scripts/package_raw_evidence.sh`
可将其打包为带逐文件 SHA-256 清单的 zip，挂到 Release：

```bash
bash scripts/package_raw_evidence.sh --list
bash scripts/package_raw_evidence.sh full_20261123T175725
```

---

## 8. 已知限制

| # | 限制 | 影响 |
|---|---|---|
| 1 | `arithmetic` 族运行时间差异在噪声内（55/120 组 CI 含 1.0） | 不能宣称加速；编译成本差异仍显著 |
| 2 | fast 的溢出计数与其余三者语义不同 | 已用独立列隔离；跨四者比较用栈帧/代码尺寸 |
| 3 | post-RA MIR 代理在高压高估 11.47（低 0.00 / 中 0.80，r = 0.986） | 主指标用原生计数，代理仅作交叉验证 |
| 4 | fast 的分配耗时（0.04–0.2 ms）逼近 0.1 ms 分辨率 | 比值只能作粗略比较 |
| 5 | 单机测量、未锁频 | 绝对时间不可移植；已用 bootstrap CI 标注噪声 |
| 6 | `measured_pressure` 未按寄存器宽度加权 | x86 别名已合并；细粒度见 `detail.live_peak_by_class` |
| 7 | 32 位消融混杂 ABI/指针宽度 | 结论限定在「寄存器文件更小」层面 |
| 8 | PBQP 无 post-RA MIR 证据（120 行 `mir_spill_verified=false`） | PBQP 只用原生计数；低压力零值经见证计数器推断 |
| 9 | 结果为单一 LLVM 版本、单一 x86-64 目标、合成 kernel | 不可直接推广到真实大型程序 |

---

## 9. 许可与致谢

第三方字体 Source Sans 3 遵循 SIL Open Font License，见
[report/assets/source-sans/OFL.txt](report/assets/source-sans/OFL.txt)。
报告使用 ACM `acmart` 模板，参考文献格式为
[report/ACM-Reference-Format-Sequential.bst](report/ACM-Reference-Format-Sequential.bst)。