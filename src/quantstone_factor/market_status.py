"""Resolve suspension records used by factor detection."""


def resolve_suspensions(rows, daily_keys, symbols):
    """Missing raw daily bar + an S record is treated as a full-day halt."""
    from collections import defaultdict
    grouped = defaultdict(list)
    for row in rows:
        if row['ts_code'] in symbols:
            grouped[(row['ts_code'], row['trade_date'])].append(row)
    suspensions, conflicts = set(), []
    for key, records in sorted(grouped.items()):
        stops = [r for r in records if r.get('suspend_type') == 'S']
        resumes = any(r.get('suspend_type') == 'R' for r in records)
        if not stops:
            continue
        no_bar = key not in daily_keys
        if no_bar or (not resumes and all(not r.get('suspend_timing') for r in stops)):
            suspensions.add(key)
            if resumes:
                conflicts.append(dict(symbol=key[0], date=str(key[1]),
                    reason='当天日线行情缺失，且同日存在停牌 S 与复牌 R 记录；按全天停牌处理',
                    records=[dict(type=r.get('suspend_type'),timing=r.get('suspend_timing')) for r in records]))
    return suspensions, conflicts
