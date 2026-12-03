"""The split check, and ranges for the difference between two groups."""

from dataclasses import dataclass

import numpy as np
from scipy.stats import chisquare, ttest_ind
from statsmodels.stats.proportion import confint_proportions_2indep


@dataclass(frozen=True)
class Range:
    """Treatment minus control. low and high are None if no range can be worked out."""

    control: float | None
    treatment: float | None
    difference: float | None
    low: float | None
    high: float | None


def split_p_value(counts: dict, split: dict) -> float:
    """Chi-square test: do the user counts fit the planned split?"""
    groups = list(split)
    observed = np.array([counts.get(g, 0) for g in groups], dtype=float)
    expected = np.array([split[g] for g in groups]) * observed.sum()
    return float(chisquare(observed, expected).pvalue)


def yes_no_range(x_control, n_control, x_treatment, n_treatment, alpha) -> Range:
    """Two proportions: the plain (Wald) range for the difference."""
    if min(n_control, n_treatment) < 1:
        return Range(None, None, None, None, None)
    p_c, p_t = x_control / n_control, x_treatment / n_treatment
    # If neither group varies at all, the formula would claim perfect certainty.
    if p_c in (0, 1) and p_t in (0, 1):
        return Range(p_c, p_t, p_t - p_c, None, None)
    low, high = confint_proportions_2indep(
        x_treatment, n_treatment, x_control, n_control,
        method="wald", compare="diff", alpha=alpha,
    )
    return Range(p_c, p_t, p_t - p_c, float(low), float(high))


def number_range(control, treatment, alpha) -> Range:
    """Two averages: Welch's t-test, which does not assume equal spread."""
    if min(len(control), len(treatment)) < 2:
        return Range(None, None, None, None, None)
    m_c, m_t = float(np.mean(control)), float(np.mean(treatment))
    if np.ptp(control) == 0 and np.ptp(treatment) == 0:
        return Range(m_c, m_t, m_t - m_c, None, None)
    ci = ttest_ind(treatment, control, equal_var=False).confidence_interval(1 - alpha)
    return Range(m_c, m_t, m_t - m_c, float(ci.low), float(ci.high))
