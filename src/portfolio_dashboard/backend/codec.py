"""Typed JSON representation shared by the snapshot writer and reader."""

from collections.abc import Mapping
from dataclasses import fields, is_dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from enum import Enum
from functools import cache
from math import isfinite
from types import NoneType, UnionType
from typing import Union, get_args, get_origin, get_type_hints


@cache
def field_types(cls: type) -> dict:
    """Resolve annotations once per dataclass, including forward references."""
    hints = get_type_hints(cls)
    return {f.name: hints[f.name] for f in fields(cls)}


def _aware(value: datetime) -> datetime:
    """Require the offset that forms part of the stored timestamp."""
    if value.utcoffset() is None:
        raise ValueError("datetime requires a UTC offset")
    return value


def encode(obj: object) -> object:
    """Return a JSON-compatible value without converting exact numbers to floats."""
    if isinstance(obj, Enum):
        return obj.name
    if isinstance(obj, datetime):
        return _aware(obj).isoformat()
    if isinstance(obj, date):
        return obj.isoformat()
    if isinstance(obj, timedelta):
        return obj // timedelta(microseconds=1)
    if isinstance(obj, Decimal):
        return str(obj)
    if is_dataclass(obj) and not isinstance(obj, type):
        return {"$type": type(obj).__name__, **{
            f.name: encode(getattr(obj, f.name)) for f in fields(obj)
        }}
    if isinstance(obj, Mapping):
        if all(type(key) is str for key in obj):
            return {key: encode(value) for key, value in obj.items()}
        # JSON objects cannot preserve e.g. date or tuple keys.
        return [[encode(key), encode(value)] for key, value in obj.items()]
    if isinstance(obj, (tuple, list)):
        return [encode(item) for item in obj]
    if obj is None or type(obj) in (str, bool, int):
        return obj
    if type(obj) is float and isfinite(obj):
        return obj
    raise TypeError(f"Unsupported JSON value of type {type(obj).__name__}")


def decode[T](cls: type[T], data: object) -> T:
    """Restore a value using trusted type hints and locally declared union members."""
    origin, args = get_origin(cls), get_args(cls)
    if origin in (Union, UnionType):
        members = [member for member in args if member is not NoneType]
        if data is None and NoneType in args:
            return None
        if len(members) == 1:
            return decode(members[0], data)
        if isinstance(data, dict):
            matches = [t for t in members if is_dataclass(t) and t.__name__ == data.get("$type")]
            if len(matches) == 1:
                return decode(matches[0], data)
        raise TypeError("Expected a declared dataclass union member")

    if is_dataclass(cls) and isinstance(data, dict):
        if data.get("$type") != cls.__name__:
            raise TypeError(f"Expected dataclass tag {cls.__name__}")
        hints = field_types(cls)
        if data.keys() - hints.keys() - {"$type"}:
            raise TypeError(f"Unexpected fields in {cls.__name__}")
        return cls(**{name: decode(hint, data[name]) for name, hint in hints.items() if name in data})
    if origin in (dict, Mapping):
        keys, values = args
        if isinstance(data, dict):
            items = data.items()
        elif isinstance(data, list) and all(isinstance(pair, list) and len(pair) == 2 for pair in data):
            items = data
        else:
            raise TypeError("Expected mapping")
        result = {decode(keys, key): decode(values, value) for key, value in items}
        if len(result) != len(data):
            raise ValueError("Duplicate mapping key")
        return result
    if origin in (tuple, list) and isinstance(data, list):
        if origin is list:
            return [decode(args[0], item) for item in data]
        if len(args) == 2 and args[1] is Ellipsis:
            return tuple(decode(args[0], item) for item in data)
        return tuple(decode(t, item) for t, item in zip(args, data, strict=True))
    if isinstance(cls, type) and issubclass(cls, Enum) and isinstance(data, str):
        return cls[data]
    if cls is Decimal and isinstance(data, str):
        return Decimal(data)
    if cls is datetime and isinstance(data, str):
        return _aware(datetime.fromisoformat(data))
    if cls is date and isinstance(data, str):
        return date.fromisoformat(data)
    if cls is timedelta and type(data) is int:
        return timedelta(microseconds=data)
    if cls is type(data) and cls in (NoneType, str, bool, int, float):
        return encode(data)
    raise TypeError(f"Unsupported type or incompatible value for {cls!r}")
