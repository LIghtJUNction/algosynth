"""Finite, validated CUDA execution strategies for the scalar enumerator.

A plan changes how a fixed candidate prefix is evaluated.  It does not change
the grammar, candidate ordering, or the meaning of the candidate budget.
"""

from dataclasses import dataclass


PLAN_FIELDS = frozenset({"version", "batch_size", "threads", "check_mode", "sample_order"})
MAX_BATCH_SIZE = 1 << 22
THREAD_COUNTS = (64, 128, 256, 512)


@dataclass(frozen=True)
class SearchPlan:
    version: int = 1
    batch_size: int = 65536
    threads: int = 256
    check_mode: str = "early_exit"
    sample_order: str = "original"

    def __post_init__(self):
        if type(self.version) is not int or self.version != 1:
            raise ValueError("search plan version must be the integer 1")
        if (type(self.batch_size) is not int or not 1 <= self.batch_size <= MAX_BATCH_SIZE
                or self.batch_size & (self.batch_size - 1)):
            raise ValueError("search plan batch_size must be a power of two from 1 through 2^22")
        if type(self.threads) is not int or self.threads not in THREAD_COUNTS:
            raise ValueError("search plan threads must be 64, 128, 256, or 512")
        if type(self.check_mode) is not str or self.check_mode not in ("early_exit", "full_samples"):
            raise ValueError("search plan check_mode must be early_exit or full_samples")
        if type(self.sample_order) is not str or self.sample_order not in ("original", "reverse"):
            raise ValueError("search plan sample_order must be original or reverse")

    @classmethod
    def from_json(cls, value):
        return plan_from_json(value)

    def to_json(self):
        return {
            "version": self.version,
            "batch_size": self.batch_size,
            "threads": self.threads,
            "check_mode": self.check_mode,
            "sample_order": self.sample_order,
        }


def plan_from_json(value):
    """Read the complete versioned plan object; reject missing or extra fields."""
    if not isinstance(value, dict) or set(value) != PLAN_FIELDS:
        raise ValueError("search plan must contain exactly version, batch_size, threads, check_mode, sample_order")
    return SearchPlan(**value)


def plan_json(plan):
    if not isinstance(plan, SearchPlan):
        raise ValueError("expected a SearchPlan")
    return plan_from_json(plan.to_json()).to_json()


DEFAULT_PLAN = SearchPlan()
