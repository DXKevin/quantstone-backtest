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


class FactorInput(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    description: str = Field(default='', max_length=4000)
    runtime: Literal['python', 'native'] = 'python'
    code: str = Field(default=TEMPLATE, max_length=500000)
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


class DetectionInput(BaseModel):
    return_label: Literal['close_close', 'next_open_close', 'open_vwap'] = 'close_close'
    horizon: int = Field(default=20, ge=1, le=252)
    groups: int = Field(default=10, ge=2, le=20)
