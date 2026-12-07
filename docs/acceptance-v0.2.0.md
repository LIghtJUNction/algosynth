# v0.2.0 验收记录

本轮验收确认了三件事：原生 CPU/CUDA 与技能测试通过；独立 Mathlib 测试通过并审计了 16 条定理；一个只给被积函数和积分区间的独立题目，经 CUDA 搜索得到未知系数，再通过 Lean 实数证明与单独复查。搜索、证明和性能分别记录，结论按各自证据解释。

性能验收还记录了当前自搜索的一次策略晋级：训练与保留任务合计的中位耗时下降约 **9.54%**。默认计划的 CPU/GPU 对比显示明显的规模差异：500 万候选时 CUDA 耗时约为 CPU 的 **2.79 倍**，1 亿候选时 CPU/CUDA 耗时比约为 **3.6979**。这些结论分别对应下文记录的任务、计划和计时口径。

本记录的数学结果来自 `solve-calculus`。`solve-math` 是另一个表达式入口，使用独立 SymPy 求导检查，报告 `proof.lean_checked: false`；它的符号检查结果不替代这里的 Lean/Mathlib 证书。入口契约与适用范围见 [README](../README.md#搜索微积分解法) 和 [设计说明](design.md#有界微积分解法搜索)。

## 1. 环境与测试结果

| 项目 | 本轮记录 |
| --- | --- |
| GPU | NVIDIA GeForce RTX 4060 Laptop GPU，8 GB 显存 |
| CPU | Intel Core i9-12900HX |
| Lean | 4.36.0 |
| Mathlib | v4.36.0，revision `fc4f59e577feb1a4956671bc04ac18aaaf8cd842` |
| 原生 CUDA 完整测试组 | 132 项，135.052 秒，`OK (skipped=1)` |
| 独立 Mathlib 测试组 | 12 项，17.430 秒，全部通过 |
| 配套技能测试组 | 32 项，1.184 秒，全部通过 |

完整原生测试组启用了 CUDA。跳过的 1 项是默认需要显式指定 Mathlib 环境的集成测试，随后由独立 Mathlib 测试组实际执行；不能把第一次运行的跳过项计为已验证。两组测试有覆盖重叠，表中的数量不相加为独立测试总数。

原始输出保存在 [native-tests.log](evidence/v0.2.0/native-tests.log) 与 [calculus-tests.log](evidence/v0.2.0/calculus-tests.log)。技能测试数量与时间来自本轮独立执行汇总。

[Mathlib 集成测试](../tests/test_calculus_model.py) 覆盖 8 个证书用例，每个用例审计导数与结果两条定理，共 16 条。用例包含多项式、指数三角函数、混合表达式、零函数、有理端点和反向积分区间，并检查错误原函数不能通过指定证明过程。该组检验证书生成与拒绝错误结果的行为；下一节的独立题目进一步检验实际搜索、认证和复查组成的完整流程。

## 2. 独立题目与搜索方法

本次独立题目是

$$
I = \int_0^1 x e^{2x}\sin(3x)\,dx.
$$

[输入文件](evidence/v0.2.0/calculus-heldout/problem.json) 只给题目，不包含原函数或积分答案：

```json
{
  "kind": "definite-integral",
  "integrand": [
    {"coefficient": "1", "power": 1, "exp": 2, "trig": "sin", "frequency": 3}
  ],
  "lower": "0",
  "upper": "1"
}
```

搜索器将候选原函数写成四个基底的线性组合：

$$
F(x)=\frac{e^{2x}}{169}
\left[(z_0+z_2x)\sin(3x)+(z_1+z_3x)\cos(3x)\right].
$$

共同分母固定为 `D=169`，每个未知分子满足 `-64 ≤ zᵢ ≤ 64`。基底顺序是 `e^(2x)sin(3x)`、`e^(2x)cos(3x)`、`x e^(2x)sin(3x)`、`x e^(2x)cos(3x)`，因此有限空间包含

$$
(2\times64+1)^4=276{,}922{,}881
$$

个系数向量。分母和分子界是本轮搜索配置，不是输入文件中的已知答案，也不证明其他配置同样能找到解。

GPU 的工作是检查这些整数向量是否满足求导后的系数约束。本题约束可以写成：

$$
\begin{aligned}
2z_0-3z_1+z_2 &= 0,\\
3z_0+2z_1+z_3 &= 0,\\
2z_2-3z_3 &= 169,\\
3z_2+2z_3 &= 0.
\end{aligned}
$$

[系统文件](evidence/v0.2.0/calculus-heldout/system.json) 保存实际基底和整数系统。实现构造这些约束后按 `0, 1, -1, 2, -2, ...` 的混合进制顺序枚举未知分子，没有先调用符号积分器或线性方程求解器生成答案。主机在搜索前核对有符号 64 位累加范围，并对原生返回的 rank、分子和约束进行精确复核；这一步负责筛出候选，后续 Lean 负责证明它的实数含义。相关实现见 [calculus.py](../algosynth/calculus.py) 与 [calculus_search.py](../algosynth/calculus_search.py)。

## 3. 实际候选、计数与搜索耗时

CUDA 返回的分子向量为 `[5, 12, 26, -39]`，候选 rank 为 `168293410`。由此得到

$$
F(x)=e^{2x}\left[
\left(\frac{2x}{13}+\frac{5}{169}\right)\sin(3x)
+\left(-\frac{3x}{13}+\frac{12}{169}\right)\cos(3x)
\right].
$$

候选及顺序保存在 [candidates.json](evidence/v0.2.0/calculus-heldout/candidates.json)，下表的执行记录来自 [report.json](evidence/v0.2.0/calculus-heldout/report.json)。

| 指标 | 本轮记录 | 解释 |
| --- | ---: | --- |
| 完整系数空间 | 276,922,881 | 本轮固定基底与系数范围定义的空间 |
| 候选预算 | 300,000,000 | 大于本轮完整空间；达到一个命中后停止 |
| `tested` | 168,296,448 | 原生枚举实际执行的候选数 |
| `consumed` | 168,293,410 | 按顺序采用结果的连续前缀 |
| 命中 rank | 168,293,410 | 从 1 开始的混合进制枚举位置 |
| `speculative_evaluations` | 3,038 | 同批已执行、但在该前缀之后的候选 |
| 停止原因 | `matches` | 达到 `max_matches=1`；枚举时间预算为 30 秒 |
| 公开搜索调用墙钟时间 | 0.9121605379987159 秒 | 包括后端准备，不包括 Lean 证明 |
| 原生枚举时间 | 324.885678999 毫秒 | 原生枚举器记录的搜索时间 |
| CUDA kernel 时间 | 41.766336023 毫秒 | 设备 kernel 执行时间 |

计数满足 `168296448 - 168293410 = 3038`。GPU 按批处理候选，发现命中时同批后续候选可能已经完成，所以 `tested` 大于按序采用的 `consumed`。报告这些字段时保留各自含义，不把批量推测执行解释为更长的有效搜索前缀。

三个时间字段也不能混用。约 0.912 秒描述一次公开搜索调用，包含后端准备及调用开销；约 324.886 毫秒和 41.766 毫秒分别描述原生枚举与设备 kernel。它们都不包含本题的 Lean 证明时间，不能写成“0.912 秒完成搜索、形式化证明和复查”。本节记录单次 CUDA 搜索观测，不据此推算相对 CPU 的加速比或其他机器上的性能。

## 4. Lean 证明与独立复查

搜索得到的候选通过了两条确切定理的审计，`solve-calculus` 与随后单独执行的 `verify` 均以退出码 `0` 完成。[Certificate.lean](evidence/v0.2.0/calculus-heldout/Certificate.lean) 给出命题和证明，[proof.log](evidence/v0.2.0/calculus-heldout/proof.log) 保留实际审计输出。

| 定理 | 覆盖的命题 |
| --- | --- |
| `AlgSynthCertificate.candidate_correct` | 对每个实数 `x`，`HasDerivAt candidate (integrand x) x` 成立 |
| `AlgSynthCertificate.solution_correct` | 用连续性与微积分基本定理，证明给定定积分等于确切端点差 |

第一条定理覆盖所有实数输入，而非若干取样点。第二条定理把导数关系用于区间 `[0,1]`，得到

$$
\boxed{
I=\frac{e^2\bigl(31\sin 3-27\cos 3\bigr)-12}{169}
}.
$$

端点计算可以直接核对：`F(0)=12/169`，`F(1)=e²(31 sin 3-27 cos 3)/169`。可读答案与步骤保存在 [solution.txt](evidence/v0.2.0/calculus-heldout/solution.txt)，精确结果没有被浮点近似替代。

本题审计得到的公理依赖是 `propext`、`Classical.choice`、`Quot.sound`，对应 `proof.trust: lean_kernel`。生成证书只关闭 `linter.unusedTactic` 和 `linter.unreachableTactic` 两项生成式 tactic 的风格检查；`warningAsError`、`debug.skipKernelTC=false` 和定理公理审计均保留。这些设置不增加数学假设，也不允许使用 `sorryAx`。

`verify` 重新核对题目、导数系统、rank、分子、答案、源码与产物散列，以及记录的 Lean/Mathlib 环境，再重建证书并执行两条定理的审计。它重查数学正确性和产物绑定，不重跑历史 GPU 枚举，也不独立复现表中的搜索耗时。证明覆盖生成的实函数与积分命题，CUDA 枚举器、驱动和编译器的正确性仍由各自实现检查与测试支持。

分阶段流程也已实际通过：`exp(x) sin(x)` 的题目先由 `--search-only` 保存 `candidate_unverified`，随后 `certify-calculus` 完成认证，最后 `verify` 复查，三个命令均退出 `0`。第一次成功退出只表示找到候选；认证后的 `proved` 才表示两条定理通过。

## 5. 复查与复跑方法

完整独立题目的七份文本产物位于 [calculus-heldout](evidence/v0.2.0/calculus-heldout/)：`problem.json`、`system.json`、`candidates.json`、`report.json`、`Certificate.lean`、`proof.log`、`solution.txt`。本轮证书由仓库的 `math/` 项目检查；复查时保留已发布的 Lake 配置与 `lake-manifest.json`，使环境身份与报告一致。保持匹配的引擎源码，按 [math/README.md](../math/README.md) 准备 Lean/Mathlib 后，可从引擎根目录复查：

```sh
./bin/algosynth verify docs/evidence/v0.2.0/calculus-heldout \
  --lean-project math --proof-timeout 240
```

需要重新执行搜索时，使用新的输出目录。下面的命令使用报告记录的次数、系数范围、候选预算和命中上限；具体运行时间以重新产生的报告为准：

```sh
./bin/algosynth solve-calculus \
  docs/evidence/v0.2.0/calculus-heldout/problem.json \
  --backend cuda --max-degree 1 --numerator-bound 64 --denominator 169 \
  --max-candidates 300000000 --max-matches 1 \
  --timeout 30 --proof-timeout 240 --lean-project math \
  --out build/acceptance-heldout-replay
./bin/algosynth verify build/acceptance-heldout-replay \
  --lean-project math --proof-timeout 240
```

完整原生测试组和独立 Mathlib 测试组可分别复跑。前者默认不启用 Mathlib 集成项，后者通过环境变量指定已准备的项目：

```sh
ALGOSYNTH_TEST_CUDA=1 make check
ALGOSYNTH_MATHLIB_PROJECT=math \
  python3 -m unittest discover -s tests -p test_calculus_model.py -v
```

技能测试在 `algosynth-skills` 仓库根目录运行 `python3 -m unittest discover -s tests -v`。测试执行时间包含各组测试自己的开销，不用作候选算法的运行时间基准。

## 6. 搜索性能与策略复用

### 当前自搜索实现

本轮使用当前 `meta_search.py`，首次完成 8 个 trial，在第 4 个 trial 发生 1 次晋级；随后从 checkpoint 恢复并完成 1 个新 trial，累计 9 个正常完成、1 次晋级。恢复没有清除已测得的最佳计划，也没有将“本次没有新改进”记成执行错误。首次结果见 [acceptance-first.json](evidence/v0.2.0/self-search/acceptance-first.json)，恢复后的状态见 [report.json](evidence/v0.2.0/self-search/report.json)。

| 执行阶段 | 本次完成 trial | 累计完成 | 累计晋级 | 状态与退出码 |
| --- | ---: | ---: | ---: | --- |
| 首次搜索 | 8 | 8 | 1 | `measured_improvement`，退出 `0` |
| checkpoint 恢复 | 1 | 9 | 1 | `no_measured_improvement`，退出 `1` |

首次报告总耗时为 **209.282119396 秒**，其中准备时间 **2.870429027 秒**。恢复命令的外部墙钟时间为 **33.054584549 秒**；其报告内部耗时为 **32.898390747 秒**，两者保留各自的计时边界。最终状态为 `resumed: true`、`pending_trial: null`，停止原因是 `trial_limit`。顺序执行的命令与退出码保存在 [performance-workflow.json](evidence/v0.2.0/performance-workflow.json)，完整历史与恢复状态见 [history.jsonl](evidence/v0.2.0/self-search/history.jsonl) 和 [checkpoint.json](evidence/v0.2.0/self-search/checkpoint.json)。

晋级后的 [best-plan.json](evidence/v0.2.0/self-search/best-plan.json) 为 `batch_size=65536`、`threads=256`、`check_mode=early_exit`、`sample_order=reverse`。晋级前的计划具有相同批大小、线程数和短路模式，样例顺序为 `original`。候选语法、任务输入和工作量保持固定，因此这里测量的是检查顺序带来的执行成本变化。

第 4 个 trial 使用 3 轮配对测量。下表汇总各组中位耗时，逐轮纳秒数据、具体计划与晋级判定保存在 [trials.json](evidence/v0.2.0/self-search/trials.json)，固定任务见 [suite.json](evidence/v0.2.0/self-search/suite.json)。

| 任务组 | 基线中位数（秒） | 候选中位数（秒） | 基线/候选耗时比 | 配对获胜 |
| --- | ---: | ---: | ---: | ---: |
| 训练任务合计 | 3.415748995 | 3.111082630 | 1.0979 | 3/3 |
| 保留任务合计 | 2.331066503 | 2.040468918 | 1.1424 | 3/3 |
| 训练与保留任务合计 | 5.708731413 | 5.164371201 | 1.1054 | 3/3 |

合计耗时比为 `1.1054068715847911`，对应时间减少 `1 - 5.164371201 / 5.708731413 ≈ 9.54%`。速度比和时间减少比例使用不同分母，不能把 `1.1054×` 写成“少用 10.54% 时间”。训练组及合并组均满足至少 3% 时间下降与严格多数配对获胜；保留组总耗时满足最多回退 3% 的门槛。两个保留任务的候选/基线中位数比为 `0.8539815993` 和 `0.9119968926`，均满足单任务比值不超过 `1.05` 的要求。

计时覆盖公开搜索调用，包括后端探测、新搜索进程、设备准备、传输、枚举和 JSON 结果处理；这些数值不是纯 kernel 时间。结果说明所测固定任务上的改进，有限的 9 个 trial 不构成全局最优证明，也不保证每次恢复都会出现新晋级。

策略的五条定理通过 Lean 审计，`proof.trust` 为 `lean_kernel`，公理依赖为 `propext`、`Quot.sound`。它们证明样例检查方式及顺序保持筛选谓词、固定候选前缀中的命中结果与顺序；不证明 CUDA 编译器、线程调度或驱动实现正确。确切声明与日志见 [Policy.lean](evidence/v0.2.0/self-search/Policy.lean) 和 [policy-proof.log](evidence/v0.2.0/self-search/policy-proof.log)。

保留计划还被实际传入一次异或样例合成。该运行记录 `tested=2`，`selected_plan` 与保存计划逐字段一致，原生检查覆盖 5 条样例，随后 `verify` 退出 `0`。证据见 [计划复用报告](evidence/v0.2.0/plan-reuse/report.json) 与 [复查结果](evidence/v0.2.0/plan-reuse/verify.json)。这份候选证书的范围仍是 `examples`；策略复用成功没有将样例证明升级为异或函数的全输入证明。

### CPU/GPU 同工作量比较

本比较使用默认搜索计划，独立于上一节晋级计划的测量。固定候选语法、96 条样例和最大长度 8，分别执行 500 万和 1 亿候选；每种后端测量 3 轮，CPU/CUDA 顺序交替，主机进程亲和性固定在 CPU 0。任务为记录中的合成不命中工作负载，每轮双方完成相同候选数量；它衡量搜索器执行成本，不衡量所合成算法的运行速度。

墙钟时间包括后端探测、新进程、设备初始化、传输、枚举和 JSON 结果处理，排除编译。每轮原始时间、实际计数和环境分别保存在 [500 万候选报告](evidence/v0.2.0/search-benchmark-5m.json) 与 [1 亿候选报告](evidence/v0.2.0/search-benchmark-100m.json)。

| 每轮候选数 | CPU 中位墙钟时间（秒） | CUDA 中位墙钟时间（秒） | CPU/CUDA 耗时比 | 本轮结论 |
| --- | ---: | ---: | ---: | --- |
| 5,000,000 | 0.228311152001 | 0.636374413996 | 0.3588 | CUDA 耗时约为 CPU 的 2.79 倍 |
| 100,000,000 | 4.788874926999 | 1.295026903994 | 3.6979 | CUDA 完成同工作量的速度比约为 3.6979× |

完整耗时比分别为 `0.35876859122485083` 和 `3.6978960917567174`。小任务中准备与调用开销占比较大，大任务中设备并行执行的收益更明显；这是对本轮测量的解释，不是所有输入和硬件上的保证。两种规模的结果都保留，不能只引用较大的加速比，也不能把这一默认计划比较与自搜索的约 9.54% 时间下降相乘。

## 7. 结论的适用范围

本轮证据支持这个具体结果：在所述硬件与工具链上，有限系数搜索从题目中找到了给出的原函数，Lean 证明其导数在所有实数点等于被积函数，并证明了该定积分的确切值；独立复查接受保存的输入、候选、答案和证书。

搜索完备性只相对于配置过的有限空间。`solve-calculus` 当前支持多项式、整数倍指数和正弦/余弦乘积的有限和，次数、频率、系数分母、分子界、未知数数量及整数累加范围均受限制。预算内没有候选不证明数学上无解，单个独立题目成功也不能外推为任意高等数学问题都能求解。

数学正确性与运行速度是两种结论。Lean 定理证明候选函数和积分命题，不证明 GPU 比 CPU 更快，也不证明最终算法在任意输入分布上更快。本轮性能结论来自固定任务的重复测量：当前自搜索找到并复用了一个经过晋级检查的计划，默认计划的 GPU 优势随任务规模变化。结论限定于记录的机器、实现、任务和计时边界。
