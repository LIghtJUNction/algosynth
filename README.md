# AlgoSynth

暴力枚举汇编候选，用 Lean 检查正确性，再测量实际运行时间。支持优化参考算法、从输入输出样例合成程序，以及搜索 Lean 数学证明。

C11 原生枚举器执行搜索，Python 标准库负责调度，Lean 4 直接定义指令语义并检查生成的定理。项目无需第三方 C/Python 包或额外 Lean 库。

| 层 | 实现 | 职责 |
| --- | --- | --- |
| 搜索 | [native/search.c](native/search.c) | 枚举有限操作序列，用样例筛选候选 |
| 证明 | [AlgSynth](AlgSynth) 与 [proof.py](algosynth/proof.py) | 构造精确命题，检查定理与公理依赖 |
| 执行 | [model.py](algosynth/model.py)、[native.py](algosynth/native.py) 与 [oracle_bench.py](algosynth/oracle_bench.py) | 编码汇编、核对原生结果并测量耗时 |

## 构建

当前原生执行目标为 **Linux x86-64**。需要 Python 3.10+、C11 编译器 `cc`、GNU 汇编/链接工具、Make，以及包含 `lake` 的 Lean 工具链。仓库固定使用 Lean **4.36.0**；[Elan](https://lean-lang.org/doc/reference/latest/Build-Tools-and-Distribution/Managing-Toolchains-with-Elan/) 根据 `lean-toolchain` 选择版本。

```sh
git clone https://github.com/LIghtJUNction/algosynth.git
cd algosynth
make
lake build
make check
./bin/algosynth --help
```

`make` 构建原生搜索器，`lake build` 构建语义与证明审计库，`make check` 运行完整测试。CLI 也会按需构建。Lake 不在 PATH 时，可设置 `ALGOSYNTH_LAKE=/absolute/path/to/lake`；Make 使用 `LAKE=/absolute/path/to/lake`。

## 输入契约

候选实现纯函数 `uint64_t algorithm(uint64_t x, uint64_t y)`。输入位于 `%rdi/%rsi`，输出位于 `%rax`；算术按模 `2^64` 计算，移位量取低 6 位。比较对象是函数返回值，标志寄存器和 `%r11` 属于调用方可覆盖状态。

| 参考输入 | 接入方式 | 正确性证据 |
| --- | --- | --- |
| GNU as AT&T 汇编 | `optimize FILE.s --format asm` | 候选与已建模函数的全输入返回值等价 |
| 任意语言的可执行参考算法 | `optimize EXECUTABLE --format oracle` | 实际参考输出形成样例约束；可附加 Lean 规格 |
| Lean 参考函数 | `optimize FILE.lean --format lean` | 候选与 Lean 定义的全输入等价 |
| 输入输出 JSON | `synth EXAMPLES.json` | 所列样例全部成立；可附加 Lean 规格 |

任意参考算法可通过适配器接入上述输入输出契约。候选空间当前限定为一个累加器、两个固定输入、常量及 31 种操作码构成的直线程序；循环、内存结构和多返回值需要先明确对应模型。搜索结果受候选语法与预算限制。

汇编入口严格解析单个纯函数，支持 64 位复制、加减乘、位运算、立即数移位/旋转、四类 LEA、`incq/decq/nop`。`%rax` 必须先初始化并以 `ret` 返回；未支持的指令、访存、调用、跳转或指令后的额外函数会返回带位置的错误。大立即数可通过紧邻的 `%r11` 装载使用。

## 优化已有汇编

```sh
./bin/algosynth optimize examples/affine.s --out build/affine --operations add,lea
./bin/algosynth verify build/affine
```

示例参考函数计算 `x + 8*y`。引擎搜索候选、检查 Lean 等价定理、编译执行并比较原函数与候选的耗时。每次运行使用新的或空的 `--out` 目录；已有结果不会被覆盖。

## 从样例合成

```sh
./bin/algosynth synth examples/xor.json --out build/xor --operations xor
./bin/algosynth verify build/xor
```

样例是包含 `x`、`y`、`out` 的非空 JSON 数组，最多 4096 行。数值可为整数、十进制字符串或 `0x` 字符串，大整数建议使用字符串。

```json
[
  {"x": "0", "y": "0", "out": "0"},
  {"x": "3", "y": "5", "out": "6"},
  {"x": "18446744073709551615", "y": "1", "out": "18446744073709551614"}
]
```

同一输入的矛盾输出、浮点数、布尔值和越界数值会被拒绝。样例证书证明这些具体约束；多个算法可能满足同一组样例。提供 `--spec Reference.lean` 后，会先核对样例，再尝试证明与规格的全输入等价。

## 接入其他语言与 Lean

oracle 从标准输入逐行读取两个十进制 uint64，向标准输出逐行写入一个十进制 uint64；诊断信息写到标准错误。`.py` 文件自动通过当前 Python 运行，其他路径直接作为可执行程序启动。可参考 [examples/oracle.py](examples/oracle.py)。

```sh
./bin/algosynth optimize examples/oracle.py --format oracle \
  --spec examples/Reference.lean --operations xor,add --out build/oracle
./bin/algosynth verify build/oracle
```

Lean 规格提供顶层 `reference` 定义，例如：

```lean
import Std
def reference (x y : BitVec 64) : BitVec 64 := (x ^^^ y) + 7
```

```sh
./bin/algosynth optimize examples/Reference.lean --format lean \
  --operations xor,add --out build/lean
./bin/algosynth verify build/lean
```

Lean 输入可直接求值、参与等价证明，并编译成原生参考程序进行端到端基准。外部 oracle 附加规格时，定理证明候选与 Lean 规格等价；报告单独记录 oracle 与规格的样例对应关系。任意外部程序与规格的全输入关系仍需独立证明。

## 搜索数学证明

```sh
./bin/algosynth prove examples/Statement.lean --goal Goal.statement \
  --max-depth 2 --max-attempts 100 --timeout 30 --out build/proof
./bin/algosynth verify build/proof
```

`prove` 按长度枚举 `rfl`、`simp_all`、`omega`、`decide +kernel`、`bv_decide`、`intros`、`constructor`、`assumption` 的 `<;>` 组合，展开指定命题并检查生成的定理。默认最多两层、100 次尝试、30 秒搜索和每次 10 秒证明预算。成功返回证明脚本与公理清单；预算结束返回 `unknown` 及终止原因。

## 搜索范围与预算

原生搜索按程序长度、操作池顺序枚举，包括长度为零的恒等程序。它不使用语义剪枝或固定替换规则表。匹配样例的候选收集后，按实际生成指令数排序，再逐个证明和测量；较短程序不自动获得“更快”的状态。

| `synth/optimize` 参数 | 默认值 | 作用 |
| --- | --- | --- |
| `--max-length` | `3` | 候选最多包含的逻辑操作数，允许 `0..16` |
| `--max-candidates` | `1000000` | 实际枚举候选数量上限 |
| `--timeout` | `30` | 原生枚举时间预算，单位秒 |
| `--max-matches` | `32` | 收集到多少个样例命中后停止枚举 |
| `--max-proofs` | `16` | 最多对多少个命中候选尝试证明 |
| `--proof-timeout` | `30` | 每份 Lean 证书的时间预算，单位秒 |

`--constants`、`--shifts` 和 `--operations` 调整有限操作池。`--operations` 接受具体操作名或 `add/mul/xor/lea` 等族名；完整名称见 [model.py](algosynth/model.py) 的 `OP_NAMES`。`--grammar FILE.json` 可直接提供操作池，例如 `[ {"code": 13, "arg": 0}, {"code": 5, "arg": 7} ]` 分别表示 `xor_y` 与 `add_const 7`。

报告记录实际候选数、完整操作池和 `exhausted/candidate_limit/timeout/match_limit`。`exhausted` 表示枚举完指定有限空间；任何预算结束都不意味着任意算法空间无解。构建、参考求值、证明和基准分别计时，不计入枚举的 `--timeout`。

## 证明覆盖什么

| 报告字段 | 含义 |
| --- | --- |
| `proof.scope: examples` | `decide +kernel` 检查记录的全部样例 |
| `proof.scope: all_inputs` | 对所有两个 64 位输入，候选与已建模参考函数或 Lean 规格返回值相同 |
| `proof.trust: lean_kernel` | 本次证明采用 Lean 内核可检查的证明路径 |
| `proof.trust: lean_kernel_and_native_compiler` | 本次 `bv_decide` 反射检查还依赖 Lean 原生编译工具链 |

[AlgSynth/Model.lean](AlgSynth/Model.lean) 定义每条操作与程序执行，证书绑定确切的候选操作列表和参考定义。[Audit.lean](AlgSynth/Audit.lean) 要求定理已进入内核检查环境，允许标准公理 `propext`、`Classical.choice`、`Quot.sound`，并核对 `bv_decide` 原生验证公理的名称、类型和封闭安全验证定义。`sorryAx`、任意新公理或不符的原生公理会被拒绝。每次实际依赖写入 `proof.axioms`，并保持 `debug.skipKernelTC=false`。

正式证明覆盖 Lean 程序语义。Python 编码器、GNU 汇编器和最终机器码通过边界输入、固定随机语料及原生执行交叉检查；当前交付不包含从机器码到 Lean 模型的完整形式化编译器证明。Lean 官方说明见 [Validating a Lean Proof](https://lean-lang.org/doc/reference/latest/ValidatingProofs/) 和 [BVDecide API](https://lean-lang.org/doc/api/Lean/Elab/Tactic/BVDecide.html)。

## 性能怎么测

| `benchmark.mode` | 测量内容 |
| --- | --- |
| `native_function_calls` | 直接执行原始汇编与候选函数；计入相同的 C 循环/调用开销，排除编译和 Python 调度 |
| `end_to_end_stdio` | 可执行 oracle 或编译后的 Lean 参考程序与候选；计入进程启动、输入传输、计算和输出捕获 |

两端使用相同输入分布，先预热，再交替测量；结果校验贯穿测量，支持的系统上临时绑定同一 CPU 并恢复原亲和性。报告保留每轮纳秒/调用、中位数、配对结果和加速比。中位耗时至少下降 3% 且多数配对轮次更快时，才设置 `measured_faster=true`。

默认 7 轮；原生函数每轮 100 万次调用，oracle 每轮重复输入集 128 次、单进程超时 10 秒。通过 `--benchmark-runs`、`--benchmark-iterations`、`--oracle-repeats`、`--oracle-timeout` 调整，或用 `--no-benchmark` 仅完成证明与原生结果检查。两种测量的开销范围不同，应按报告中的模式解释结果。

## 产物与复查

成功的算法搜索输出 `candidate.s`、`Certificate.lean`、`examples.json`、`proof.log` 和 `report.json`；有参考源码时一并保留。数学证明输出证书、输入命题和报告。

`verify DIR` 检查记录文件及 Lean 模型的散列值，重建并比对证书与汇编，再执行 Lean 检查和原生样例检查。它验证这些产物的一致性与正确性；重新检查外部 oracle 或重新测量性能时，应再次运行 `optimize`。退出码 `0` 表示获得已验证结果，`1` 表示预算内未获得结果，`2` 表示输入、环境或执行错误。

## Python 接口

在仓库根目录直接导入，无需安装 Python 包：

```python
from algosynth.model import Op, emit_assembly
from algosynth.search import search

pool = [Op(13), Op(5, 7)]
samples = [(0, 0, 7), (3, 5, 13), ((1 << 64) - 1, 0, 6)]
matches, stop = search(pool, samples, max_length=2, max_candidates=1000,
                       timeout=5, max_matches=8)
print(stop)
if matches:
    print(emit_assembly(matches[0][0]))
```

底层 `search` 返回样例命中和终止记录，完整认证流程由 CLI 的证明、原生检查与报告层完成。修改操作模型时，同步 C 枚举器、Python 解释/编码器和 Lean 定义，并运行 `make check`。

## 配套技能与来源

[algosynth-skills](https://github.com/LIghtJUNction/algosynth-skills) 提供编码助手工作流、样例检查和证明/基准验收步骤：

```sh
npx skills add https://github.com/LIghtJUNction/algosynth-skills --skill algosynth
```

设计参考了 [asmr-opt](https://github.com/asmrsh/asmr-opt) 对候选搜索、Lean 正确性检查和性能测量的分离；AlgoSynth 为独立实现。源码使用 [MIT License](LICENSE)。
