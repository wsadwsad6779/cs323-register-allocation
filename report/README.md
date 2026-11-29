# 论文构建

`register-allocation.tex` 使用 ACM `acmart` 2.21 的 `acmsmall` 格式：
模板设定 Libertine 正文、标题排版、页边距与页面尺寸，`nonacm` 选项保留 ACM
排版但不加 ACM 版权页。`ACM-Reference-Format-Sequential.bst` 保持标准条目格式，
按首次引用顺序编号。课程要求正文与图表不超过 18 页，参考文献不超过 4 页。

标题页的署名来自 `authors.tex`（与本文件同目录），内容为三位作者的 `\author`
与相应 `\affiliation`；缺失时模板回退为 `CS323 Project Team`。

## 构建

```bash
latexmk -xelatex register-allocation.tex
```

需要 TeX Live 或 MiKTeX 中的 `acmart` 2.21。已发布的 PDF 由 Tectonic 的 XeTeX
引擎配合 TeX Live 的 [acmart 包](https://mirrors.mit.edu/CTAN/systems/texlive/tlnet/archive/acmart.tar.xz)
生成；若本地 Tectonic 包内的 `acmart.cls` 较旧，把当前发行版的
`acmart.cls` 放到源码旁边再执行 `tectonic register-allocation.tex`。

## 图表与数值

```bash
python analyze.py     # numpy、matplotlib、reportlab、svglib
```

脚本读取 `../cs323-register-allocation/data/exports/runs/full_20261123T175725/`
下的三个 CSV，先校验用例矩阵、IR 哈希、pass 计时、trial 状态与 checksum，
再写出 `summary.json` 与 `figures/` 下的矢量图。分配耗时的口径是：每个构建取
`ra_pass_ms_samples` 五个读数（不齐时取可用读数）的中位数，写入
`ra_pass_ms`，再由 20 个构建的中位数比较分配器；脚本会核对两个字段一致。
`summary.json` 记录 CSV 的 SHA-256、计时与 bootstrap 设置、逐组估计、
验证覆盖率，以及图示用例的 trial 级耗时。

`figures/` 中的图使用 Source Sans 3 v3.052，字体与许可在
`assets/source-sans/`；`figures/liveness.svg` 的示意图使用 DejaVu Sans Mono
绘制代码与变量名。重生成图表只依赖 CSV 导出，不依赖原始 MIR。

## 数据口径提醒

* 四个分配器的颜色与标记形状固定：Greedy / Fast / Basic / PBQP。
* Fast 的 `NumStores` 与非 Fast 的 `NumSpills` 不同源，不能画在同一坐标轴。
* 分配耗时存在 0.1 ms 分辨率，`0.0` 表示低于分辨率。
* `arithmetic` 族的运行时间差异在噪声内，正文不据此作加速/变慢判断。

数据字段定义见 [../cs323-register-allocation/contracts/schema.md](../cs323-register-allocation/contracts/schema.md)，
指标来源与限制见 [../cs323-register-allocation/docs/metrics_and_limitations.md](../cs323-register-allocation/docs/metrics_and_limitations.md)。