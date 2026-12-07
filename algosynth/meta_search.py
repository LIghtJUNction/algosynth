"""Bounded, resumable measurement of this project's own CUDA search strategies."""

from contextlib import contextmanager
import hashlib
import itertools
import json
import math
import os
from pathlib import Path
import platform
import random
import signal
import statistics
import subprocess
import time

from .backend import nvcc_command, select_backend
from .inputs import read_json, unique_object
from .model import MASK, Op, evaluate, program_from_json, program_json
from .process import run as run_process
from .proof import ROOT, axiom_audit, check_certificate
from .search import search
from .search_plan import DEFAULT_PLAN, SearchPlan, THREAD_COUNTS


SCHEMA = "algosynth.meta-search.v1"
ZERO_HASH = "0" * 64
POLICY_THEOREMS = ("fullSamples_eq_shortCircuit", "shortCircuit_reverse",
                   "accepts_eq", "filter_keeps_order", "bounded_matches")


class BudgetExpired(Exception):
    pass


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def object_hash(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def file_hash(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def atomic_json(path, value):
    path = Path(path)
    temporary = path.with_name(path.name + ".tmp")
    with temporary.open("w") as output:
        output.write(json.dumps(value, indent=2, ensure_ascii=False, allow_nan=False) + "\n")
        output.flush()
        os.fsync(output.fileno())
    os.replace(temporary, path)


class Journal:
    """A hash-chained measurement log; checkpoints can be recovered after a crash."""

    def __init__(self, path, expected_count=0, expected_head=ZERO_HASH):
        self.path = Path(path)
        self.count = 0
        self.head = ZERO_HASH
        self.latest_state = None
        observed_head = ZERO_HASH if expected_count == 0 else None
        if self.path.exists():
            with self.path.open("rb") as source:
                valid_end = 0
                while True:
                    line = source.readline()
                    if not line:
                        break
                    if not line.endswith(b"\n"):
                        # An interrupted append is retained separately, never treated
                        # as a completed observation or a successful trial.
                        with self.path.with_name("history.partial.jsonl").open("ab") as partial:
                            partial.write(line + b"\n")
                        with self.path.open("r+b") as repair:
                            repair.truncate(valid_end)
                        break
                    row = json.loads(line, object_pairs_hook=unique_object)
                    if not isinstance(row, dict) or set(row) != {"sequence", "previous", "event", "sha256"}:
                        raise ValueError("invalid meta-search history record")
                    payload = {key: row[key] for key in ("sequence", "previous", "event")}
                    if (row["sequence"] != self.count + 1 or row["previous"] != self.head or
                            row["sha256"] != object_hash(payload)):
                        raise ValueError("meta-search history hash chain changed")
                    self.count += 1
                    self.head = row["sha256"]
                    if self.count == expected_count:
                        observed_head = self.head
                    if row["event"].get("type") == "checkpoint":
                        self.latest_state = row["event"]["state"]
                    valid_end = source.tell()
        if expected_count > self.count or observed_head != expected_head:
            raise ValueError("checkpoint does not match the recorded measurement history")

    def append(self, event):
        payload = {"sequence": self.count + 1, "previous": self.head, "event": event}
        digest = object_hash(payload)
        with self.path.open("a") as output:
            output.write(canonical({**payload, "sha256": digest}) + "\n")
            output.flush()
            os.fsync(output.fileno())
        self.count += 1
        self.head = digest
        return self.count


def save_checkpoint(directory, state, journal):
    snapshot = {key: value for key, value in state.items() if key not in ("history_count", "history_head")}
    journal.append({"type": "checkpoint", "state": snapshot})
    state["history_count"], state["history_head"] = journal.count, journal.head
    # The journal snapshot precedes both files, so either interrupted replacement
    # can be recovered without losing an already recorded promotion.
    atomic_json(directory / "best-plan.json", state["incumbent"])
    atomic_json(directory / "checkpoint.json", state)


def _rotate(value, count):
    return ((value << count) | (value >> (64 - count))) & MASK


def make_suite(candidates):
    """Fixed synthetic acceptance tasks, not a distribution of all algorithms."""
    def rows(seed, count, diagonal, shift):
        rng = random.Random(seed)
        result = []
        for index in range(count):
            x = rng.getrandbits(64)
            y = x if index < diagonal else rng.getrandbits(64)
            expected = ((x ^ y) * ((x + y) | 1) + _rotate(x, shift) - _rotate(y, shift)) & MASK
            result.append([x, y, expected])
        return result

    arithmetic = [Op(0), Op(1), Op(3), Op(4), Op(6), Op(7), Op(9), Op(10)]
    mixed = [Op(0), Op(1), Op(3), Op(4), Op(12), Op(13), Op(16), Op(19)]
    tasks = [
        {"name": "train_random_words", "split": "train", "grammar": program_json(mixed),
         "samples": rows(0x51A10, 64, 0, 17), "max_length": 16,
         "max_candidates": candidates, "max_matches": 16},
        {"name": "train_late_discriminators", "split": "train", "grammar": program_json(arithmetic),
         "samples": rows(0x51A11, 96, 88, 17), "max_length": 16,
         "max_candidates": candidates, "max_matches": 16},
        {"name": "holdout_mixed_words", "split": "holdout", "grammar": program_json([*mixed, Op(5, 7)]),
         "samples": rows(0xA110D, 80, 32, 11), "max_length": 16,
         "max_candidates": candidates, "max_matches": 16},
        {"name": "holdout_small_cold_start", "split": "holdout", "grammar": program_json([Op(0), Op(5, 1), Op(13)]),
         "samples": [[0, 0, 0], [1, 7, 1], [MASK, 13, MASK], [1 << 63, 5, 1 << 63]],
         "max_length": 3, "max_candidates": min(candidates, 257), "max_matches": 1},
    ]
    return {"schema": "algosynth.meta-suite.v1", "candidates": candidates,
            "scope": "fixed_synthetic_search_acceptance_tasks", "tasks": tasks}


def validation_tasks():
    return [
        {"name": "validation_prefix_budget", "split": "validation",
         "grammar": program_json([Op(0), Op(5, 1), Op(13)]),
         "samples": [[0, 9, 100], [MASK, 0, 123]],
         "max_length": 3, "max_candidates": 13, "max_matches": 100},
        {"name": "validation_match_order", "split": "validation",
         "grammar": program_json([Op(0), Op(0)]), "samples": [[1, 2, 1], [7, 13, 7]],
         "max_length": 3, "max_candidates": 5, "max_matches": 2},
    ]


def policy_source():
    source = "import AlgSynth.SearchPolicy\nimport AlgSynth.Audit\nimport Lean.Elab.Command\n"
    source += "set_option debug.skipKernelTC false\n"
    return source + "".join(axiom_audit("AlgSynth.SearchPolicy." + name) for name in POLICY_THEOREMS)


def audit_policy(directory, timeout):
    source = policy_source()
    checked = check_certificate(source, directory / "Policy.lean", timeout)
    (directory / "policy-proof.log").write_text(checked["log"])
    if not checked["verified"]:
        raise ValueError("Lean rejected the search-policy invariance proof:\n" + checked["log"])
    return {key: value for key, value in checked.items() if key != "log"}


def fingerprint(suite, cpu):
    paths = ["AlgSynth.lean", "lean-toolchain", "lakefile.toml", "native/search.c",
             "native/search_cuda.cu", "native/cuda_probe.cu", "algosynth/backend.py",
             "algosynth/search.py", "algosynth/search_plan.py", "algosynth/meta_search.py",
             "algosynth/model.py", "algosynth/process.py", "algosynth/proof.py", "algosynth/inputs.py"]
    paths += [str(path.relative_to(ROOT)) for path in sorted((ROOT / "AlgSynth").glob("**/*.lean"))]
    selection = select_backend("cuda")
    compiler = run_process([nvcc_command(), "--version"], capture_output=True, text=True, timeout=20, check=True)
    return {"sources": {name: file_hash(ROOT / name) for name in paths},
            "suite_sha256": object_hash(suite),
            "strategy_schema": {"version": 1, "batch_powers": [0, 22], "threads": list(THREAD_COUNTS),
                                "check_mode": ["early_exit", "full_samples"], "sample_order": ["original", "reverse"]},
            "device": selection["device"], "nvcc_version": compiler.stdout.strip(),
            "host": platform.node(), "machine": platform.machine(), "cpu_affinity": cpu}


@contextmanager
def cpu_affinity(preferred=None):
    previous = None
    selected = None
    try:
        if hasattr(os, "sched_getaffinity") and hasattr(os, "sched_setaffinity"):
            available = os.sched_getaffinity(0)
            selected = min(available) if preferred is None else preferred
            if selected not in available:
                raise ValueError("the checkpoint's measurement CPU is unavailable")
            os.sched_setaffinity(0, {selected})
            previous = available
        elif preferred is not None:
            raise ValueError("the checkpoint requires CPU affinity support")
        yield selected
    finally:
        if previous is not None:
            os.sched_setaffinity(0, previous)


@contextmanager
def wall_timeout(seconds):
    if seconds <= 0:
        raise BudgetExpired("meta-search wall budget expired")
    if not hasattr(signal, "setitimer"):
        raise ValueError("bounded CUDA meta-search requires POSIX interval timers")
    previous_handler = signal.getsignal(signal.SIGALRM)
    previous_timer = signal.getitimer(signal.ITIMER_REAL)
    started = time.monotonic()

    def expire(_signum, _frame):
        raise BudgetExpired("meta-search wall budget expired during a search call")

    signal.signal(signal.SIGALRM, expire)
    signal.setitimer(signal.ITIMER_REAL, seconds)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous_handler)
        if previous_timer[0]:
            signal.setitimer(signal.ITIMER_REAL,
                             max(0.000001, previous_timer[0] - (time.monotonic() - started)), previous_timer[1])


def normalize_result(task, found, done, plan=None):
    maximum = task["max_candidates"]
    tested = done.get("tested")
    consumed = done.get("consumed", tested)
    if (type(tested) is not int or type(consumed) is not int or
            not 0 <= consumed <= tested <= maximum or done.get("matches") != len(found)):
        raise ValueError("search violated candidate, match or consumed-count bounds")
    if plan is not None:
        if (done.get("backend_selection", {}).get("selected") != "cuda" or
                done.get("selected_plan") != plan.to_json() or
                done.get("device_evaluated") != tested or
                done.get("speculative_evaluations") != tested - consumed):
            raise ValueError("CUDA search changed the requested plan or speculative accounting")
        checks, failures = done.get("sample_evaluations"), done.get("sample_mismatches")
        if (type(checks) is not int or type(failures) is not int or
                not tested <= checks <= tested * len(task["samples"]) or not 0 <= failures <= checks):
            raise ValueError("invalid native sample-screening work counts")
        if plan.check_mode == "full_samples" and checks != tested * len(task["samples"]):
            raise ValueError("full_samples did not evaluate every sample")
        if plan.check_mode == "early_exit" and failures > tested:
            raise ValueError("early_exit evaluated samples after the first mismatch")
    reason = done.get("reason")
    if reason not in ("exhausted", "candidate_limit", "match_limit", "timeout"):
        raise ValueError("unknown native search termination reason")
    grammar = program_from_json(task["grammar"])
    ordered = []
    previous = 0
    for program, record in found:
        indices = record.get("indices")
        if (not isinstance(indices, list) or len(indices) > task["max_length"] or
                any(type(index) is not int or not 0 <= index < len(grammar) for index in indices)):
            raise ValueError("search returned invalid candidate indices")
        position = 0
        for index in indices:
            position = position * len(grammar) + index
        rank = sum(len(grammar) ** length for length in range(len(indices))) + position + 1
        if record.get("tested") != rank or not previous < rank <= consumed:
            raise ValueError("search omitted or reordered a reported candidate ordinal")
        if list(program) != [grammar[index] for index in indices]:
            raise ValueError("decoded candidate differs from its grammar indices")
        if not all(evaluate(program, x, y) == expected for x, y, expected in task["samples"]):
            raise ValueError("CUDA returned a candidate that fails the Python semantics")
        ordered.append({"indices": indices, "tested": rank})
        previous = rank
    if len(ordered) > task["max_matches"]:
        raise ValueError("search exceeded its match budget")
    return {"matches": ordered, "reason": reason, "consumed": consumed}


def cpu_oracles():
    result = {}
    for task in validation_tasks():
        found, done = search(program_from_json(task["grammar"]), task["samples"], task["max_length"],
                             task["max_candidates"], 20, task["max_matches"], backend="cpu")
        result[task["name"]] = normalize_result(task, found, done)
    return result


def invoke(task, plan, deadline, journal, trial, phase, round_index, role):
    remaining = deadline - time.monotonic()
    started = time.perf_counter_ns()
    found, done = None, None
    try:
        with wall_timeout(remaining):
            found, done = search(program_from_json(task["grammar"]), task["samples"], task["max_length"],
                                 task["max_candidates"], max(0.001, remaining), task["max_matches"],
                                 backend="cuda", plan=plan)
        elapsed = time.perf_counter_ns() - started
        transcript = normalize_result(task, found, done, plan)
    except BudgetExpired:
        journal.append({"type": "measurement", "trial": trial, "phase": phase, "round": round_index,
                        "task": task["name"], "role": role, "plan": plan.to_json(), "complete": False,
                        "reason": "parent_deadline", "elapsed_ns": time.perf_counter_ns() - started,
                        "native_counts": "unknown_due_to_interruption"})
        raise
    except Exception as error:
        journal.append({"type": "measurement", "trial": trial, "phase": phase, "round": round_index,
                        "task": task["name"], "role": role, "plan": plan.to_json(), "complete": False,
                        "reason": "search_or_validation_error", "error": str(error),
                        "elapsed_ns": time.perf_counter_ns() - started,
                        "native": done, "returned_matches": None if found is None else [row for _, row in found]})
        raise
    event = {"type": "measurement", "trial": trial, "phase": phase, "round": round_index,
             "task": task["name"], "role": role, "plan": plan.to_json(), "elapsed_ns": elapsed,
             "complete": transcript["reason"] != "timeout", "transcript": transcript,
             "native": {key: value for key, value in done.items() if key != "backend_selection"}}
    sequence = journal.append(event)
    if transcript["reason"] == "timeout":
        raise BudgetExpired("native search stopped before completing the fixed workload")
    return {"elapsed_ns": elapsed, "transcript": transcript, "event": sequence}


def compare_rounds(rounds):
    if len(rounds) < 3:
        raise ValueError("at least three complete paired rounds are required")
    baseline = [row["baseline_ns"] for row in rounds]
    candidate = [row["candidate_ns"] for row in rounds]
    if any(type(value) is not int or value <= 0 for value in (*baseline, *candidate)):
        raise ValueError("paired timing must contain positive integer nanoseconds")
    before, after = statistics.median(baseline), statistics.median(candidate)
    wins = sum(new < old for old, new in zip(baseline, candidate))
    return {"baseline_ns": baseline, "candidate_ns": candidate, "baseline_median_ns": before,
            "candidate_median_ns": after, "speedup": before / after, "paired_wins": wins,
            "measured_faster": after <= before * 0.97 and wins > len(rounds) // 2,
            "minimum_time_reduction_fraction": 0.03}


def promotion_decision(training, holdout):
    train = compare_rounds(training)
    if not train["measured_faster"]:
        return {"promote": False, "reason": "training_did_not_improve", "training": train}
    if len(holdout) != len(training):
        raise ValueError("a promotion requires all training and holdout paired rounds")
    held = compare_rounds(holdout)
    task_names = [row["task"] for row in holdout[0]["tasks"]]
    per_task = {}
    for name in task_names:
        rows = [next(item for item in row["tasks"] if item["task"] == name) for row in holdout]
        before = statistics.median(row["baseline_ns"] for row in rows)
        after = statistics.median(row["candidate_ns"] for row in rows)
        per_task[name] = {"baseline_median_ns": before, "candidate_median_ns": after,
                          "ratio": after / before, "within_regression_limit": after <= before * 1.05}
    combined = compare_rounds([{"baseline_ns": left["baseline_ns"] + right["baseline_ns"],
                                "candidate_ns": left["candidate_ns"] + right["candidate_ns"]}
                               for left, right in zip(training, holdout)])
    safe = (held["candidate_median_ns"] <= held["baseline_median_ns"] * 1.03 and
            all(row["within_regression_limit"] for row in per_task.values()))
    return {"promote": bool(safe and combined["measured_faster"]),
            "reason": "measured_improvement" if safe and combined["measured_faster"] else "holdout_or_combined_gate_failed",
            "training": train, "holdout": held, "holdout_tasks": per_task, "combined": combined,
            "holdout_total_regression_limit": 0.03, "holdout_per_task_regression_limit": 0.05}


def paired_round(tasks, incumbent, candidate, deadline, journal, trial, phase, index):
    rows = []
    for task_index, task in enumerate(tasks):
        roles = ("baseline", "candidate") if (index + task_index + trial) % 2 == 0 else ("candidate", "baseline")
        observed = {}
        for role in roles:
            observed[role] = invoke(task, incumbent if role == "baseline" else candidate,
                                    deadline, journal, trial, phase, index, role)
        if observed["baseline"]["transcript"] != observed["candidate"]["transcript"]:
            raise ValueError("strategy changed the completed search transcript on " + task["name"])
        rows.append({"task": task["name"], "baseline_ns": observed["baseline"]["elapsed_ns"],
                     "candidate_ns": observed["candidate"]["elapsed_ns"],
                     "baseline_event": observed["baseline"]["event"], "candidate_event": observed["candidate"]["event"]})
    return {"round": index, "tasks": rows, "baseline_ns": sum(row["baseline_ns"] for row in rows),
            "candidate_ns": sum(row["candidate_ns"] for row in rows)}


def next_round(state):
    used = set(state["used_batch_powers"])
    if not used:
        powers = [12, 16, 20]
    else:
        center = state["incumbent"]["batch_size"].bit_length() - 1
        powers = sorted(set(range(23)) - used, key=lambda power: (abs(power - center), -power))[:3]
    if not powers:
        return None
    plans = [SearchPlan(batch_size=1 << power, threads=threads, check_mode=mode, sample_order=order).to_json()
             for power, threads, mode, order in itertools.product(
                 powers, THREAD_COUNTS, ("early_exit", "full_samples"), ("original", "reverse"))]
    plans.sort(key=lambda plan: (sum(plan[key] != state["incumbent"][key] for key in plan),
                                plan["batch_size"], plan["threads"], plan["check_mode"], plan["sample_order"]))
    state["used_batch_powers"] = sorted(used | set(powers))
    return {"number": state["rounds_completed"], "plans": plans, "cursor": 0}


def _validate_arguments(args):
    for name in ("rounds", "max_trials", "runs", "candidates"):
        if type(getattr(args, name)) is not int:
            raise ValueError(f"{name} must be an integer")
    if not 1 <= args.rounds <= 1000 or not 0 <= args.max_trials <= 10000 or not 3 <= args.runs <= 31:
        raise ValueError("self-search requires rounds 1..1000, max-trials 0..10000 and runs 3..31")
    if not 1 <= args.candidates <= MASK:
        raise ValueError("self-search candidates must be a positive uint64")
    if not math.isfinite(args.timeout) or not 0 <= args.timeout <= 86400:
        raise ValueError("self-search timeout must be finite and in 0..86400 seconds")


def _validate_state(state, expected, config):
    if state.get("schema") != SCHEMA or state.get("fingerprint") != expected or state.get("config") != config:
        raise ValueError("checkpoint source, tasks, strategy schema, hardware or run configuration changed")
    SearchPlan.from_json(state["incumbent"])
    for key in ("rounds_completed", "trials_started", "trials_completed", "promotions_total"):
        if type(state.get(key)) is not int or state[key] < 0:
            raise ValueError("invalid checkpoint counters")
    if state.get("pending") is not None:
        pending = state["pending"]
        SearchPlan.from_json(pending["plan"])
        if pending["incumbent"] != state["incumbent"] or pending["runs"] != config["runs"]:
            raise ValueError("incomplete trial is bound to a different incumbent or repeat count")
    current = state.get("current_round")
    if current is not None:
        if type(current.get("cursor")) is not int or not 0 <= current["cursor"] <= len(current["plans"]):
            raise ValueError("invalid strategy cursor")
        for plan in current["plans"]:
            SearchPlan.from_json(plan)


def run(args):
    from . import __version__
    from .cli import new_output
    _validate_arguments(args)
    started = time.monotonic()
    resumed = bool(args.resume)
    directory = Path(args.resume).resolve() if resumed else new_output(args.out)
    stored = read_json(directory / "checkpoint.json") if resumed else None
    config = {"candidates": args.candidates, "runs": args.runs}
    suite = make_suite(args.candidates)
    recovered = False
    with cpu_affinity(stored["fingerprint"]["cpu_affinity"] if stored else None) as cpu:
        observed_fingerprint = fingerprint(suite, cpu)
        if resumed:
            if read_json(directory / "suite.json") != suite:
                raise ValueError("saved task suite differs; resume requires the original --candidates and --runs")
            journal = Journal(directory / "history.jsonl", stored["history_count"], stored["history_head"])
            recovered = journal.count != stored["history_count"]
            state = journal.latest_state if recovered and journal.latest_state is not None else stored
            _validate_state(state, observed_fingerprint, config)
            if not recovered and read_json(directory / "best-plan.json") != state["incumbent"]:
                raise ValueError("best-plan.json differs from the measured checkpoint incumbent")
            if state["validation_oracles"] != cpu_oracles():
                raise ValueError("CPU validation oracle differs from the saved checkpoint")
        else:
            atomic_json(directory / "suite.json", suite)
            journal = Journal(directory / "history.jsonl")
            state = {"schema": SCHEMA, "fingerprint": observed_fingerprint, "config": config,
                     "incumbent": DEFAULT_PLAN.to_json(), "best_evidence_trial": None,
                     "seen": [object_hash(DEFAULT_PLAN.to_json())], "used_batch_powers": [],
                     "rounds_completed": 0, "trials_started": 0, "trials_completed": 0,
                     "promotions_total": 0, "current_round": None, "pending": None,
                     "validation_oracles": cpu_oracles()}
        proof = audit_policy(directory, getattr(args, "proof_timeout", 30))
        state["policy_proof"] = proof
        if not resumed:
            # Build and initialize before timed trials, then verify the starting
            # implementation against CPU enumeration on exact bounded cases.
            warm_deadline = time.monotonic() + 180
            for task in validation_tasks():
                measured = invoke(task, DEFAULT_PLAN, warm_deadline, journal, 0, "initial_validation", 0, "baseline")
                if measured["transcript"] != state["validation_oracles"][task["name"]]:
                    raise ValueError("default CUDA search differs from the CPU enumeration oracle")
        save_checkpoint(directory, state, journal)
        setup_seconds = time.monotonic() - started
        deadline = time.monotonic() + args.timeout
        initial_rounds, initial_promotions = state["rounds_completed"], state["promotions_total"]
        attempted = 0
        reason = "trial_limit"
        while attempted < args.max_trials:
            if time.monotonic() >= deadline:
                reason = "time_budget"
                break
            if state["rounds_completed"] - initial_rounds >= args.rounds:
                reason = "round_limit"
                break
            if state["current_round"] is None:
                state["current_round"] = next_round(state)
                if state["current_round"] is None:
                    reason = "current_strategy_space_exhausted"
                    break
                save_checkpoint(directory, state, journal)
            current = state["current_round"]
            while current["cursor"] < len(current["plans"]) and object_hash(current["plans"][current["cursor"]]) in state["seen"]:
                current["cursor"] += 1
            if current["cursor"] == len(current["plans"]):
                state["rounds_completed"] += 1
                state["current_round"] = None
                save_checkpoint(directory, state, journal)
                continue
            attempted += 1
            if state["pending"] is None:
                state["trials_started"] += 1
                state["pending"] = {"id": state["trials_started"], "plan": current["plans"][current["cursor"]],
                                    "incumbent": state["incumbent"], "runs": args.runs,
                                    "validated": False, "training": [], "holdout": []}
                journal.append({"type": "trial_started", "trial": state["pending"]["id"],
                                "plan": state["pending"]["plan"], "incumbent": state["incumbent"]})
                save_checkpoint(directory, state, journal)
            pending = state["pending"]
            candidate = SearchPlan.from_json(pending["plan"])
            incumbent = SearchPlan.from_json(pending["incumbent"])
            try:
                if not pending["validated"]:
                    for task in validation_tasks():
                        measured = invoke(task, candidate, deadline, journal, pending["id"], "validation", 0, "candidate")
                        if measured["transcript"] != state["validation_oracles"][task["name"]]:
                            raise ValueError("candidate strategy differs from the CPU enumeration oracle")
                    pending["validated"] = True
                    save_checkpoint(directory, state, journal)
                for phase, split in (("training", "train"), ("holdout", "holdout")):
                    if phase == "holdout" and not compare_rounds(pending["training"])["measured_faster"]:
                        break
                    tasks = [task for task in suite["tasks"] if task["split"] == split]
                    while len(pending[phase]) < pending["runs"]:
                        row = paired_round(tasks, incumbent, candidate, deadline, journal, pending["id"], phase, len(pending[phase]))
                        pending[phase].append(row)
                        # Only complete paired rounds are resumed. An interrupted
                        # round's individual observations stay in history but are
                        # repeated together, never combined into a fabricated pair.
                        save_checkpoint(directory, state, journal)
                decision = promotion_decision(pending["training"], pending["holdout"])
            except (BudgetExpired, subprocess.TimeoutExpired, KeyboardInterrupt) as error:
                reason = ("time_budget" if isinstance(error, BudgetExpired) else
                          "evaluation_timeout" if isinstance(error, subprocess.TimeoutExpired) else "interrupted")
                journal.append({"type": "trial_incomplete", "trial": pending["id"], "reason": str(error) or reason,
                                "complete_training_rounds": len(pending["training"]),
                                "complete_holdout_rounds": len(pending["holdout"]), "retry_on_resume": True})
                save_checkpoint(directory, state, journal)
                break
            except Exception as error:
                decision = {"promote": False, "reason": "trial_rejected", "error": str(error), "error_type": type(error).__name__}
            journal.append({"type": "trial_complete", "trial": pending["id"], "plan": pending["plan"],
                            "incumbent_before": pending["incumbent"], "decision": decision})
            if decision["promote"]:
                state["incumbent"] = pending["plan"]
                state["best_evidence_trial"] = pending["id"]
                state["promotions_total"] += 1
            state["seen"].append(object_hash(pending["plan"]))
            state["trials_completed"] += 1
            state["pending"] = None
            current["cursor"] += 1
            if current["cursor"] == len(current["plans"]):
                state["rounds_completed"] += 1
                state["current_round"] = None
            save_checkpoint(directory, state, journal)
        save_checkpoint(directory, state, journal)
    promotions = state["promotions_total"] - initial_promotions
    report = {"version": __version__, "mode": "self-search", "schema": SCHEMA,
              "status": "measured_improvement" if promotions else "no_measured_improvement",
              "stop_reason": reason, "best_plan": state["incumbent"], "best_evidence_trial": state["best_evidence_trial"],
              "promotions_this_invocation": promotions, "promotions_total": state["promotions_total"],
              "trials_attempted_this_invocation": attempted, "trials_started": state["trials_started"],
              "trials_completed": state["trials_completed"], "rounds_completed": state["rounds_completed"],
              "pending_trial": state["pending"], "resumed": resumed, "checkpoint_recovered": recovered,
              "cpu_affinity": cpu, "backend": "cuda", "device": observed_fingerprint["device"],
              "setup_seconds": setup_seconds, "trial_budget_seconds": args.timeout,
              "elapsed_seconds": time.monotonic() - started, "policy_proof": proof,
              "proof_scope": "sample_predicate_equivalence_and_bounded_ordered_filtering",
              "cuda_assurance": "native_implementation_and_nvcc_driver_hardware_are_trusted; bounded_CPU_differential_checks",
              "timing_scope": "public_search_call_including_backend_probe_process_device_setup_transfers_search_and_JSON",
              "suite_scope": suite["scope"], "universal_performance_claim": False,
              "global_optimality_claim": False, "strategy_space_size": 23 * len(THREAD_COUNTS) * 4,
              "resume_command": f"python -m algosynth self-search --resume {directory} --candidates {args.candidates} --runs {args.runs}",
              "files": {name: file_hash(directory / name) for name in
                        ("checkpoint.json", "suite.json", "history.jsonl", "best-plan.json", "Policy.lean", "policy-proof.log")}}
    atomic_json(directory / "report.json", report)
    print(json.dumps(report, indent=2, ensure_ascii=False))
    return 0 if promotions else 1
