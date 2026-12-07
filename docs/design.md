# 设计：从候选枚举到可检查的结论

AlgoSynth 把一次优化拆成三个问题：有限语法里是否存在符合约束的候选，这个候选是否满足精确定义的命题，以及它在指定输入分布上是否更快。搜索器、证明检查器和计时器分别提供证据，`report.json` 将证据绑定到同一组产物。

## 从 asmr-opt 学到了什么

来源是 [asmrsh/asmr-opt](https://github.com/asmrsh/asmr-opt) 的公开源码。下表描述设计对应关系；AlgoSynth 的 C/CUDA/Python/Lean 实现独立编写，并未把上游的整个 x86 模型或源代码重写器迁入本项目。

| asmr-opt 的具体设计 | AlgoSynth 中的对应 | 差异与边界 |
| --- | --- | --- |
| [Model.lean](https://github.com/asmrsh/asmr-opt/blob/main/AsmrOpt/Model.lean) 的 `State` 明确定义 `gpr : Reg → BitVec 64`、`rflags : BitVec 64`、`memory : BitVec 64 → BitVec 8` | [Model.lean](../AlgSynth/Model.lean) 的 `Word` 和显式操作语义；[Structured.lean](../AlgSynth/Structured.lean) 的 `State r` 用 `Vector Word r` 保存有限状态，并以 `Fin r` 读取 | 学到的是“先写清可观察状态”。当前 Word/foreach 模型不覆盖完整 x86 寄存器、标志位或任意内存，因此不能宣称继承了上游完整机器状态等价性 |
| [Discovery.lean](https://github.com/asmrsh/asmr-opt/blob/main/AsmrOpt/Discovery.lean) 的 `CertifiedRewrite before` 将 `after`、`fewer` 与 `sound : ∀ s, run before s = run after s` 放在同一对象里 | 确切候选、参考定义与 `Certificate.lean` 一起生成；`verify` 重新构造它们，检查散列、源内容及定理公理依赖 | 原项目要求替换指令数更少；本项目分别报告候选规模和实际速度。完整证书绑定比“某个定理曾经通过”更强 |
| [Symbolic.lean](https://github.com/asmrsh/asmr-opt/blob/main/AsmrOpt/Symbolic.lean) 的 `equivalent_of_signature` 通过 `exec_sound` 和 `denotation_eq` 从符号执行结果相同推出完整状态相同 | C/CUDA 或原生 Lean 只负责提出候选；候选命中样例后，再生成精确命题并通过 Lean 审计 | AlgoSynth 当前没有移植上游符号签名判等器。样例一致只是筛选条件，无法代替等价证明 |
| [Discovery.lean](https://github.com/asmrsh/asmr-opt/blob/main/AsmrOpt/Discovery.lean) 的 `scanBatched` 接受批量筛选结果，再经 `certifyWindow` 认证；报告区分 GPU survivors 和 certified | GPU 并行枚举标量/foreach 候选，CPU/Lean 认证确切命中；报告记录后端、实际枚举数、命中和证明结果 | “GPU 筛选、Lean 认证”在上游已有。本项目新实现了自己的操作语法、CUDA 求值器、预算协议与 CPU 回退 |
| [Source.lean](https://github.com/asmrsh/asmr-opt/blob/main/AsmrOpt/Source.lean) 与 `Discovery` 保留源码位置、按受支持窗口进行局部处理 | 标量完整函数和显式循环体分别搜索；[Generic.lean](../AlgSynth/Generic.lean) 的 `foldlOfStepEq/foldlSimulation`、Structured 的 `foreach_congr` 将局部转移关系提升到整体执行关系 | 组合等价的思路被扩展到 fold 与状态关系；源文件任意窗口的透明替换、全部指令模型和符号求解并未完整迁移 |

上游 `Discovery.search` 的基础路径在最多三个相关寄存器的窗口里尝试长度 0、1、2；同一文件的批量 exhaustive 路径还支持最多四个相关寄存器和长度 3。AlgoSynth 标量/foreach 的可配置长度范围是 0..16，通用 Lean 搜索由用户的有限层定义范围。范围更大只代表可以表达更多候选，并不保证在固定预算内找到更好的结果。

## 新增的能力与仍需提供的适配

| 入口 | 用户需要提供 | 本项目新增的执行路径 |
| --- | --- | --- |
| `synth/optimize` | 两个 uint64 的样例、受支持汇编、可执行 oracle 或 Lean 规格 | 31 操作码的累加器枚举；C11/CUDA 筛选；标量证明和原生基准 |
| `synth-loop/optimize-loop` | 显式 `foreach-u64` 状态、候选操作池与数组样例；优化时还有参考循环体 | 多状态字、标量参数、数组遍历、比较与条件选择；循环体 GPU 枚举和任意长度数组的归纳证明 |
| `search-lean` | Lean `Problem`、输入/输出/候选类型、有限语法、求值器和证明所用声明 | 原生 Lean/C 枚举任意可执行类型，输出 typed 候选、成员证明和正确性证书 |
| `prove` | 原命题、已有假设与有限 tactic/引理集合 | 默认策略组合；通过 `--tactics` 和 `--lemma` 扩展到归纳及领域引理 |
| `solve-calculus` | 受支持实函数族的被积函数、可选有理积分上下限和系数预算 | CPU/CUDA 枚举未知有理系数；Lean/Mathlib 证明全实数求导与确切积分值 |
| `solve-math` | 表达式字符串或文本文件；有理系数多项式，可乘 `exp(a*x+b)` | 枚举有理系数并用独立 SymPy 求导检查，`lean_checked: false` |
| `self-search` | 固定工作量、重复测量次数与本次 trial/轮数/时间预算 | 搜索标量 CUDA 执行计划；正确性检查、训练/保留测量、晋级与恢复 |

其他语言的程序需要写适配器。标量 oracle 的文本协议只能直接传两个无符号 64 位输入和一个输出；数组任务应提供 foreach 模型，或在通用 Lean 问题中表达其数据结构与求值器。项目没有承诺把任意 C/Python/Lean 程序自动翻译成适合 GPU 的候选语言。

## GPU 优先的含义

标量和结构化搜索默认 `--backend auto`。先使用设备探针确认 CUDA 可用，再选择对应 CUDA 枚举器；探测失败时返回 CPU 后端及诊断。`--backend cuda` 将不可用视为错误，`--backend cpu` 明确选择 CPU。选择结果保存在 `search.backend_selection`，最终报告应使用实际记录的设备和终止原因。

GPU 的工作是并行执行“候选程序 × 样例”的有限计算。Lean 证书和原生基准在后续阶段完成；GPU 并未替代内核检查。通用 Lean 路径编译到原生 CPU，适合列表、递归与自定义类型；它当前没有通用 CUDA lowering。

所有路径都保留有限预算。标量/foreach 枚举按长度与操作池顺序进行，通用 Lean 枚举按 `size` 与层内索引进行。语法定义、候选数量、时间和命中上限决定本轮实际空间。`exhausted` 只说明这个空间已走完；`candidate_limit/timeout/match_limit` 说明相应预算先结束。编译和证明使用自己的时间限制。

## 搜索器自身的迭代搜索

`self-search` 把搜索器的一部分实现选择提升为可枚举的策略。优化对象是执行固定候选任务所需的实际时间；语法、样例含义和候选顺序保持不变。当前版本修改标量 CUDA 枚举器的五字段计划，不会任意重写程序源码，也没有将通用 Lean 或 foreach 后端自动加入该策略接口。

```json
{
  "version": 1,
  "batch_size": 65536,
  "threads": 256,
  "check_mode": "early_exit",
  "sample_order": "original"
}
```

| 字段 | 有限取值 | 影响 |
| --- | --- | --- |
| `version` | 整数 `1` | 精确 schema 版本 |
| `batch_size` | `1..2^22` 的二次幂 | 每次向设备提交的候选数量 |
| `threads` | `64/128/256/512` | CUDA block 线程数 |
| `check_mode` | `early_exit/full_samples` | 首次失败后停止，或显式完成全部样例检查 |
| `sample_order` | `original/reverse` | 只改变样例检查顺序，保持候选顺序 |

字段必须完整，额外字段、布尔或浮点形式的整数均被拒绝。默认计划本身不表示已经测得最优。显式 `--search-plan` 仅在标量 `synth/optimize` 上生效，CUDA 不可用时报错；计划也记录进原生搜索的 `selected_plan` 并与请求逐字段核对。

### 测量、晋级与恢复

从当前最佳计划出发，在有限 trial 和轮数预算内提出策略，使用固定的两个训练任务比较双方；大规模保留任务与小规模冷启动保留任务检查泛化和启动开销。配对重复测量需要同时支持至少 3% 耗时改善与多数轮次获胜，保留任务也必须通过防回退检查，才允许晋级。仅训练任务更快不足以替换当前计划。

[meta_search.py](../algosynth/meta_search.py) 的晋级规则使用至少三轮完整配对数据：训练总耗时和训练加保留总耗时的中位数均至少降低 3%，且各自在多数配对轮次获胜；保留任务总耗时中位数最多增加 3%，每个保留任务最多增加 5%。这是一条可复查的实验规则，不是统计上对所有任务和设备的性能保证。

每次调用都有限制：默认 `--rounds 1 --max-trials 8 --timeout 300 --runs 3 --candidates 100000000 --proof-timeout 30`。`--out DIR` 建立实验，`--resume DIR` 读取已有状态继续搜索；保存的最佳计划成为后续轮次的基线。预算用尽或没有改进是正常终止，不代表找到了全局最快实现。

| 产物 | 作用 |
| --- | --- |
| `suite.json` | 固定任务及工作量，保证比较有相同依据 |
| `history.jsonl` | 逐次候选、实际测量、接受或拒绝的证据 |
| `best-plan.json` | 当前最佳可用计划，可传给标量搜索 |
| `checkpoint.json` | 恢复继续搜索所需状态 |
| `report.json` 与策略证明日志 | 本轮预算、结果和正式检查依据 |

这些文件表达的是一次可恢复实验；结果依赖具体 GPU、工具链、任务分布及测量方式。继续运行时保留已有证据，不把未完成或失败的 trial 宣称为改进。自搜索的收益是执行搜索任务更快，最终合成算法的运行速度仍由单独的函数基准衡量。

每次测量覆盖公开 `search` 调用的实际墙钟时间，包括后端探测、进程启动、设备准备、传输、搜索和 JSON 结果处理。单独的实验准备和预热记录为 `setup_seconds`，trial 预算另列 `trial_budget_seconds`；不能将其中的总耗时当成纯 CUDA kernel 时间。报告的 `timing_scope` 保存具体口径。

恢复时核对源码、模型、schema、设备、CPU 亲和性及运行配置指纹，并保持初始 `--candidates/--runs`。`history.jsonl` 的散列链记录状态；完整日志可恢复落后的 checkpoint。未完成的配对轮次保留诊断，但恢复后整对重做，避免把不同阶段的计时拼成一次比较。`status` 只取 `measured_improvement/no_measured_improvement`；具体停止原因单独记为 trial、时间、轮数、策略空间、求值超时或中断。每次运行有限，保存的最佳计划不等于全局最优。

### 策略证明覆盖什么

[SearchPolicy.lean](../AlgSynth/SearchPolicy.lean) 证明 `fullSamples_eq_shortCircuit` 与 `shortCircuit_reverse`：对纯样例谓词，检查全部样例、首次失败短路和逆序检查得到相同布尔结果。`filter_keeps_order` 将结论提升到候选列表；`bounded_matches` 进一步证明固定候选前缀和命中上限下筛出的候选及顺序相同。

这份证明针对抽象筛选语义，不证明 CUDA 线程调度、批大小、设备代码或编译器实现正确。批量边界、候选索引和返回结果仍依靠 CPU/CUDA 差分检查；实际代码与工具链继续属于可信计算边界。墙钟超时可能使不同策略走到不同前缀，证明也不声称它们在相同秒数内一定枚举相同数量的候选。

## 搜索计数与时间口径

foreach 的候选可能因处理长数组而在执行中超时；GPU 同一批次也可能先完成后面的候选。因此，报告分开记录“提交了多少”“有多少确定结果”和“按顺序采用了多少”。

| foreach 报告字段 | 含义 |
| --- | --- |
| `tested` / `launched_candidates` | 启动或提交的候选数，包括未完成的候选 |
| `completed_candidates` | 已得到匹配或不匹配结论的数量；短路失败也属于完成 |
| `unfinished_candidates` | `launched_candidates - completed_candidates` |
| `consumed` | 按候选顺序实际采用结果的连续前缀长度 |
| `speculative_evaluations` | `completed_candidates - consumed`，已完成但未采用的结果 |
| `unconsumed_candidates` | `launched_candidates - consumed`，包含未完成与未采用两部分 |

达到命中上限、遇到首个未完成候选或超时时，后面已提交的计算不等于已经按序处理完毕。比较完成吞吐量时使用 `completed_candidates`；比较实际覆盖的连续搜索空间时使用 `consumed`，同时给出终止原因。单独报告较大的 `tested` 会掩盖未完成工作。

foreach 的 `setup_ms` 包含原生输入解析与后端初始化，包括相关设备准备；`elapsed_ms` 是排除这段准备后的搜索时间，`total_elapsed_ms` 为二者之和。`timeout_scope=search_only_excludes_setup` 明确该模式的超时边界。构建、上层 Python 调度、证明和算法基准另有开销；标量、自搜索或端到端计时应按各自报告字段解释，不能套用 foreach 的边界。

## 数组循环的具体契约

循环模型包含一个只读 uint64 数组，0..32 个标量参数，以及 1..32 个可变状态字。初始化可以读取常量、参数和数组长度；循环每次读取当前元素、索引、长度、参数和状态。处理顺序与数组顺序一致，最终选择一个状态字作为返回值。

```json
{
  "machine": {
    "kind": "foreach-u64",
    "parameters": 1,
    "initial": [{"param": 0}],
    "body": [{"op":"add", "dst":0, "args":[{"reg":0},{"item":true}]}],
    "result": 0
  },
  "grammar": [{"op":"add", "dst":0, "args":[{"reg":0},{"item":true}]}],
  "examples": [
    {"values":[], "parameters":[3], "output":3},
    {"values":[1,2], "parameters":[3], "output":6}
  ]
}
```

该问题可用于 `optimize-loop`；用于 `synth-loop` 时把模板 `body` 改为空数组，保留真实样例。循环体中的每条指令都是一次赋值；所有操作数先读取赋值前的状态，再写入 `dst`。以下是完整操作集：

| 操作 | 操作数个数 | 语义 |
| --- | --- | --- |
| `mov/not/neg` | 1 | 复制、逐位取反、模 `2^64` 取负 |
| `add/sub/mul/xor/and/or` | 2 | 模 `2^64` 算术或位运算 |
| `shl/shr/rol/ror` | 2 | 移位/旋转，位数取第二个操作数的低 6 位 |
| `eq/ult/ule` | 2 | 等于、无符号小于/小于等于，结果为 0 或 1 |
| `select` | 3 | 第一个操作数非零时选择第二个，否则选择第三个 |

操作数只有一个字段：`reg/param/const` 携带索引或 uint64；`item/index/length` 的值必须为 JSON `true`。寄存器与参数索引是 JSON 整数，常量和样例字可使用十进制/十六进制字符串。初始化不能引用尚未建立的状态、元素或索引。

每条样例严格包含 `values/parameters/output`，参数数量必须符合机器声明。空数组是合法输入；样例集本身必须非空。搜索接受最多 4096 条样例与合计 4,000,000 个去重数组元素；这些是搜索资源限制，不是归纳定理的数组长度限制。

原生 ABI 是 `uint64_t algorithm(const uint64_t *values, size_t length, const uint64_t *parameters)`。输入只读，内部状态由 lowering 分配；原生调用只能访问有效分配的数组。Lean 模型讨论所有有限 `List (BitVec 64)`，索引与长度按模 `2^64` 转成字。

Lean 的 `State r` 用定长 `Vector Word r` 保存当前寄存器值，读取仍以 `Fin r` 为索引。状态外延性定理从逐寄存器相等推出状态相等，读写定理给出一次赋值的精确规则。这样保留有限状态函数的数学含义，同时避免把每次更新表示成引用整段历史的函数闭包；纯求值时不需要反复执行旧指令。操作语义、归纳前提和最终返回值契约保持一致。

### 为什么一份有限证明能覆盖任意数组长度

假设两个循环从相同状态开始，且对于任意参数、当前元素、索引、长度和当前状态，执行一轮后的**全部状态字**都相同。空数组不执行循环，所以状态相同；非空数组先执行相同的一步，剩余数组再应用同一论证。这就是 `foreach_congr` 使用的归纳。

该证明的前提强于“两个函数最终返回值相同”。某个候选可能使用不同中间状态、依赖仅在实际可达状态成立的不变量，或改变对返回值无影响的临时字；即使算法正确，也可能无法满足当前自动证书的逐步完整状态等价条件。通用层的 `foldlSimulation` 提供两个状态之间保持关系的定理，但不会自动推导任意程序的不变量。

## 通用 Lean 语法与证明绑定

[Generic.lean](../AlgSynth/Generic.lean) 的接口是 `Problem Input Output Candidate`。用户定义 `evaluate : Candidate → Input → Output`、用于筛选的输出比较函数、参考函数或样例，以及 `Grammar Candidate`。`Grammar.layer size` 返回 `Layer`：有限 `count` 与按需 `candidateAt`；`render` 输出可重建的 Lean 项。层内每个声明的索引必须返回候选。

`Input/Output/Candidate` 是可执行的 Lean `Type`，无需压缩为两个机器字。类型表达能力与搜索完备性是不同问题：只有提供的有限语法会被枚举，求值器需要在实际预算内完成，复杂的等价定理还需要合适的策略或引理。

筛选函数的布尔结果不构成证明。成功产物必须包含候选在记录语法层/索引中的归属，以及 `Correct problem candidate`：参考模式证明全部输入相等，样例模式证明指定样例成立。`verify` 重建确切命题，检查成员关系、正确性定理、公理依赖与输入文件绑定。

通用候选导出到 `Candidate.lean`，再经 Lean→C→主机编译器产生 `candidate.s`。该文件使用 Lean 运行时 ABI；不能按标量 `uint64_t(uint64_t,uint64_t)` 调用。通用基准测量原生求值器及双方相同的输入选择、结果比较循环。

## 有界微积分解法搜索

本节的 Lean 证明流程对应 `solve-calculus`。另一个 `solve-math` 入口接受表达式字符串或 `--file` 文本，在有理系数多项式、可选单个仿射指数因子的范围内搜索原函数。它先筛选系数并做精确有理复核，再用 SymPy 独立求导、将残差规范化为零；成功报告为 `verified_candidate`，同时明确 `proof.lean_checked: false`。其 `verify` 重做符号检查与 CPU 搜索重放；这与 `solve-calculus` 的两条受审计实数定理是不同的证据。

微积分入口把“寻找解法”落实为有限未知系数搜索。输入描述被积函数，不包含原函数；候选表达式是固定基底的线性组合，求导后与输入逐项比较。所支持的表达式族对求导封闭，使筛选可以使用精确整数约束；实数上的正确性仍由另一份 Lean 证书证明。

### 输入与有限候选空间

```json
{
  "kind": "definite-integral",
  "integrand": [
    {"coefficient": "1", "power": 1, "exp": 1, "trig": "none", "frequency": 0}
  ],
  "lower": "0",
  "upper": "1"
}
```

该文件表示积分题目 `∫₀¹ x exp(x) dx`。`kind: antiderivative` 只允许 `kind/integrand` 两个顶层字段；`definite-integral` 还必须提供 `lower/upper`。每项严格包含五个字段，表达 `coefficient * x^power * exp(exp*x)`，并按 `trig` 可选地乘以三角函数。

| 字段或资源 | v0.2.0 范围 |
| --- | --- |
| `coefficient`、`lower`、`upper` | JSON 整数或精确有理数字符串，如 `"-3/2"`；约分后分子绝对值、分母均不超过 `2^63-1` |
| `power` | JSON 整数 `0..8` |
| `exp` | JSON 整数 `-16..16` |
| `trig/frequency` | `none/0`，或 `sin/cos` 与整数频率 `1..16` |
| `integrand` | 至多 64 项；空数组表示零函数，同类项合并并消去零项 |
| 候选基底 | 至多 12 项，求导后至多 64 条不同基底约束 |
| `--max-degree` | 可选整数 `0..9`；默认纯多项式族比输入次数高一，其他族与输入最高次数相同 |
| 系数 `z/D` | `D=--denominator` 固定正整数，`abs(z) ≤ --numerator-bound`；分子范围上限 65536，实际还须通过整数累加边界检查 |

JSON 浮点数和小数字符串不作为精确有理数接受；布尔值、额外字段、重复对象字段也被拒绝。反向积分上下限合法，对应有向区间积分。候选的纯常数项固定为零，因为求导无法区分这个自由度；原函数证书随后量化任意积分常数。支持范围不包括一般对数、有理函数、任意复合函数、不定奇点或自动发现全新基底。

### 搜索与筛选

[calculus.py](../algosynth/calculus.py) 从基底逐项求导，清除有理分母并约去整数公因子，得到线性约束 `A z = b`。这一步只构造系统，不先求出解再伪装成枚举。CPU/CUDA 原生搜索按混合进制依次生成所有系数向量，每个坐标的顺序是 `0,+1,-1,+2,-2,...`；若基底数为 `d`、分子界为 `B`，完整空间大小为 `(2B+1)^d`。

搜索使用带主机范围检查的有符号 64 位整数。引擎拒绝可能溢出的乘积、和与残差；这一语义不同于程序搜索的模 `2^64` 算术。原生枚举器返回的 rank 和系数还会由 Python 精确重建并核对。搜索后端由 `search.backend_info` 记录，`auto` 可回退 CPU；实际耗时分别保留原生 `setup_ms/elapsed_ms/kernel_ms`、后端准备时间和完整调用墙钟时间。

默认预算是 `--numerator-bound 8 --denominator 1 --max-candidates 1000000 --max-matches 16 --timeout 30`，认证另有 `--max-proofs 16 --proof-timeout 240`。终止原因 `exhausted/budget/timeout/matches` 分别指有限空间结束、候选预算、时间预算或命中数上限。`tested` 包含原生已执行的候选，`consumed` 是按序采用的前缀，二者差值为推测执行量。`unknown` 仅表示本次没有认证解，不能推断函数无原函数或积分无值。

### 实数证明与产物绑定

[calculus_proof.py](../algosynth/calculus_proof.py) 使用精确有理系数生成实函数，并审计两条确切定理。`candidate_correct : ∀ x : ℝ, HasDerivAt candidate (integrand x) x` 用乘积、幂、指数、正弦和余弦的求导规则证明任意实数点上的导数；系数整理用 `norm_num/ring`。定积分的 `solution_correct` 通过连续性和微积分基本定理证明区间积分等于确切端点差；原函数任务则证明加任意常数后导数不变。

搜索匹配是候选来源，Lean 证明才是全实数正确性依据。`--search-only` 保存 `candidate_unverified`，可通过 `certify-calculus` 补做认证；两个定理均通过后状态才是 `proved`。报告区分 `real_antiderivative_for_all_inputs` 和 `real_antiderivative_for_all_inputs_and_exact_integral`，并保留实际公理依赖。此路径不以浮点采样作为全实数证明。

`problem.json/system.json/candidates.json` 保存输入、系统、枚举 rank 与未知系数；认证后增加 `Certificate.lean/proof.log/solution.txt`。`verify --lean-project` 核对模型源码散列、产物散列、候选顺序、精确导数恒等式和生成证书，随后重跑两条定理的审计。它重新检查数学正确性，不重跑历史搜索，也不独立复现历史耗时。

微积分证书使用独立的 [math](../math/README.md) 环境，固定 Lean/Mathlib v4.36.0。记录工具链、Lake 配置与 manifest 散列，并要求 Mathlib 源码为未修改的固定 revision；同一证明环境可移动目录。导入的数学库与编译环境仍属于明确的信任边界，版本检查不能代替完整供应链证明。核心 `lake build` 不要求 Mathlib。

## 证明、机器码和性能的边界

| 层 | 检查方式 | 尚不能声称的结论 |
| --- | --- | --- |
| 搜索命中 | C/CUDA/Lean 对有限样例执行候选 | 有限样例自动等于全输入证明 |
| Lean 语义 | 确切证书、定理审计、标准或受检查的原生公理 | 未提供模型的源码或机器状态已被证明 |
| 原生执行 | 候选 lowering、原始参考与解释器/规格的样例交叉检查 | 汇编器、主机编译器和全部机器码已经形式化证明正确 |
| 性能 | 相同输入分布、预热、交替轮次、结果核对和实际计时 | 更短必然更快、GPU 搜索快代表候选快、当前测量代表所有机器 |

`Audit.lean` 要求目标是确切的已检查定理，拒绝 `sorryAx` 与任意新增公理。标准公理和经过名称、类型、封闭安全定义核对的 `bv_decide` 原生验证公理分别记录；`proof.trust` 区分内核路径与包含原生编译工具链的路径。Lean 官方对信任边界的说明见 [Validating a Lean Proof](https://lean-lang.org/doc/reference/latest/ValidatingProofs/) 与 [BVDecide API](https://lean-lang.org/doc/api/Lean/Elab/Tactic/BVDecide.html)。

`native_function_calls`、`native_structured_function_calls`、`end_to_end_stdio`、`native_generic_evaluators` 保留不同计时范围。端到端协议包含进程启动和 I/O；原生通用求值器排除编译和进程启动，但包含输入选择及结果比较循环。二者都不应解释为孤立的一条机器指令耗时。报告按实际轮次决定是否观察到加速，不写未测量的数字。

## 代码组织与扩展顺序

| 文件 | 职责 |
| --- | --- |
| `native/search.c`、`native/search_cuda.cu` | 标量候选的 CPU/CUDA 枚举与样例筛选 |
| `native/structured_search.*`、`algosynth/structured.py` | foreach 枚举、JSON 契约、解释与 x86 lowering |
| `AlgSynth/Model.lean`、`AlgSynth/Structured.lean` | 精确操作语义和程序组合定理 |
| `AlgSynth/Generic.lean` | 有类型候选语法、原生求值、fold 等价与状态模拟 |
| `algosynth/search_plan.py`、`AlgSynth/SearchPolicy.lean` | 有限 CUDA 策略 schema 与保持筛选结果的定理 |
| `algosynth/meta_search.py` | 实际策略提案、正确性检查、配对计时、晋级规则、日志和断点恢复 |
| `algosynth/calculus.py`、`calculus_search.py`、`native/linear_search.*` | 有限实函数基底、精确导数系统和 CPU/CUDA 整数系数枚举 |
| `algosynth/calculus_proof.py`、`calculus_cli.py`、`lean_environment.py` | 两条实分析定理、搜索/认证分离、Mathlib 环境与产物绑定 |
| `algosynth/math_search.py`、`native/math_search.cu` | 表达式入口、有理系数筛选、SymPy 独立求导检查与搜索重放；不使用 Lean 认证 |
| `math/lakefile.toml` | 可选 Mathlib 依赖；核心模型不依赖该包 |
| `algosynth/proof.py`、`algosynth/structured_proof.py`、`AlgSynth/Audit.lean` | 生成证书、编译参考程序、检查定理依赖 |
| `algosynth/cli.py`、`algosynth/loop_cli.py`、`algosynth/generic_cli.py` | 有限预算、候选选择、产物绑定和复查 |

新增操作时先规定位宽、溢出、输入与可观察状态，再同步 Lean 模型、CPU/CUDA 解释和汇编 lowering，用边界与随机语料进行跨实现检查。新增复杂算法时先提供正确的输入适配、候选语法和参考规格，再决定是否值得编写专门 GPU 求值器。这样每一次扩展都有明确的语义目标和可复查结果。
