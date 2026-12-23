# Contributing to AlgoSynth

AlgoSynth searches bounded candidate grammars, checks exact semantics or proofs, then separately measures native performance. 贡献请以可复现的输入契约、证明边界和真实测试为依据。

## Build and test

Use Linux x86-64, Python 3.10+, C11 compiler, GNU tools, Make and Lean 4.36.0 (see lean-toolchain). CUDA/nvcc and compatible NVIDIA hardware are optional for GPU search. SymPy is required for the full math checks.

```sh
./bin/algosynth --help
make
lake build
make check
```

Select CPU fixtures before GPU-heavy experiments. Follow math/README.md when a change needs the separate Mathlib environment. Never download full caches or run an unbounded search solely to review documentation.

## Review evidence

Document grammar bounds, exact input/output domain, seed/backend, report status, certificate and trust scope. Distinguish candidate found, Lean kernel proof, SymPy verification, sampled native equivalence and measured faster; these claims require different evidence. Preserve audited proof policy, no new axioms/sorry, and clear resource limits. Provide repeated paired timings and actual sample distributions for optimization; do not infer runtime speed from candidate length or GPU enumeration throughput. Use reproducible synthetic fixtures and keep generated reports/binaries outside Git unless intentionally reviewed.


## Contribution workflow

Use the account-level shared issue and PR templates and submit one focused branch from the default branch. Search existing discussions, state the problem and reproduction, list actual checks and unverified behavior, and keep unrelated changes out of the review. Security-sensitive information belongs in private vulnerability reporting if enabled, or a private maintainer contact; omit credentials and private content.

Contributions must be yours to submit and compatible with the existing [MIT license](LICENSE). Preserve all applicable notices. Human and AI-assisted contributions follow the same evidence and review standard.
