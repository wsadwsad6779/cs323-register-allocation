# 文献矩阵：LLVM 寄存器分配、寄存器压力与溢出

**项目题目：** 寄存器压力如何影响 LLVM 的溢出行为与代码质量？  
**负责成员：** B——文献调研与实验设计  
**证据截止日期：** 2026 年 11 月 23 日  
**用途：** CS323 Research Report 的精选文献清单与阅读指南。

---

## 1. 文献范围与筛选策略

本报告需要的是一组紧密围绕研究问题的文献，而不是大量关联较弱的编译器论文。所选资料覆盖四个层次：

1. **问题建模：** 活跃性、干涉、有限的物理寄存器和溢出（Spilling）。
2. **算法权衡：** 图着色、乐观着色、重新物化（Rematerialization）和线性扫描。
3. **溢出代码质量：** 为什么静态溢出事件数量不等于动态执行成本。
4. **LLVM 实现与评估：** 本项目使用的四种分配器，以及已有的 LLVM 分配器实证比较。

建议文献组合为：**6 篇同行评审研究论文、1 篇 LLVM 官方工程文章、3 份权威 LLVM 技术资料**。先阅读核心论文；其余资料用于补强特定论点，不一定都需要通读全文。

### 证据标签

- **元数据已核实：** 标题、作者、出版物/会议、年份、页码和 DOI 已对照出版社、机构知识库或可靠书目记录核查。
- **基于摘要的理解：** 以下概述依据可访问的摘要或书目信息，并非对全文的完整复述。不要将超出可访问来源支持范围的细节归因于论文。
- **技术资料：** LLVM 官方文档或 LLVM 项目工程文章。它们适合核实实现事实，但不属于同行评审研究论文。

---

## 2. 核心研究论文

### [1] Chaitin 等（1981）——《通过图着色进行寄存器分配》

