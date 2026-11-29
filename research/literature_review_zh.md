# 2. 相关工作（Related Work）

## 2.1 寄存器分配、活跃性与干涉

寄存器分配的任务，是将程序中可能数量很大的值映射到数量有限的物理机器寄存器上。核心困难在于：如果两个值在同一程序位置同时处于活跃状态，那么除非目标架构和指令约束允许某种等价的合法分配，否则它们不能占用同一个物理寄存器。Chaitin 等人通过干涉图形式化描述了这一关系：图中的节点代表值；若两个值的活跃区间重叠，则在相应节点之间连边。寄存器分配由此可以看作图着色问题，其中颜色对应物理寄存器。当现有寄存器数量不足以为干涉结构着色时，部分值必须通过溢出代码（Spill Code）暂存在内存中 [1]。

这一建模说明，源代码中的变量数量不足以衡量寄存器压力。真正重要的是机器程序位置上活跃区间的重叠情况，以及寄存器类别和指令约束。在本项目中，生成器的 `target_pressure` 参数因此只被视为输入控制参数，而不是实际压力已经增加的证据。项目实际采用的压力指标，是在寄存器分配前的机器级中间表示（MIR）上执行反向活跃性数据流分析，测量主要寄存器类别中同时活跃的虚拟寄存器峰值数量。与简单统计 C 变量相比，这种机器级指标更接近实际寄存器分配问题；但它仍然只是压力指标，并非干涉图难度或色数的完整度量。

## 2.2 分配启发式与速度—质量权衡

图着色分配为理解干涉提供了有原则的建模方式，但实际分配器通常依赖启发式方法，以控制编译期成本。Chaitin 等人建立了图着色形式化框架 [1]。随后，Briggs、Cooper 和 Torczon 提出了乐观着色和更完善的重新物化技术。乐观着色可以等到干涉图进一步简化后再决定是否溢出；重新物化则可以重新计算部分值，以替代存储和重新加载 [2]。这些技术说明，压力不会机械地转化为“每多一个活跃值就增加一次 Spill”：分配顺序、值的成本、区间分割、合并以及重新计算都会影响最终代码。

线性扫描分配代表了算法设计空间中的另一种选择。Poletto 和 Sarkar 提出按线性顺序扫描活跃区间，从而避免构建并着色完整的干涉图。该方法面向编译时间重要的场景，包括动态编译和即时编译（JIT）[4]。Traub、Holloway 和 Smith 也研究了线性扫描分配的质量与速度，将其与图着色方法进行比较，并讨论了在保留线性扫描特点的同时改善生成代码的改进方法 [3]。这些研究共同说明，分配器在决策值应驻留何处时投入的计算量不同，可能导致不同的溢出行为和代码质量。

这一总体权衡构成了本项目单独测量分配器 Pass 耗时和生成代码质量的动机。但它并不意味着 LLVM 的 `fast` 分配器就是经典的 Poletto–Sarkar 算法。LLVM 自身的 Code Generator 文档将 `fast` 描述为基本块级别的分配器，而将 `greedy` 描述为加入全局活跃区间分割的默认优化分配器 [8]。因此，本项目使用经典线性扫描文献作为快速分配策略的背景，而不是将其作为 LLVM `fast` 的直接实现说明。

## 2.3 溢出、活跃区间分割与溢出代码成本

溢出并不只是一个简单的二元决策——将某个值从寄存器移到内存。编译器还必须决定：活跃区间的哪些部分应该留在寄存器中、Store 和 Reload 应该放在哪里，以及某个值是否可以通过重新计算获得。Briggs 等人说明，重新物化可以降低特定值溢出的成本 [2]。Olesen 对 LLVM 工程实现的介绍则解释了 Greedy 如何使用 Spill Weight、Eviction 和全局活跃区间分割：让重要区域继续使用寄存器，而允许较不重要的区间部分溢出 [5]。

Braun 和 Hack 进一步强调了一个重要区别：静态插入的 Spill 指令数量，不等于程序运行时实际执行的 Spill 指令数量。他们针对 SSA 形式程序的溢出工作，在基准程序上评估实际执行的 Load 和 Store，说明指令放置位置很重要：位于高频执行区域的指令，可能比位于低频基本块中的指令造成更大的运行时间成本 [6]。因此，不能把 Spill 计数器直接当作运行变慢程度的测量。本研究将分配器专属 Spill 统计、分配后 MIR 栈访问数量、栈帧大小、机器代码大小、Runtime 和分配器 Pass 耗时分开记录，每一项衡量的是结果的不同方面。

## 2.4 LLVM 寄存器分配器与已有实证比较

LLVM 提供多种可选的寄存器分配策略。其 Code Generator 文档将 Fast 描述为基本块级别分配器；将 Basic 描述为按启发式顺序增量处理活跃区间、可用作性能基线或调试/问题定位模式的分配器；将 Greedy 描述为加入全局活跃区间分割的默认优化分配器；将 PBQP 描述为把寄存器分配构造成分区布尔二次规划问题的分配器 [8]。`llc` 命令指南记录了用于选择这些分配器的 `-regalloc` 选项，以及代码生成统计和逐 Pass 计时选项 [9]。

