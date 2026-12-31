"""Explicit P3 budgets shared across scheduling, execution and combination.

There are no uncalibrated production defaults. Callers supply every limit.
A monotonic clock can be injected to test time boundaries deterministically.
"""
from dataclasses import dataclass
import time
from .model import ModelError, finite


@dataclass(frozen=True)
class ExecutionBudget:
    max_candidates_per_child: int
    max_combinations: int
    max_evaluations: int
    max_seconds: float
    max_downgrades: int

    def __post_init__(self):
        for name in ("max_candidates_per_child", "max_combinations", "max_evaluations", "max_downgrades"):
            value = getattr(self, name)
            if type(value) is not int or value < 0:
                raise ModelError("INVALID_BUDGET", "budget", name, "Supply a nonnegative integer limit")
        if not finite(self.max_seconds) or self.max_seconds < 0:
            raise ModelError("INVALID_BUDGET", "budget", "max_seconds", "Supply a finite nonnegative duration")


class BudgetExceeded(RuntimeError):
    def __init__(self, code, reason):
        self.code, self.reason = code, reason
        super().__init__(code + ": " + reason)


@dataclass(frozen=True)
class BudgetSnapshot:
    evaluations: int
    combinations: int
    downgrades: int
    elapsed_seconds: float
    exhausted_code: str | None
    exhausted_reason: str | None


class BudgetTracker:
    """One run-owned tracker; consumers must not reset the shared deadline."""
    def __init__(self, budget, *, clock=time.monotonic):
        if type(budget) is not ExecutionBudget or not callable(clock):
            raise ModelError("INVALID_BUDGET", "budget", "tracker", "Expected ExecutionBudget and monotonic clock")
        self.budget = budget
        self._clock = clock
        self._started = clock()
        self.evaluations = self.combinations = self.downgrades = 0
        self._exhausted = None

    def exhaust(self, code, reason):
        if self._exhausted is None:
            self._exhausted = BudgetExceeded(code, reason)
        raise self._exhausted

    def check(self):
        if self._exhausted is not None:
            raise self._exhausted
        if self._clock() - self._started >= self.budget.max_seconds:
            self.exhaust("TIME_BUDGET_EXHAUSTED", "The shared scheduling/execution/combination deadline was reached")

    def _consume(self, field, limit_name, code):
        self.check()
        if getattr(self, field) >= getattr(self.budget, limit_name):
            self.exhaust(code, "The explicit " + limit_name + " limit was reached")
        setattr(self, field, getattr(self, field) + 1)

    def consume_evaluation(self):
        self._consume("evaluations", "max_evaluations", "EVALUATION_BUDGET_EXHAUSTED")

    def consume_combination(self):
        self._consume("combinations", "max_combinations", "COMBINATION_BUDGET_EXHAUSTED")

    def consume_downgrade(self):
        self._consume("downgrades", "max_downgrades", "DOWNGRADE_BUDGET_EXHAUSTED")

    def snapshot(self):
        return BudgetSnapshot(self.evaluations, self.combinations, self.downgrades,
                              max(0.0, self._clock() - self._started),
                              None if self._exhausted is None else self._exhausted.code,
                              None if self._exhausted is None else self._exhausted.reason)
