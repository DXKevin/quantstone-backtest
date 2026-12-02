"""Explicit, auditable local market-status confirmations; never infer from missing bars."""
from datetime import date
import json


def confirmed_suspensions(root, start, end, symbols):
    path = root / 'market-status-overrides.json'
    if not path.exists():
        return []
    records = json.loads(path.read_text(encoding='utf-8'))
    selected = []
    for row in records:
        day = date.fromisoformat(row['date'])
        if row['status'] != 'full_day_suspension' or not row.get('reason') or not row.get('confirmed_at'):
            raise ValueError('人工行情核验记录缺少状态、依据或确认时间')
        if start <= day <= end and row['symbol'] in symbols:
            selected.append(dict(row))
    return selected