目前识别到的、与本项目最接近的既有实证研究，是 Xavier 等人对 LLVM 寄存器分配器的分析。可访问的出版记录确认，该研究评估了 Fast、Basic、Greedy 和 PBQP，测量了 Runtime、Compile Time、Spill 数量和硬件性能计数器。其摘要报告，在所评估的设置下，Greedy 的运行时间和 Spill 表现最好，而 Basic 和 Fast 在编译时间方面更有优势 [7]。这项研究非常重要，因为它意味着：比较这四种分配器，或测量它们总体上的运行时间和编译时间，本身并不能构成本项目的新贡献。

在作出更精确的新颖性判断前，仍需核对该论文全文。尤其需要确认其 LLVM 版本、目标架构、Benchmark 套件、压力控制方法、Spill 计数定义和统计流程。仅凭可访问摘要无法确认早期研究是否系统改变了机器级寄存器压力。因此，在没有阅读全文之前，声称此前研究没有控制压力是不严谨的。

## 2.5 本研究的动机与范围

本项目采用范围明确的实证研究方案。项目生成两个合成工作负载族——Arithmetic 和 Branch；每个工作负载族设置三个目标压力等级，并在每个族/压力组合下使用 20 个确定性随机种子。每个生成的源程序只编译为一个 LLVM IR 模块，然后交给四种分配器。项目记录：通过分配前 MIR 活跃性得到的机器级压力、可用时的分配器专属统计、分配后 MIR 栈访问、栈帧大小和文本段大小、Runtime，以及寄存器分配 Pass 耗时。该设计旨在明确改变压力，并观察不同工作负载族中分配器行为是否出现不同变化。

本研究与已有四分配器比较研究之间可辩护的区别，是**受控压力梯度，以及在两个构造的工作负载族上进行明确的多指标刻画**，而不是发明新的寄存器分配器，也不是首次比较 LLVM 分配器。研究贡献应被界定为：针对 LLVM 21.1.8、单一 x86-64 环境开展的一项可复现实证案例研究。由于工作负载是合成的、测量来自单台机器，结果不应直接推广到大型真实应用、其他目标架构或所有 LLVM 版本。

解释 Spill 数量时还必须作进一步区分。LLVM Fast 分配器通过自身统计报告 Store/Load 事件；在本项目当前的解析映射中，其他分配器路径暴露的是 InlineSpiller 相关的 `NumSpills`/`NumReloads`。这些事件定义不能合并成一个没有区分的“Spill 数量”。如果有共同的分配后 MIR 栈访问指标，可以将其作为交叉检查，但它仍然是指令数量代理指标，并不等价于每一种原生统计事件。缺失或未经验证的观测必须保留为未知，不能默认为零。

---

## 参考文献

[1] G. J. Chaitin, M. A. Auslander, A. K. Chandra, J. Cocke, M. E. Hopkins, and P. W. Markstein, “Register Allocation via Coloring,” *Computer Languages*, vol. 6, no. 1, pp. 47–57, 1981. https://doi.org/10.1016/0096-0551(81)90048-5.

[2] P. Briggs, K. D. Cooper, and L. Torczon, “Improvements to Graph Coloring Register Allocation,” *ACM Transactions on Programming Languages and Systems*, vol. 16, no. 3, pp. 428–455, 1994. https://doi.org/10.1145/177492.177575.

[3] O. Traub, G. Holloway, and M. D. Smith, “Quality and Speed in Linear-Scan Register Allocation,” in *Proceedings of PLDI ’98*, pp. 142–151, 1998. https://doi.org/10.1145/277650.277714.

[4] M. Poletto and V. Sarkar, “Linear Scan Register Allocation,” *ACM Transactions on Programming Languages and Systems*, vol. 21, no. 5, pp. 895–913, 1999. https://doi.org/10.1145/330249.330250.

[5] J. S. Olesen, “Greedy Register Allocation in LLVM 3.0,” *The LLVM Project Blog*, 2011 年 9 月 18 日. https://blog.llvm.org/2011/09/greedy-register-allocation-in-llvm-30.html.

[6] M. Braun and S. Hack, “Register Spilling and Live-Range Splitting for SSA-Form Programs,” in *Proceedings of the 18th International Conference on Compiler Construction (CC 2009)*, pp. 174–189, 2009. https://doi.org/10.1007/978-3-642-00722-4_13.

[7] T. C. de S. Xavier, G. S. Oliveira, E. D. de Lima, and A. F. da Silva, “A Detailed Analysis of the LLVM's Register Allocators,” in *2012 31st International Conference of the Chilean Computer Science Society*, pp. 190–198, 2012. https://doi.org/10.1109/SCCC.2012.29.

[8] LLVM Project, “The LLVM Target-Independent Code Generator,” https://llvm.org/docs/CodeGenerator.html.

[9] LLVM Project, “llc — LLVM Static Compiler,” https://llvm.org/docs/CommandGuide/llc.html.

[10] LLVM Project, “Machine IR (MIR) Format Reference Manual,” https://llvm.org/docs/MIRLangRef.html.
