# 可选的实分析证明环境

`solve-calculus` 的实数证明需要 **Lean 4.36.0 与 Mathlib v4.36.0**。本目录是独立 Lake 项目，引用上一级 AlgoSynth 核心；核心的程序搜索、循环证明和 `lake build` 无需安装 Mathlib。

`solve-math` 是独立的表达式入口，仅需 SymPy，接受有理系数多项式及可选的 `exp(a*x+b)` 因子。它搜索系数后独立做符号求导检查，报告 `proof.lean_checked: false`；本目录的 Lean 实数定理与认证流程专用于 `solve-calculus`，不能由 SymPy 检查结果替代。

微积分搜索本身使用 Python 标准库和 C11/CUDA。需要在另一台机器认证时，可以先使用 `--search-only` 保存题目、导数系统和候选，再用 `certify-calculus` 生成与检查证书。搜索命中只获得 `candidate_unverified`，不能代替实数证明。

## 准备环境

先在引擎根目录构建核心，再准备可选依赖：

```sh
lake build
cd math
MATHLIB_NO_CACHE_ON_UPDATE=1 lake update
lake exe cache get \
  Mathlib.Analysis.Calculus.Deriv.Pow \
  Mathlib.Analysis.SpecialFunctions.ExpDeriv \
  Mathlib.Analysis.SpecialFunctions.Trigonometric.Deriv \
  Mathlib.MeasureTheory.Integral.IntervalIntegral.FundThmCalculus \
  Mathlib.Tactic.FunProp \
  Mathlib.Tactic.NormNum \
  Mathlib.Tactic.Ring
cd ..
```

这些模块与 [calculus_proof.py](../algosynth/calculus_proof.py) 的 imports 一致；缓存工具会同时获取它们依赖的编译产物。Mathlib v4.36.0 的更新钩子默认获取全部缓存，因此初始化时使用 `MATHLIB_NO_CACHE_ON_UPDATE=1 lake update`，再执行上面的七模块缓存命令，才能把缓存下载限制为这些模块及其依赖。首次获取源码、依赖和缓存的耗时与流量单独于候选搜索预算。

依赖或缓存缺失时先完成环境准备，不把环境失败解释为题目无解。已有正确工具链但 Lake 不在 PATH 时，可设置 `ALGOSYNTH_LAKE=/absolute/path/to/lake` 供 AlgoSynth CLI 使用；上面的直接构建命令仍需调用同一版本的 Lake。

通过 `--lean-project` 执行的外部证明检查默认使用 **4 个 Lean 工作线程**。可将 `ALGOSYNTH_LEAN_THREADS` 设置为 `1..64` 内的整数，例如 `ALGOSYNTH_LEAN_THREADS=2 ./bin/algosynth certify-calculus DIR --lean-project math`。并行运行多个认证任务时按总核心数分配线程，避免每个进程都占用过多工作线程；该设置不改变搜索后端或证明命题。

也可复用已有、源码未修改的 Mathlib v4.36.0 checkout，使用 `--lean-project /absolute/path/to/mathlib4`。该目录必须保留 `lean-toolchain`、Lake 配置和 `lake-manifest.json`，并已取得所需模块缓存；AlgoSynth 自动把自身核心的编译模块路径加入证明环境。无需向 Mathlib checkout 复制核心源码或修改其配置。

引擎检查 Mathlib revision `fc4f59e577feb1a4956671bc04ac18aaaf8cd842`，并拒绝该 checkout 的已跟踪源码改动。证明报告还记录工具链、Lake 配置和 manifest 散列；后续复查需使用相同的环境身份。版本来源见 [Mathlib v4.36.0](https://github.com/leanprover-community/mathlib4/tree/v4.36.0)。

## 完整搜索与证明

以下命令在引擎根目录执行，输出目录应为新建或空目录：

```sh
./bin/algosynth solve-calculus examples/calculus/x_exp_definite.json \
  --backend auto --numerator-bound 2 --denominator 1 \
  --max-candidates 10000 --timeout 30 --proof-timeout 240 \
  --lean-project math --out build/calculus-x-exp
./bin/algosynth verify build/calculus-x-exp \
  --lean-project math --proof-timeout 240

./bin/algosynth solve-calculus examples/calculus/exp_sin_antiderivative.json \
  --backend auto --numerator-bound 2 --denominator 2 \
  --max-candidates 10000 --timeout 30 --proof-timeout 240 \
  --lean-project math --out build/calculus-exp-sin
./bin/algosynth verify build/calculus-exp-sin \
  --lean-project math --proof-timeout 240
```

第一个输入给出 `∫₀¹ x exp(x) dx`，第二个输入要求 `exp(x) sin(x)` 的原函数。两个 JSON 都只包含题目。共同分母与分子范围定义有限系数空间；程序逐个枚举候选，不调用 `SymPy.integrate` 或将已知解注入搜索器。查看本次 `report.json` 中的 rank、系数、实际后端、搜索预算和认证结果，才能判断命令是否完成。

## 分开搜索和认证

```sh
./bin/algosynth solve-calculus examples/calculus/x_exp_definite.json \
  --backend cpu --search-only --numerator-bound 2 --denominator 1 \
  --max-candidates 10000 --out build/calculus-staged
./bin/algosynth certify-calculus build/calculus-staged \
  --lean-project math --max-proofs 16 --proof-timeout 240
./bin/algosynth verify build/calculus-staged \
  --lean-project math --proof-timeout 240
```

`--search-only` 不需要 Mathlib，但仍需要可用的原生搜索后端。后续认证会核对题目、系统、候选与模型源码散列；在另一台机器执行时应保留同一版本源码及完整产物目录。输出中的 `solution.txt` 只在认证成功后写入。

| 状态 | 可以报告的结论 |
| --- | --- |
| `unknown` | 当前基底与预算内没有找到可认证候选；不证明数学上无解 |
| `candidate_unverified` | 已有通过精确系数筛选的候选，Lean 认证尚未通过或尚未执行 |
| `proved` | 两条确切定理均通过审计，可按报告中的实数证明范围解释 |
| `verify` 返回 `verified` | 保存题目、候选、答案与两条证明已重新核对；历史搜索与耗时没有重跑 |

完整求解和认证的退出码 `0` 表示证明通过，`1` 表示预算内未得到证明，`2` 表示输入或环境错误。`--search-only` 的退出码 `0` 仅表示搜索找到了候选；必须同时读取状态，不能把所有成功退出都当成认证。

## 定理覆盖范围

`candidate_correct` 证明候选在**每个实数输入**处具有指定导数。`solution_correct` 对原函数任务量化任意常数，对定积分任务使用连续性与微积分基本定理证明确切端点差。证书和公理审计日志与题目、未知系数和报告绑定；数值抽样不是证明的替代品。

有限候选族由多项式、整数倍指数和正弦/余弦乘积组成。次数、频率、系数、未知数数量、整数累加范围和枚举预算都有明确限制；不支持任意高等数学问题。改变分母可能使原先不在候选空间中的解可表达，增大预算也可能仍找不到结果。完整输入格式与边界见 [设计说明](../docs/design.md#有界微积分解法搜索)。

该模块给出数学正确性证据，不比较两个解法的数值运行速度。CPU/CUDA 搜索耗时只描述寻找未知系数的成本；没有独立、重复、同工作量的测量时不报告加速比。
