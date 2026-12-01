"""Cross-sectional descriptive statistics; independent of factor computation."""
import math
import statistics


def describe(rows):
    valid = sorted((r for r in rows if r['value'] is not None), key=lambda r: (r['value'], r['symbol']))
    n = len(valid)
    groups = [[] for _ in range(5)]
    i = 0
    while i < n:
        j = i + 1
        while j < n and valid[j]['value'] == valid[i]['value']:
            j += 1
        # Average ranks for ties; equal values always share a quantile group.
        rank = (i + 1 + j) / 2
        percentile = (rank - .5) / n
        group = min(4, int(percentile * 5))
        for r in valid[i:j]:
            r.update(rank=n + 1 - rank, percentile=percentile, group=group + 1)
            groups[group].append(r['value'])
        i = j
    for r in rows:
        if r['value'] is None:
            r.update(rank=None, percentile=None, group=None)
    values = [r['value'] for r in valid]
    def quantile(p):
        if not values:
            return None
        at = (n - 1) * p
        lo, hi = math.floor(at), math.ceil(at)
        return values[lo] + (values[hi] - values[lo]) * (at - lo)
    bins = []
    if n:
        low, high = values[0], values[-1]
        width = (high - low) / 20 if high != low else 1
        bins = [dict(lower=low+i*width, upper=low+(i+1)*width, count=0) for i in range(20 if high != low else 1)]
        for value in values:
            bins[min(len(bins)-1, int((value-low)/width))]['count'] += 1
    return dict(rows=len(rows), valid=n, missing=len(rows)-n,
                mean=statistics.fmean(values) if n else None,
                std=statistics.pstdev(values) if n else None,
                min=values[0] if n else None, max=values[-1] if n else None,
                p10=quantile(.1), median=quantile(.5), p90=quantile(.9),
                distribution=bins,
                groups=[dict(group=i+1, count=len(v), mean=statistics.fmean(v) if v else None)
                        for i, v in enumerate(groups)])
