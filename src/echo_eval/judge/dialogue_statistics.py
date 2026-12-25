"""Shared dialogue timing statistics on validated samples."""
import math


def percentile(ordered, fraction):
    """Inclusive linear interpolation, matching the web task summaries."""
    if not ordered:
        return None
    pos = (len(ordered) - 1) * fraction
    lower = math.floor(pos)
    return ordered[lower] + (ordered[math.ceil(pos)] - ordered[lower]) * (pos - lower)


def statistics(samples):
    values = sorted(n for n in samples if type(n) in (int, float) and math.isfinite(n) and n >= 0)
    return dict(count=len(values), mean=sum(values)/len(values) if values else None,
                p50=percentile(values, .5), p90=percentile(values, .9))
