# AlgoSynth

<!-- readmeter:views -->
![README](https://github.com/LIghtJUNction/gh-readmeter/releases/download/portfolio-readmeters/repo-1487568478.gif)![README views (estimated)](https://img.shields.io/badge/dynamic/json?url=https%3A%2F%2Fapi.github.com%2Frepos%2FLIghtJUNction%2Fgh-readmeter%2Freleases%2Fassets%2F872101923&query=%24.download_count&label=README%20%E6%9F%A5%E7%9C%8B%E6%AC%A1%E6%95%B0%EF%BC%88%E4%BC%B0%E7%AE%97%EF%BC%89&style=flat-square&labelColor=24292f&color=087f70)
<!-- /readmeter:views -->

**GPU 优先枚举候选，用 Lean 检查确切命题，并单独测量程序运行时间。** v0.2.0 支持标量汇编、数组循环、自定义 Lean 候选语法、搜索器策略优化，以及有限函数族的微积分解法和数学证明搜索。

[v0.2.0 验收记录](docs/acceptance-v0.2.0.md) 提供真实测试日志、独立积分题目的 Lean 证书、自搜索恢复与计划复用记录，以及不同规模下的 CPU/GPU 配对测量。

CUDA 或 C11 执行有限枚举，Python 标准库调度，Lean 4 定义语义并审计证明。任意语言的参考程序需要适配输入契约；任意 Lean 类型的搜索需要提供可执行求值器和有限候选语法。候选能否找到、能否证明、是否更快，分别由搜索、证明和基准结果回答。

## 构建与 GPU 选择

当前原生执行目标是 **Linux x86-64**。需要 Python 3.10+、C11 编译器 `cc`、GNU 汇编/链接工具、Make 和 Lean **4.36.0**；GPU 搜索还需要可用的 NVIDIA GPU 与含 `nvcc` 的 CUDA 工具链。核心程序搜索和 `solve-calculus` 的 Python 路径使用标准库，`solve-math` 另需安装 SymPy；完整 `make check` 包含该入口的测试，也需要 SymPy。核心 Lean 包使用标准库；微积分认证单独使用 [Mathlib v4.36.0 环境](math/README.md)，核心构建无需下载 Mathlib。

```sh
git clone https://github.com/LIghtJUNction/algosynth.git
cd algosynth
make
lake build
make check
./bin/algosynth --help
```

`make` 构建标量、foreach 和微积分整数系统的 CPU 枚举器；`make cuda` 预构建这三条路径的 CUDA 枚举器、`solve-math` 系数筛选器和设备探针。CLI 也可按需构建所选后端。[Elan](https://lean-lang.org/doc/reference/latest/Build-Tools-and-Distribution/Managing-Toolchains-with-Elan/) 根据 `lean-toolchain` 选择版本；Lake 不在 PATH 时设置 `ALGOSYNTH_LAKE=/absolute/path/to/lake`，Make 使用 `LAKE=/absolute/path/to/lake`。可通过 `NVCC` 指定 CUDA 编译器。

| `--backend` | 标量和 foreach 搜索的行为 |
| --- | --- |
| `auto`，默认 | 探测 CUDA，设备可用时优先 GPU；探测不可用时退回 CPU，并记录原因 |
| `cuda` | 要求使用 CUDA；不可用时明确报错 |
| `cpu` | 明确使用 C11 CPU 枚举器 |

后端选择记录在 `report.json` 的 `search.backend_selection`。GPU 并行筛选候选，Lean 证明和最终 CPU 函数基准另行执行。`search-lean` 使用原生 Lean/C CPU 后端；任意 Lean 数据结构与递归不会自动转换为 CUDA。搜索吞吐量与候选算法运行速度是不同指标。

## 选择入口

| 输入与目标 | 命令 | 当前候选空间 |
| --- | --- | --- |
| 两个 uint64 的输入输出样例 | `synth EXAMPLES.json` | 31 种操作码组成的累加器直线程序 |
| 汇编、可执行参考算法、Lean 标量规格 | `optimize INPUT --format asm\|oracle\|lean` | 同上；可附加 `--spec FILE.lean` |
| 数组循环的输入输出样例 | `synth-loop PROBLEM.json` | 指定状态与初始化下的 foreach 循环体 |
| 已有 foreach 循环 | `optimize-loop PROBLEM.json` | 与参考循环保持完整状态转移等价的循环体 |
| 自定义 Lean 输入、输出和候选类型 | `search-lean PROBLEM.lean` | 用户定义的 `Grammar.layer` 有限层 |
| Lean 命题 | `prove FILE.lean --goal Namespace.statement` | 有限 tactic 组合，可加入归纳和命名引理 |
| 多项式、指数与正弦/余弦乘积的积分 | `solve-calculus INPUT.json` | 固定有限基底、共同分母和有界整数分子的原函数 |
| 表达式字符串或文本文件中的原函数题目 | `solve-math EXPRESSION` 或 `solve-math FILE --file` | 有理系数多项式，可乘 `exp(a*x+b)`；SymPy 独立求导检查 |
| 搜索器自身的执行策略 | `self-search --out DIR` 或 `--resume DIR` | 有限 CUDA 策略，重复测量后保留最佳结果并继续 |

新任务使用新的或空的 `--out` 目录；`self-search --resume` 和 `certify-calculus` 显式继续已有任务。通用适配器、类型契约、来源对应关系见 [设计说明](docs/design.md)。

## 标量：汇编、样例与参考算法

标量 ABI 是纯函数 `uint64_t algorithm(uint64_t x, uint64_t y)`：`%rdi/%rsi` 输入、`%rax` 输出，算术模 `2^64`，移位量取低 6 位。证明比较返回值；标志寄存器及调用方可覆盖的临时寄存器不属于返回值契约。

```sh
./bin/algosynth optimize examples/affine.s --out build/affine \
  --operations add,lea --backend auto
./bin/algosynth synth examples/xor.json --out build/xor \
  --operations xor --backend auto
./bin/algosynth verify build/affine
./bin/algosynth verify build/xor
```

汇编入口严格解析支持的单个纯直线函数：64 位复制、算术、位运算、移位/旋转与 LEA 等。未支持的指令、访存、调用、跳转或额外函数会报错；不会当成无操作跳过。完整支持范围见 [model.py](algosynth/model.py)。

样例是 1..4096 行 JSON 数组，例如 `[{"x":"3","y":"5","out":"6"}]`。数值接受 uint64 整数、十进制字符串或 `0x` 字符串；大整数建议用字符串。拒绝浮点数、布尔值、越界值和矛盾的重复输入。样例合成只证明所列约束；增加 `--spec` 后才尝试全输入规格证明。

```sh
./bin/algosynth optimize examples/oracle.py --format oracle \
  --spec examples/Reference.lean --operations xor,add --out build/oracle
./bin/algosynth optimize examples/Reference.lean --format lean \
  --operations xor,add --out build/lean
```

可执行 oracle 从 stdin 每行读取两个十进制 uint64，向 stdout 每行写一个十进制 uint64，诊断写到 stderr。`.py` 自动使用当前 Python；其他文件直接执行。Lean 规格定义顶层 `def reference (x y : BitVec 64) : BitVec 64 := ...`，可求值、证明和编译为原生基准程序。oracle 附加规格时，定理覆盖候选与规格的关系；oracle 与规格的关系仍只是采集到的样例一致，除非另有全输入证明。

## 数组、状态和条件选择

`foreach-u64` 使用 **1..32 个状态字、0..32 个标量参数和一个只读数组**。数组长度由输入决定；每个元素执行顺序循环体，最终返回指定状态字。17 种操作支持算术、位运算、比较及 `select` 条件选择。每条操作读取赋值前的状态，后续操作看到更新后的状态。

```sh
./bin/algosynth optimize-loop examples/loops/sum_times_eight.json \
  --backend auto --max-length 2 --max-candidates 100000 --out build/loop
./bin/algosynth synth-loop examples/loops/infer_conditional_count.json \
  --backend auto --max-length 2 --max-candidates 100000 --out build/loop-samples
./bin/algosynth verify build/loop
./bin/algosynth verify build/loop-samples
```

问题文件包含 `machine`、`grammar`、`examples`；每条样例是 `{"values":[1,2],"parameters":[3],"output":6}`。`synth-loop` 的模板 `body` 必须为空；`optimize-loop` 的 `body` 是参考算法。还提供 [条件计数](examples/loops/conditional_count.json)和[条件累加](examples/loops/conditional_sum.json)示例。

优化证书先证明每一步对**完整状态**的转换相同，再由 `foreach_congr` 的归纳证明推出所有有限数组、所有参数下返回值相同。该条件足够强，也可能拒绝只在可达状态或返回值上等价的候选。Lean 定理不设数组长度上限；实际原生输入受地址空间、内存和搜索预算限制。模型、JSON 字段及机器码边界见 [design.md](docs/design.md#数组循环的具体契约)。

## 任意 Lean 类型的候选搜索

```sh
./bin/algosynth search-lean examples/generic/ListMap.lean \
  --max-size 3 --max-candidates 100000 --timeout 30 --out build/list-map
./bin/algosynth verify build/list-map
```

定义 `AlgSynth.Generic.Problem Input Output Candidate`，提供候选语法、求值器、输出比较、样例或参考函数以及生成证明使用的声明名称。三种类型均为可执行的 Lean `Type`，可包含列表、数组、递归数据结构和自定义候选 AST。`Grammar.layer size` 用 `count` 与 `candidateAt` 按索引提供有限层；`Layer.sequences/product/map/append` 可组合语法，避免先分配整个指数空间。

`--problem` 选择声明，默认 `problem`；`--tactics FILE.json` 为生成的正确性命题提供完整 tactic。样例见 [ListMap.lean](examples/generic/ListMap.lean) 和 [ArrayFold.lean](examples/generic/ArrayFold.lean)。成功产物包括 typed Lean 候选、确切证书和 Lean→C→主机编译器产生的 `candidate.s`；该汇编依赖 Lean 运行时 ABI，不等同于标量的两字 SysV 接口。提供新类型不意味着引擎已自动知道候选语法、算法不变量或正确性证明。

## 搜索数学证明与归纳

```sh
./bin/algosynth prove examples/Statement.lean --goal Goal.statement \
  --max-depth 2 --max-attempts 100 --timeout 30 --out build/proof
./bin/algosynth prove examples/proofs/Induction.lean --goal Recurrence.statement \
  --tactics examples/proofs/induction-tactics.json \
  --max-depth 1 --max-attempts 10 --timeout 30 --out build/induction
./bin/algosynth verify build/induction
```

默认策略池包含 `rfl`、`simp_all`、`omega`、`decide +kernel`、`bv_decide`、`intros`、`constructor`、`assumption`，按长度枚举 `<;>` 组合。`--tactics` 接受 JSON 字符串列表，可以加入归纳策略；重复的 `--lemma Namespace.theorem` 添加该引理的 `exact/apply/simp` 形式。固定原命题与假设，成功保留证明和公理清单；预算结束返回 `unknown`，不说明命题为假。

## 让搜索器继续搜索自己的策略

`self-search` 把标量 CUDA 搜索器的执行策略作为候选：批大小、每块线程数、遇到不匹配时短路或检查全部样例、样例原序或逆序。候选语法与候选顺序保持固定；通过检查的改进写入最佳策略，后续轮次从保存状态继续。

```sh
./bin/algosynth self-search --out build/self-search \
  --rounds 1 --max-trials 8 --timeout 300 --runs 3 \
  --candidates 100000000 --proof-timeout 30
./bin/algosynth self-search --resume build/self-search \
  --rounds 1 --max-trials 8 --timeout 300
./bin/algosynth synth examples/xor.json --backend cuda \
  --search-plan build/self-search/best-plan.json --out build/xor-with-plan
```

固定训练任务评估改进，另用大规模保留任务和小规模冷启动保留任务防止回退。晋级要求配对测量支持至少 3% 的耗时改善、多数轮次获胜且保留任务通过检查。预算结束保存 `checkpoint.json`、`suite.json`、`history.jsonl`、`best-plan.json`、`report.json` 及策略证明日志；没有新改进时保留已有最佳策略，`--resume` 可继续。

恢复时保持原来的 `--candidates` 与 `--runs`；自定义过这些参数时，在恢复命令中重复传入。引擎核对保存的源码、设备、CPU 亲和性和实验配置指纹，拒绝把不同实验接成同一条记录。计时覆盖一次公开搜索调用，包括设备探测、进程、初始化、传输和 JSON 结果处理；准备与预热另列 `setup_seconds`。`status: measured_improvement` 表示本次有计划晋级；`no_measured_improvement` 表示保留已有计划，不代表搜索失败。

`--search-plan` 当前仅用于标量 `synth/optimize`，显式计划要求 CUDA，不会被 CPU 静默忽略。策略证明覆盖样例检查方式与顺序保持筛选谓词、固定候选前缀和命中顺序；CUDA 实现仍需差分验证。一次有限自搜索不保证全局最优，也不保证每轮都改进。策略字段与测量边界见 [自搜索设计](docs/design.md#搜索器自身的迭代搜索)。

## 搜索微积分解法

两个数学入口采用不同的输入和检查依据：

| 入口 | 支持的输入 | 正确性检查 |
| --- | --- | --- |
| `solve-calculus` | 严格 JSON；多项式、指数与正弦/余弦乘积的有限和，可带定积分上下限 | Lean/Mathlib 的全实数导数与积分定理审计 |
| `solve-math` | 表达式字符串，或 `--file` 读取文本；一个有理系数多项式，可乘一个 `exp(a*x+b)` | 精确有理约束与独立 SymPy 符号求导；`proof.lean_checked: false` |

安装 SymPy 后可以直接搜索表达式的原函数：

```sh
./bin/algosynth solve-math 'x**2 * exp(3*x)' --backend auto \
  --max-degree 2 --max-numerator 8 --max-denominator 32 \
  --max-candidates 10000 --timeout 30 --out build/symbolic-integral
./bin/algosynth verify build/symbolic-integral
```

该入口枚举有理系数，候选经过精确约束复核，再独立求导并将残差规范化为零。成功状态 `verified_candidate` 表示 SymPy 检查通过，信任依据记录在 `proof.trust`；它不生成 Lean 证明。`verify` 会重做符号检查并在 CPU 重放系数搜索。需要受审计的实数定理时，使用下面的 `solve-calculus` 流程。

`solve-calculus` 从被积函数生成有限原函数基底，枚举未知有理系数，再用 Lean 证明所得表达式的数学含义。输入只给题目；实现不调用符号积分器，也不读取预设答案。当前支持有限和中的每一项为 `c * x^n * exp(k*x)`，并可再乘 `sin(m*x)` 或 `cos(m*x)`；`c` 为精确有理数，`n/k/m` 为受限整数。它覆盖这类函数的原函数和有理上下限的定积分，不是任意高等数学问题的求解器。

先按 [math/README.md](math/README.md) 准备可选证明环境，再从引擎根目录运行：

初始化使用 `MATHLIB_NO_CACHE_ON_UPDATE=1 lake update`，随后按环境文档获取七个模块及其依赖缓存，避免更新钩子自动下载全部缓存。外部证明检查默认 4 个 Lean 工作线程，可用 `ALGOSYNTH_LEAN_THREADS` 设置为 `1..64` 的整数。

```sh
./bin/algosynth solve-calculus examples/calculus/x_exp_definite.json \
  --backend auto --numerator-bound 2 --denominator 1 \
  --max-candidates 10000 --lean-project math --out build/x-exp
./bin/algosynth verify build/x-exp --lean-project math --proof-timeout 240
./bin/algosynth solve-calculus examples/calculus/exp_sin_antiderivative.json \
  --backend auto --numerator-bound 2 --denominator 2 \
  --max-candidates 10000 --lean-project math --out build/exp-sin
```

候选系数为 `z/D`，其中 `D=--denominator` 固定，`z` 从 `0, 1, -1, 2, -2, ...` 有序枚举到 `--numerator-bound`。CPU/CUDA 用精确整数检查求导后的系数恒等式，主机预先核对累加范围，拒绝可能溢出的系统。`--max-degree` 可指定原函数的多项式次数，默认按输入族选择；最多 12 个未知系数、64 条系数约束。增大次数、分子范围或分母会改变搜索空间，预算内无结果不说明数学上无解。

认证分两步。`candidate_correct` 证明对每个实数 `x`，候选的导数等于被积函数；`solution_correct` 证明加任意常数后仍是原函数，或利用微积分基本定理证明确切定积分值。只有两条定理都通过审计，报告才写入 `status: proved`。`solution.txt` 给出搜索到的表达式和推导步骤；`Certificate.lean`、`proof.log`、`problem.json`、`system.json`、`candidates.json` 与报告一起保留。

没有 Mathlib 的搜索机器可先保存候选，再把同一产物交给兼容证明环境：

```sh
./bin/algosynth solve-calculus examples/calculus/x_exp_definite.json \
  --backend cpu --search-only --numerator-bound 2 --out build/x-exp-staged
./bin/algosynth certify-calculus build/x-exp-staged --lean-project math
./bin/algosynth verify build/x-exp-staged --lean-project math --proof-timeout 240
```

`--search-only` 的成功状态是 `candidate_unverified`，不能报告“Lean 已证明”。`verify` 重新构造导数系统、候选和两条确切定理，并核对记录的 Mathlib 环境；它不重跑枚举，也不把记录中的搜索耗时升级为独立性能结论。精确 JSON 字段、资源边界和证明范围见 [微积分设计](docs/design.md#有界微积分解法搜索)。

## 有限搜索与可复查结果

标量和循环枚举从长度零开始，按长度与操作池顺序搜索，不使用语义剪枝或固定替换目录。GPU 批处理用相同语法筛选；命中的候选再经过证明和原生检查。指令数用于排列尝试顺序，速度由基准决定。

| 参数 | 默认值 | 范围或用途 |
| --- | --- | --- |
| `--max-length` | `3` | 标量/循环体长度，允许 `0..16` |
| `--max-size` | `4` | 通用 Lean 语法最大层编号 |
| `--max-candidates` / `--max-matches` | `1000000` / `32` | 实际候选与样例命中预算 |
| `--timeout` | `30` 秒 | 枚举预算；构建、证明、基准另计 |
| `--max-proofs` / `--proof-timeout` | `16` / `30` 秒 | 证明尝试预算与每次证明时间；通用模式计候选×策略尝试 |

`prove` 单独默认最多两层、100 次尝试、30 秒搜索和每次 10 秒证明预算。报告保留实际候选数、完整问题与终止原因；`exhausted` 只表示枚举完指定有限空间。达到数量、时间或命中上限都不意味着其他空间无解。

foreach 报告区分已启动的 `tested/launched_candidates`、获得确定结果的 `completed_candidates`、因超时未完成的 `unfinished_candidates`，以及按候选顺序实际采用的 `consumed`。吞吐量使用明确的计数口径，不能把已启动数量当成已完成数量。其 `elapsed_ms` 和搜索超时排除原生输入解析/后端初始化，准备时间另列 `setup_ms`，合计见 `total_elapsed_ms`；字段关系见 [设计说明](docs/design.md#搜索计数与时间口径)。

标量 `--constants/--shifts/--operations` 调整操作池，`--grammar FILE.json` 接受显式操作列表，例如 `[{"code":13,"arg":0},{"code":5,"arg":7}]` 表示 `xor_y` 与 `add_const 7`。库接口可直接使用 `Op`，完整认证由 CLI 完成：

```python
from algosynth.model import Op, emit_assembly
from algosynth.search import search

matches, stop = search([Op(13), Op(5, 7)], [(0, 0, 7), (3, 5, 13)],
    max_length=2, max_candidates=1000, timeout=5, max_matches=8, backend="auto")
if matches:
    print(emit_assembly(matches[0][0]))
print(stop)
```

## 证明范围与信任边界

| 证据 | 能得出的结论 |
| --- | --- |
| `proof.scope: examples` | 所列有限约束成立；不能外推到所有输入 |
| 全输入证书 | 对证书中明确的类型域，候选与给定 Lean 语义或规格等价 |
| `proof.trust: lean_kernel` | 本次证明走 Lean 内核检查路径 |
| `proof.trust: lean_kernel_and_native_compiler` | `bv_decide` 的反射验证另依赖原生编译工具链 |

[Audit.lean](AlgSynth/Audit.lean) 检查确切定理及实际公理依赖；允许标准公理 `propext/Classical.choice/Quot.sound`，并核对 `bv_decide` 原生验证公理的名称、类型和封闭安全定义。拒绝 `sorryAx`、任意新公理和不符的原生公理，保持 `debug.skipKernelTC=false`；实际依赖写入 `proof.axioms`。标量与 foreach 的固定样例证书采用 `decide +kernel`；`search-lean` 使用记录的 tactic，信任范围以实际审计为准。依据见 Lean 官方 [Validating a Lean Proof](https://lean-lang.org/doc/reference/latest/ValidatingProofs/) 和 [BVDecide API](https://lean-lang.org/doc/api/Lean/Elab/Tactic/BVDecide.html)。

证明覆盖生成的 Lean 程序语义。Python 编码器、GNU 汇编器、Lean 原生编译器和最终机器码的对应关系通过原生执行与语义交叉检查；项目目前没有完整的机器码编译正确性形式化证明。当前标量/foreach 模型也未继承 asmr-opt 的完整寄存器、标志位与任意内存状态语义。

## 性能测量

| `benchmark.mode` | 实际计时范围 |
| --- | --- |
| `native_function_calls` | 原始标量汇编与候选的原生调用，包含相同 C 调用循环 |
| `native_structured_function_calls` | 原始与候选 foreach 函数，使用相同数组和参数分布 |
| `end_to_end_stdio` | 外部 oracle 或标量 Lean 原生参考程序；包含进程启动和文本输入输出 |
| `native_generic_evaluators` | 原生 Lean 求值器，以及相同的输入选择、输出比较循环 |

参考与候选先预热，再交替测量；保留各轮数据、中位数、调用次数、输入分布和环境。中位耗时至少下降 3% 且多数配对轮次更快，才标记 `measured_faster=true`。通用 Lean 计时排除编译和进程启动，保留相同输入选择/结果比较开销。`--no-benchmark` 保留证明与该模式的编译/结果检查。不同模式的开销边界不同，不宜直接比较加速比；较短程序和更高 GPU 枚举吞吐量均不能代替候选运行时间。

## 产物、复查与来源

`report.json` 记录预算、后端、证明与测量。标量/循环输出确切候选汇编、输入问题、`Certificate.lean` 和 `proof.log`；通用 Lean 搜索还保留 `Problem.lean`、`Candidate.lean` 和候选元数据。数学证明保存输入命题、证书与报告。

`verify DIR` 按产物模式复查。Lean 路径检查文件及语义模型散列，重新生成并核对确切证书/候选，执行定理审计。标量/foreach 路径重新运行原生样例；通用 Lean 路径重新编译并逐字节核对候选汇编。`solve-calculus` 需传入原来的兼容 `--lean-project`；`solve-math` 使用 SymPy 检查并在 CPU 重放搜索。复查不重新测量性能；复查基准时重新运行原搜索命令。

多数命令退出码 `0` 表示获得验证结果，`1` 表示预算内未获得结果，`2` 表示输入、环境或执行错误。两个入口有专门含义：`solve-calculus --search-only` 的 `0` 只表示找到未认证候选；`self-search` 的 `0` 表示本次发生晋级，`1` 表示没有新晋级。判断结论时同时读取 `status`、证明范围和实际测量。

[algosynth-skills](https://github.com/LIghtJUNction/algosynth-skills) 提供编码助手工作流、独立输入检查和文本样例：

```sh
npx skills add https://github.com/LIghtJUNction/algosynth-skills --skill algosynth
```

项目借鉴 [asmr-opt](https://github.com/asmrsh/asmr-opt) 的显式语义、候选与证明绑定、GPU 筛选后再认证，以及局部等价组合思想；具体来源和未迁移部分见 [设计来源映射](docs/design.md#从-asmr-opt-学到了什么)。AlgoSynth 是独立实现，使用 [MIT License](LICENSE)。
