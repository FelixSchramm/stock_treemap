"""Typed JSON representation shared by the snapshot writer and reader."""

from collections.abc import Callable, Mapping
from dataclasses import fields, is_dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from enum import Enum
from functools import cache
from math import isfinite
from types import NoneType, UnionType
from typing import NoReturn, Union, get_args, get_origin, get_type_hints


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
    return _decoder(cls)(data)


@cache
def _decoder(cls: type) -> Callable[[object], object]:
    """Build the function that restores one type, so its hint is examined once and not per value."""
    origin, args = get_origin(cls), get_args(cls)
    if origin in (Union, UnionType):
        return _union_decoder(args)
    if is_dataclass(cls):
        return _dataclass_decoder(cls)
    if origin in (dict, Mapping):
        return _mapping_decoder(cls, *args)
    if origin in (tuple, list):
        return _sequence_decoder(cls, origin, args)
    if isinstance(cls, type) and issubclass(cls, Enum):
        return lambda data: cls[data] if isinstance(data, str) else _reject(cls)
    if cls is Decimal:
        return lambda data: Decimal(data) if isinstance(data, str) else _reject(cls)
    if cls is datetime:
        return lambda data: _aware(datetime.fromisoformat(data)) if isinstance(data, str) else _reject(cls)
    if cls is date:
        return lambda data: date.fromisoformat(data) if isinstance(data, str) else _reject(cls)
    if cls is timedelta:
        return lambda data: timedelta(microseconds=data) if type(data) is int else _reject(cls)
    if cls is float:
        # encode() also refuses NaN and infinity here.
        return lambda data: encode(data) if type(data) is float else _reject(cls)
    if cls in (NoneType, str, bool, int):
        return lambda data: data if type(data) is cls else _reject(cls)
    return lambda _data: _reject(cls)


def _reject(cls: type) -> NoReturn:
    """Refuse a value that does not fit its type hint."""
    raise TypeError(f"Unsupported type or incompatible value for {cls!r}")


def _union_decoder(args: tuple) -> Callable[[object], object]:
    """Restore an optional value, or the dataclass of a union that the tag names."""
    optional = NoneType in args
    members = [member for member in args if member is not NoneType]
    if len(members) == 1:
        restore = _decoder(members[0])
        return lambda data: None if data is None else restore(data)

    def union(data: object) -> object:
        """Select the only member with the name in the tag."""
        if data is None and optional:
            return None
        if isinstance(data, dict):
            matches = [t for t in members if is_dataclass(t) and t.__name__ == data.get("$type")]
            if len(matches) == 1:
                return decode(matches[0], data)
        raise TypeError("Expected a declared dataclass union member")

    return union


def _dataclass_decoder(cls: type) -> Callable[[object], object]:
    """Restore a tagged dataclass; a field missing in the data takes its default."""
    decoders: dict[str, Callable[[object], object]] = {}

    def instance(data: object) -> object:
        """Check tag and field names, then restore every stored field."""
        nonlocal decoders
        if not isinstance(data, dict):
            _reject(cls)
        if data.get("$type") != cls.__name__:
            raise TypeError(f"Expected dataclass tag {cls.__name__}")
        if not decoders:
            # Only now, because a dataclass may refer to itself; assigned whole for other threads.
            decoders = {name: _decoder(hint) for name, hint in field_types(cls).items()}
        if data.keys() - decoders.keys() - {"$type"}:
            raise TypeError(f"Unexpected fields in {cls.__name__}")
        return cls(**{name: restore(data[name]) for name, restore in decoders.items() if name in data})

    return instance


def _mapping_decoder(cls: type, keys: type, values: type) -> Callable[[object], object]:
    """Restore a mapping stored as object or, for keys other than texts, as list of pairs."""
    restore_key, restore_value = _decoder(keys), _decoder(values)

    def mapping(data: object) -> dict:
        """Restore every pair and refuse keys that are equal afterwards."""
        if isinstance(data, dict):
            items = data.items()
        elif isinstance(data, list) and all(isinstance(pair, list) and len(pair) == 2 for pair in data):
            items = data
        else:
            raise TypeError("Expected mapping")
        result = {restore_key(key): restore_value(value) for key, value in items}
        if len(result) != len(data):
            raise ValueError("Duplicate mapping key")
        return result

    return mapping


def _sequence_decoder(cls: type, origin: type, args: tuple) -> Callable[[object], object]:
    """Restore a list, a tuple of any length or one with a fixed type per place."""
    if origin is list or len(args) == 2 and args[1] is Ellipsis:
        restore = _decoder(args[0])
        return lambda data: origin(map(restore, data)) if isinstance(data, list) else _reject(cls)
    places = tuple(map(_decoder, args))
    return lambda data: (
        tuple(restore(item) for restore, item in zip(places, data, strict=True))
        if isinstance(data, list) else _reject(cls)
    )
