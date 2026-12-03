"""How many users a test needs, and the corrections for several metrics."""

from math import ceil, sqrt

from scipy.stats import norm


def success_alpha(metrics, alpha: float) -> float:
    """With several success metrics, divide alpha by how many there are."""
    return alpha / max(1, sum(m.role == "success" for m in metrics))


def planning_beta(metrics, power: float) -> float:
    """Divide beta by guardrails (+1 if there is a success metric).

    A simplification of Spotify's method: shipping needs all guardrails to pass
    at once, so each one needs more power than the test as a whole.
    """
    guardrails = sum(m.role == "guardrail" for m in metrics)
    has_success = any(m.role == "success" for m in metrics)
    return (1 - power) / max(1, guardrails + has_success)


def users_for_metric(metric, alpha: float, power: float) -> int:
    """Users per group for one metric, with an equal split and a two-sided alpha."""
    z_alpha = norm.ppf(1 - alpha / 2)
    z_power = norm.ppf(power)

    if metric.role == "guardrail":
        # Assume treatment is truly no worse; show it is within the limit.
        if metric.kind == "yes_no":
            variance = metric.baseline * (1 - metric.baseline)
        else:
            variance = metric.baseline_sd**2
        return ceil(2 * variance * (z_alpha + z_power) ** 2 / metric.limit**2)

    change = metric.smallest_change
    if metric.kind == "number":
        return ceil(2 * metric.baseline_sd**2 * (z_alpha + z_power) ** 2 / change**2)

    p1 = metric.baseline
    p2 = p1 + (change if metric.good_direction == "up" else -change)
    if not 0 < p2 < 1:
        raise ValueError(f"{metric.name}: smallest_change takes the rate outside 0 to 1")
    pooled = (p1 + p2) / 2
    top = z_alpha * sqrt(2 * pooled * (1 - pooled)) + z_power * sqrt(
        p1 * (1 - p1) + p2 * (1 - p2)
    )
    return ceil(top**2 / change**2)


def required_users_per_group(metrics, alpha: float, power: float) -> int:
    """The largest number any metric needs."""
    beta = planning_beta(metrics, power)
    a_success = success_alpha(metrics, alpha)
    return max(
        users_for_metric(m, a_success if m.role == "success" else alpha, 1 - beta)
        for m in metrics
    )
