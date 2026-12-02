from datetime import date
from typing import Literal
from pydantic import BaseModel, Field, field_validator, model_validator


def normalize_folder(value: str) -> str:
    parts = [part.strip() for part in value.replace('\\', '/').split('/') if part.strip()]
    if not parts:
        return '默认目录'
    if any(part in {'.', '..'} for part in parts):
        raise ValueError('因子目录不能包含 . 或 ..')
    return '/'.join(parts)


def normalize_tags(values: list[str]) -> list[str]:
    tags = []
    for value in values:
        tag = value.strip()
        if tag and tag not in tags:
            tags.append(tag)
    if len(tags) > 12:
        raise ValueError('因子标签最多 12 个')
    if any(len(tag) > 24 for tag in tags):
        raise ValueError('单个因子标签最多 24 个字符')
    return tags


TEMPLATE = '''"""从本地 CSV 读取因子值。请配置 input_path 并替换为自己的计算逻辑。
CSV 列：symbol, as_of, available_at, value；时间必须包含时区。
例如：000001.SZ,2026-01-05T09:24:59+08:00,2026-01-05T09:25:00+08:00,1.2
"""
import csv
from datetime import datetime
from zoneinfo import ZoneInfo


def compute(context):
    source = context.params.get("input_path", "")
    if not source:
        raise ValueError("请在参数中设置 input_path，或编写自己的因子计算逻辑")
    batch = []
    with open(source, encoding="utf-8-sig", newline="") as stream:
        for row in csv.DictReader(stream):
            stamp = datetime.fromisoformat(row["as_of"])
            if stamp.utcoffset() is None:
                raise ValueError("as_of 必须包含时区")
            day = stamp.astimezone(ZoneInfo("Asia/Shanghai")).date()
            if context.start <= day <= context.end:
                row["value"] = float(row["value"]) if row["value"] else None
                batch.append(row)
            if len(batch) >= 10000:
                context.emit(batch)
                batch = []
    context.emit(batch)
    context.log("因子计算完成")
'''


class UniverseFilter(BaseModel):
    exclude_st: bool = False
    exclude_bj: bool = False


class TradingSchedule(BaseModel):
    """Daily signal schedule; holding days are measured from the purchase day."""
    entry_day: Literal[0, 1] = 0
    entry_time: str = '09:30'
    exit_time: str = 'vwap'
    holding_days: int = Field(default=1, ge=1, le=252)
    signal_every: int = Field(default=1, ge=1, le=252)

    @field_validator('entry_time', 'exit_time')
    @classmethod
    def trading_time(cls, value, info):
        from datetime import time
        if value == 'vwap' and info.field_name == 'exit_time':
            return value
        try:
            parsed = time.fromisoformat(value)
        except ValueError:
            raise ValueError('时点须为 HH:MM')
        if parsed.second or parsed.microsecond or parsed.tzinfo or value != parsed.strftime('%H:%M'):
            raise ValueError('时点须为 HH:MM')
        if not (time(9,30) <= parsed < time(11,30) or time(13) <= parsed <= time(15)):
            raise ValueError('时点须位于交易时段，午休不支持成交')
        return value

    @property
    def exit_before_entry(self):
        return self.exit_time != 'vwap' and self.exit_time < self.entry_time

    @property
    def capital_batches(self):
        import math
        return max(1, math.ceil((self.holding_days + (not self.exit_before_entry))/self.signal_every))

    @property
    def label(self):
        buy = '当日' if self.entry_day == 0 else '次日'
        sell = '全天均价' if self.exit_time == 'vwap' else self.exit_time
        return f'{buy} {self.entry_time} → 买入后第{self.holding_days}交易日 {sell}；每{self.signal_every}交易日建仓'


class FactorInput(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    description: str = Field(default='', max_length=4000)
    runtime: Literal['python', 'native'] = 'python'
    code: str = Field(default=TEMPLATE, max_length=500000)
    default_detection_schedule: TradingSchedule | None = None
    default_detection_price_limits: bool = True
    preferred_return_label: Literal['close_close', 'next_open_close', 'open_vwap'] = 'close_close'
    universe: UniverseFilter = Field(default_factory=UniverseFilter)
    executable: str = ''
    source_directory: str = ''
    build_command: str = ''
    params: dict = Field(default_factory=lambda: {'input_path': ''})
    display_format: Literal['number', 'percent'] = 'number'
    folder: str = Field(default='默认目录', max_length=120)
    tags: list[str] = Field(default_factory=list)

    @field_validator('folder')
    @classmethod
    def clean_folder(cls, value):
        return normalize_folder(value)

    @field_validator('tags')
    @classmethod
    def clean_tags(cls, value):
        return normalize_tags(value)

    @model_validator(mode='after')
    def valid(self):
        self.name = self.name.strip()
        if not self.name:
            raise ValueError('请输入因子名称')
        return self


class FolderCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)

    @field_validator('name')
    @classmethod
    def clean_name(cls, value):
        if not value.strip():
            raise ValueError('请输入文件夹名称')
        return normalize_folder(value)


class FolderRename(BaseModel):
    current: str = Field(min_length=1, max_length=120)
    replacement: str = Field(min_length=1, max_length=120)

    @field_validator('current', 'replacement')
    @classmethod
    def clean_folder(cls, value):
        return normalize_folder(value)


class FactorRename(BaseModel):
    name: str = Field(min_length=1, max_length=120)

    @field_validator('name')
    @classmethod
    def clean_name(cls, value):
        value = value.strip()
        if not value:
            raise ValueError('请输入因子名称')
        return value


class RunInput(BaseModel):
    universe: UniverseFilter | None = None
    start: date
    end: date

    @model_validator(mode='after')
    def valid(self):
        if self.end < self.start:
            raise ValueError('结束日期不能早于开始日期')
        return self


class DetectionScope(BaseModel):
    mode: Literal['all', 'symbols'] = 'all'
    symbols: list[str] = Field(default_factory=list)

    @model_validator(mode='after')
    def validate_scope(self):
        import re
        self.symbols = sorted(set(s.strip().upper() for s in self.symbols))
        if self.mode == 'all' and self.symbols:
            raise ValueError('全部计算样本不应指定股票代码')
        if self.mode == 'symbols' and not self.symbols:
            raise ValueError('指定检测范围时请填写股票代码')
        if any(not re.fullmatch(r'\d{6}\.(SH|SZ|BJ)', s) for s in self.symbols):
            raise ValueError('股票代码须包含交易所后缀，例如 000001.SZ')
        return self


class DetectionInput(BaseModel):
    scope: DetectionScope = Field(default_factory=DetectionScope)
    price_limits: bool = True
    schedule: TradingSchedule | None = None
    return_label: Literal['close_close', 'next_open_close', 'open_vwap'] = 'close_close'
    horizon: int = Field(default=20, ge=1, le=252)
    groups: int = Field(default=10, ge=2, le=20)