**优先级：** 核心——理论基础  
**引用信息：** Gregory J. Chaitin, Marc A. Auslander, Ashok K. Chandra, John Cocke, Martin E. Hopkins, and Peter W. Markstein. “Register Allocation via Coloring.” *Computer Languages*, 6(1), 47–57, 1981.  
**DOI：** [10.1016/0096-0551(81)90048-5](https://doi.org/10.1016/0096-0551(81)90048-5)  
**来源：** [出版社记录](https://www.sciencedirect.com/science/article/pii/0096055181900485) · [可访问 PDF](https://web.cs.ucla.edu/~harryxu/courses/142b/spring18/resource/register_allocation_via_coloring.pdf)

**研究问题与方法。** 论文将寄存器分配形式化为图着色问题。节点表示可能存放在寄存器中的值/名称；若两个值发生干涉，即它们同时处于活跃状态、不能共享同一个物理寄存器，则在对应节点之间连边。当干涉图无法使用现有寄存器数量完成着色时，编译器需要引入溢出代码，将部分值暂时放到内存中。

**与本项目的关系。** 这是项目研究逻辑的概念基础：活跃区间重叠会产生干涉；有限的寄存器文件限制分配；压力无法通过寄存器满足时，可能需要在寄存器与内存之间搬移值。

**建议阅读：** 寄存器分配概述、图着色建模、干涉与活跃性的定义、溢出代码讨论。

**在报告中的用途：** 说明为什么同时活跃值的数量可以作为寄存器分配难度的一个有意义指标。需要指出，峰值活跃值数量是有用的压力指标，但并不等同于完整的干涉图结构，也不等于溢出数量。

**注意：** 不要声称本项目测得的 MIR 峰值活跃性在数学上等价于干涉图的色数。它是机器级压力指标，不是完整的图着色复杂度度量。

---

### [2] Briggs、Cooper 与 Torczon（1994）——《图着色寄存器分配的改进》

**优先级：** 核心——溢出决策与重新物化  
**引用信息：** Preston Briggs, Keith D. Cooper, and Linda Torczon. “Improvements to Graph Coloring Register Allocation.” *ACM Transactions on Programming Languages and Systems*, 16(3), 428–455, 1994.  
**DOI：** [10.1145/177492.177575](https://doi.org/10.1145/177492.177575)  
**来源：** [DBLP 记录](https://dblp.org/rec/journals/toplas/BriggsCT94.html) · [书目信息与摘要](https://pldb.kirancodes.me/p/journals/toplas/BriggsCT94)

**研究问题与方法。** 论文对 Chaitin 风格的图着色分配器提出两项改进：乐观着色（Optimistic Coloring）和更广泛的重新物化（Rematerialization）处理。乐观着色将是否溢出的决定推迟到着色过程后期；重新物化则允许通过重新计算廉价值，替代部分内存写入和重新加载。

**与本项目的关系。** 单独一个 Spill 计数器无法完整描述分配器的所有决策。重新物化可能通过重新计算值避免内存溢出；活跃区间分割也会改变某个值必须一直留在寄存器中的区间。因此，压力、溢出操作、重新加载、栈空间占用和运行时间不一定同步变化。

**建议阅读：** 引言、乐观着色、重新物化，以及减少溢出代码的实验讨论。

**在报告中的用途：** 说明为什么需要使用多个结果指标，而不能把单一 Spill 计数器当作代码质量的完整定义。

---

### [3] Traub、Holloway 与 Smith（1998）——《线性扫描寄存器分配的质量与速度》

**优先级：** 核心——编译时间与代码质量的权衡  
**引用信息：** Omri Traub, Glenn Holloway, and Michael D. Smith. “Quality and Speed in Linear-Scan Register Allocation.” In *Proceedings of the ACM SIGPLAN 1998 Conference on Programming Language Design and Implementation (PLDI ’98)*, 142–151, 1998.  
**DOI：** [10.1145/277650.277714](https://doi.org/10.1145/277650.277714)  
**来源：** [ACM 记录](https://doi.org/10.1145/277650.277714) · [哈佛大学知识库记录](https://dash.harvard.edu/entities/publication/73120378-f7ff-6bd4-e053-0100007fdf3b)

**研究问题与方法。** 论文比较线性扫描分配方法与图着色分配方法，重点讨论编译速度和生成代码质量之间的关系。摘要及知识库记录指出，线性扫描可以显著缩短编译时间；通过适当改进，也可以在保留线性扫描特点的同时改善代码质量。

**与本项目的关系。** 该研究为分析分配器之间的权衡提供经典依据。本项目同时测量分配器 Pass 耗时、溢出相关行为和生成代码指标，因此可以用它支持同时评估编译成本和输出质量的动机。

**建议阅读：** 引言、算法描述、实验方法和结论。

**注意：** 不要把 LLVM 的 `fast` 分配器描述成经典的 Poletto–Sarkar 线性扫描算法。LLVM 文档将 `fast` 描述为基本块级别的分配器。本文用于介绍快速分配的一般权衡，而不是作为 LLVM `fast` 的直接实现说明。

---

### [4] Poletto 与 Sarkar（1999）——《线性扫描寄存器分配》

**优先级：** 核心——算法背景  
**引用信息：** Massimiliano Poletto and Vivek Sarkar. “Linear Scan Register Allocation.” *ACM Transactions on Programming Languages and Systems*, 21(5), 895–913, 1999.  
**DOI：** [10.1145/330249.330250](https://doi.org/10.1145/330249.330250)  
**来源：** [论文 PDF](https://condor.depaul.edu/dmumaugh/readings/handouts/CSC548/toplas99.pdf) · [DBLP 记录](https://dblp.org/rec/journals/toplas/PolettoS99.html)

**研究问题与方法。** 论文提出一种全局寄存器分配算法：按照线性顺序扫描活跃区间，而不是构建并着色完整的干涉图。其动机包括对编译时间敏感的环境，例如动态编译和即时编译（JIT）。

**与本项目的关系。** 该论文解释了快速分配的历史动机，并为理解快速分配策略与更复杂分配策略之间的差异提供概念参照。

**建议阅读：** 引言、活跃区间表示、Active List 算法、溢出决策和实验比较。

**注意：** 不要把 LLVM `fast` 直接称为“Poletto–Sarkar 线性扫描分配器”。LLVM Code Generator 文档将 LLVM `fast` 单独描述为基本块级别的分配器。

---

### [5] Olesen（2011）——《LLVM 3.0 中的贪心寄存器分配》

**优先级：** 核心——LLVM Greedy 机制  
**引用信息：** Jakob Stoklund Olesen. “Greedy Register Allocation in LLVM 3.0.” *The LLVM Project Blog*, 2011 年 9 月 18 日。  
**类型：** LLVM 官方工程文章，不是同行评审论文。  
**来源：** [LLVM 项目博客](https://blog.llvm.org/2011/09/greedy-register-allocation-in-llvm-30.html)

**技术贡献。** 文章解释 LLVM 转向 Greedy 分配器的设计背景，并介绍 Spill Weight、Eviction 和全局活跃区间分割（Global Live-Range Splitting）。文章说明，分割较长的活跃区间可以让重要代码区域继续使用寄存器，同时允许较不重要的区间部分溢出。

**与本项目的关系。** 该文为解释 Greedy 为什么可能以不同方式响应压力增加提供了具体机制。它尤其有助于理解分配器 Pass 时间、Spill 计数，以及驱逐/分割操作可能带来的开销。

**建议阅读：** “Lessons learned from linear scan”“Basic allocator”“Greedy allocator”几个部分。

**注意：** 文章描述的是 LLVM 3.0 引入的设计。它适合解释设计动机；本项目对 LLVM 21.1.8 实现的具体陈述，仍须对照实际使用版本的源码和构建核实。

---

### [6] Braun 与 Hack（2009）——《SSA 形式程序的寄存器溢出与活跃区间分割》

**优先级：** 核心——溢出代码质量与动态成本  
**引用信息：** Matthias Braun and Sebastian Hack. “Register Spilling and Live-Range Splitting for SSA-Form Programs.” In *Proceedings of the 18th International Conference on Compiler Construction (CC 2009)*, Lecture Notes in Computer Science, 174–189, 2009.  
**DOI：** [10.1007/978-3-642-00722-4_13](https://doi.org/10.1007/978-3-642-00722-4_13)  
**来源：** [KIT 机构知识库](https://publikationen.bibliothek.kit.edu/1000017591) · [作者论文页面](https://pp.ipd.kit.edu/publication.php?id=braun09cc)

**研究问题与方法。** 论文研究 SSA 形式程序中的溢出代码插入和活跃区间分割。其评估会统计实际执行的溢出指令，而不只依赖静态指令数量。

**与本项目的关系。** 这直接说明本项目的一个重要局限：静态 Spill/Store 指令数量不能揭示这些指令在运行时执行了多少次。循环内部的一条 Spill 指令可能比很少执行的基本块中的一条 Spill 指令带来更大的运行时间成本。

**建议阅读：** 引言、溢出算法、活跃区间分割、实验设置和动态溢出指令评估。

**在报告中的用途：** 说明为什么必须单独测量 Runtime，以及为什么不能把静态 Spill 计数直接当作运行时间开销。

---

### [7] Xavier 等（2012）——《LLVM 寄存器分配器的详细分析》

**优先级：** 核心——最接近的既有实证研究  
**引用信息：** Tiago Cariolano de Souza Xavier, George Souza Oliveira, Ewerton Daniel de Lima, and Anderson Faustino da Silva. “A Detailed Analysis of the LLVM's Register Allocators.” In *2012 31st International Conference of the Chilean Computer Science Society (SCCC)*, 190–198, 2012.  
**DOI：** [10.1109/SCCC.2012.29](https://doi.org/10.1109/SCCC.2012.29)  
**来源：** [IEEE 记录](https://ieeexplore.ieee.org/abstract/document/6694089) · [书目记录与摘要](https://www.scilit.com/publications/dc5ae4c473d445f6a1412cc34b0a9b30)

**研究问题与方法。** 可访问的摘要确认，论文评估了 LLVM 的 Fast、Basic、Greedy 和 PBQP 四种寄存器分配器，并测量 Runtime、Compile Time、Spill 数量和硬件性能计数器。摘要报告：在该研究的测试条件下，Greedy 的 Runtime 和 Spill 表现较好，而 Basic 和 Fast 在 Compile Time 方面更有优势。

**与本项目的关系。** 这是最接近本项目的既有研究，因为它已经比较了相同的四种 LLVM 分配器，并使用了若干重合的结果指标。它意味着：单纯比较四种分配器，或测量它们总体运行时间和编译时间，并不能构成本项目独立的创新点。

**正式提交前必须核对全文：** 确认其 LLVM 版本、目标架构、Benchmark 套件、压力控制方法、Spill 计数定义和统计流程。可访问摘要并未说明作者是否系统控制了机器级寄存器压力。在未读全文之前，不得声称早期研究没有控制压力。

**本项目可辩护的定位：** 在两个有意构造的工作负载族中，设置受控的 Low/Medium/High 压力梯度，以机器级分配前活跃性进行验证，并联合报告溢出相关指标、代码大小、Runtime 和分配器 Pass 耗时。这是一项范围明确的实证刻画，而不是提出新的寄存器分配算法。

---

## 3. 权威 LLVM 技术资料

### [8] LLVM Code Generator 官方文档

**类型：** LLVM 官方文档。  
**来源：** [The LLVM Target-Independent Code Generator](https://llvm.org/docs/CodeGenerator.html)

文档对内置分配器的描述如下：

- **Fast：** 基本块级别的分配器，尝试让值保留在寄存器中并复用寄存器。
- **Basic：** 按启发式顺序增量处理活跃区间；可作为框架、调试/问题定位模式或性能基线，而不是生产级优化分配器。
- **Greedy：** LLVM 默认的优化分配器，基于 Basic 框架，并加入全局活跃区间分割。
- **PBQP：** 基于 PBQP 的分配器，将寄存器分配构造成并求解分区布尔二次规划问题。

**用途：** 为四种分配器的概述提供权威术语。仍应根据实验实际使用的 LLVM 21.1.8 构建和源码核对细节。不要把 Fast 等同于经典 Linear Scan。

### [9] LLVM `llc` 命令指南

**类型：** LLVM 官方命令文档。  
**来源：** [llc — LLVM static compiler](https://llvm.org/docs/CommandGuide/llc.html)

该命令指南记录了 `-regalloc` 分配器选择选项，以及 `-stats`、`--time-passes`、目标 triple/CPU 选择和目标文件输出等选项。

**用途：** 描述可复现的编译接口，以及如何请求分配器统计和 Pass 计时。具体选项是否在本次构建中生效，仍以项目的 `toolchain_probe.json` 和实际运行日志为证据。

### [10] LLVM Machine IR（MIR）格式参考

**类型：** LLVM 官方技术文档。  
**来源：** [Machine IR (MIR) Format Reference Manual](https://llvm.org/docs/MIRLangRef.html)

**用途：** 支持将 MIR 描述为 LLVM 的机器级中间表示，并说明为什么分配前 MIR 适合观察虚拟寄存器操作数和机器基本块。本项目压力指标的具体操作定义由 `src/pressure_check.py` 实现，应引用该实现作为本项目指标的操作性定义。

---

## 4. 文献综合矩阵

| 主题 | 关键来源 | 报告应提取的内容 |
|---|---|---|
| 活跃性与干涉 | Chaitin 等（1981） | 同时活跃的值会产生干涉，并竞争有限的物理寄存器。 |
| 溢出启发式与重新计算 | Briggs 等（1994） | 溢出决策可以改进；重新物化会改变压力与内存流量之间的关系。 |
| 编译时间与代码质量权衡 | Traub 等（1998）；Poletto 与 Sarkar（1999） | 更快的分配过程可能以不同的溢出行为和生成代码质量为代价。 |
| LLVM Greedy 设计 | Olesen（2011）；LLVM Code Generator 文档 | Greedy 使用全局活跃区间分割；必须准确描述分配器机制。 |
| 静态与动态溢出成本 | Braun 与 Hack（2009） | 静态 Spill 数量不等于实际执行的溢出指令数量或 Runtime 成本。 |
| LLVM 直接比较 | Xavier 等（2012） | 已有四种 LLVM 分配器的比较研究；本项目需要更具体的受控压力切入点。 |

---

## 5. 推荐阅读顺序

对于时间紧张的课程项目，建议按以下顺序阅读：

1. **Xavier 等（2012），尽可能阅读全文：** 明确已有研究究竟比较了什么。
2. **LLVM Code Generator 文档：** 掌握四种分配器的正确名称和定位。
3. **Olesen（2011）：** 理解 Greedy 的驱逐和活跃区间分割机制。
4. **Chaitin 等（1981）：** 理解干涉，以及溢出发生的理论原因。
5. **Braun 与 Hack（2009）：** 理解为什么静态 Spill 数量不足以代表 Runtime 成本。
6. **Briggs 等（1994）：** 补充重新物化和溢出启发式背景。
7. **Traub 等（1998）及 Poletto 与 Sarkar（1999）：** 支持速度与代码质量权衡的讨论。

在核对 Xavier 等人的全文之前，不建议继续花大量时间搜索更多论文。如果全文显示其研究设计与本项目的受控压力实验高度重合，就需要进一步收窄本报告的定位。

---

## 6. 对研究空白表述的约束

现有文献支持寄存器分配、活跃区间干涉、溢出代码放置，以及编译时间/代码质量权衡的重要性。文献也确认，已有研究比较过本项目使用的四种 LLVM 分配器。

目前证据**不足以支持**以下说法：

- “此前没有研究过寄存器压力与 LLVM 溢出之间的关系。”
- “这是第一次比较 LLVM Greedy、Fast、Basic 和 PBQP。”
- “2012 年的研究没有控制寄存器压力。”
- “本实验结果可以推广到真实世界应用或所有 LLVM 目标架构。”

更稳妥的表述是：

> 本项目在两个合成工作负载族上，采用经机器级活跃值测量验证的压力梯度，对四种 LLVM 寄存器分配策略进行受控、可复现的实证刻画，并在明确指标可比性限制的前提下，报告溢出相关行为、代码大小、运行时间和分配器 Pass 耗时。

这是一项课程项目中的实证研究贡献，不应被描述为提出了新的分配器，也不应声称已经证明了一个领域内尚未解决的开放问题。
