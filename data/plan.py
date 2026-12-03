"""The plan that is fixed before an experiment starts."""

from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class Metric(BaseModel):
    """One thing the experiment measures."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str
    role: Literal["success", "guardrail"]
    kind: Literal["yes_no", "number"]
    event: str  # which event this metric is built from
    good_direction: Literal["up", "down"]
    baseline: float  # expected value in control
    baseline_sd: float | None = None  # spread, number metrics only
    smallest_change: float | None = None  # success: smallest change worth detecting
    limit: float | None = None  # guardrail: how much worse is still acceptable

    @model_validator(mode="after")
    def check_required_fields(self):
        if self.role == "success" and not (self.smallest_change or 0) > 0:
            raise ValueError("a success metric needs smallest_change above 0")
        if self.role == "guardrail" and not (self.limit or 0) > 0:
            raise ValueError("a guardrail needs a limit above 0")
        if self.kind == "number" and not (self.baseline_sd or 0) > 0:
            raise ValueError("a number metric needs baseline_sd above 0")
        if self.kind == "yes_no" and not 0 < self.baseline < 1:
            raise ValueError("a yes/no baseline must be between 0 and 1")
        return self


class Plan(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    start_date: date
    planned_days: int = Field(gt=0)
    planned_users_per_group: int = Field(gt=0)
    split: dict[str, float] = {"control": 0.5, "treatment": 0.5}
    alpha: float = Field(default=0.05, gt=0, lt=1)
    power: float = Field(default=0.8, gt=0, lt=1)
    safety_look_days: tuple[int, ...] = ()
    metrics: tuple[Metric, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def check_consistency(self):
        if set(self.split) != {"control", "treatment"}:
            raise ValueError("split needs exactly control and treatment")
        if min(self.split.values()) <= 0 or abs(sum(self.split.values()) - 1) > 1e-9:
            raise ValueError("split shares must be above 0 and add up to 1")
        if any(not 0 < d < self.planned_days for d in self.safety_look_days):
            raise ValueError("safety look days must fall inside the experiment")
        names = [m.name for m in self.metrics]
        if len(names) != len(set(names)):
            raise ValueError("metric names must be unique")
        return self
