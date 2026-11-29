# 实验平台说明

面向 CS323 编译原理 Research Report 的可复现 LLVM 寄存器分配实验平台。
总览、实验结果与限制见[仓库根 README](../README.md)。

```
run.py                 统一入口：doctor / smoke / full / ablation / unit / validate
config/experiment.json 矩阵、目标平台、消融配置、llc 路径
contracts/schema.md    CSV 字段契约（类型/单位/缺失值）
docs/how_to_run.md     安装、命令、输出位置、排错
docs/metrics_and_limitations.md        指标定义、来源、交叉验证、已知偏差
src/                   生成器、工具链、编译流水线、MIR 压力分析、统计解析、benchmark
tests/                 单元测试
scripts/               断言版 LLVM 构建脚本、原始证据打包脚本
data/exports/          交付的 CSV 与元数据（latest / runs / ablation）
```

`data/raw/` 保存逐用例的 `.c`、共享 `.ll`、pre/post-RA MIR、`.s`、`-stats`
原始输出与每次 trial 的 JSON，体积约 132 MB，已被 git 忽略；交付数据都在
`data/exports/` 下。

## 快速开始

```bash
python3 run.py --mode doctor       # 工具链与 llc 能力检查
python3 run.py --mode smoke        # 端到端小样本，约 15 秒
python3 run.py --mode full         # 120 case × 4 分配器，约 56 分钟
python3 run.py --mode ablation     # 寄存器文件消融，约 5 分钟
python3 -m unittest discover -s tests -v
```

依赖 Python 3.9+（只用标准库）、clang、llc（主版本必须一致）、`llvm-size`。
`llc -stats` 需要启用断言的构建；配置里指向自建版本
`/home/asus/llvm-build/bin/llc`。换机器先跑
`bash scripts/install_assert_llvm.sh --check`。
主实验使用 20 seed per family/level（2 families × 3 levels × 20 seed = 120 case）。

## 数据集

| 文件 | 行数 | 粒度 |
|---|---|---|
| `data/exports/latest/manifest.csv` | 120 | 每个 case（IR 哈希、机器级压力） |
| `data/exports/latest/compile_results.csv` | 480 | 每个 (case, 分配器) |
| `data/exports/latest/runtime_results.csv` | 4800 | 每个 trial |

`data/exports/latest/` 是最新快照的镜像；引用数据时请用
`data/exports/runs/<run_id>/`，它不会被下一次运行覆盖。
字段含义见 [contracts/schema.md](contracts/schema.md)，
指标来源与偏差见 [docs/metrics_and_limitations.md](docs/metrics_and_limitations.md)。

## 分工

`research/` 与 `report/` 属于文献、实验设计与论文部分，本目录的脚本不会写入
这两个目录，只读取 `data/exports/`。