"""JSON split frames and typed values for the analysis datasets."""

import json
from datetime import date, datetime
from math import isfinite

import numpy as np
import pandas as pd

from portfolio_dashboard.edgar import EdgarFundamentals, FilingEvent

from . import codec

_EDGAR_TYPES = {cls.__name__: cls for cls in (FilingEvent, EdgarFundamentals)}


def _axis_spec(axis: pd.Index) -> dict:
    """Record pandas metadata that split JSON omits."""
    spec = {"name": axis.name, "dtype": str(axis.dtype)}
    if isinstance(axis, pd.DatetimeIndex):
        spec.update(tz=str(axis.tz) if axis.tz is not None else None, freq=axis.freqstr)
    if isinstance(axis, pd.RangeIndex):
        spec["range"] = [axis.start, axis.stop, axis.step]
    return spec


def _axis(labels: list, spec: dict) -> pd.Index:
    """Restore the index kind, timezone, resolution and frequency."""
    name, dtype = spec["name"], spec["dtype"]
    if "tz" in spec:
        tz = spec["tz"]
        values = pd.to_datetime(labels, utc=tz is not None, format="ISO8601")
        if tz is not None:
            values = values.tz_convert(tz)
        return pd.DatetimeIndex(values.astype(dtype), name=name, freq=spec["freq"])
    if "range" in spec:
        return pd.RangeIndex(*spec["range"], name=name)
    return pd.Index(labels, dtype=dtype, name=name)


def _pack_frame(frame: pd.DataFrame) -> dict:
    """Store split JSON with enough metadata to restore its pandas structure."""
    serialized = frame.copy(deep=False)
    for i, dtype in enumerate(frame.dtypes):
        if isinstance(dtype, pd.DatetimeTZDtype) and dtype.unit == "ns":
            # pandas split JSON truncates timezone-aware cells to microseconds.
            serialized.isetitem(i, frame.iloc[:, i].dt.tz_convert(None))
    return {
        "split": serialized.to_json(orient="split", date_format="iso", date_unit="ns", double_precision=15),
        "index": _axis_spec(frame.index),
        "columns": _axis_spec(frame.columns),
        "dtypes": [str(dtype) for dtype in frame.dtypes],
    }


def _unpack_frame(payload: dict) -> pd.DataFrame:
    """Restore typed columns without guessing dates or converting numeric strings."""
    split = json.loads(payload["split"])
    index = _axis(split["index"], payload["index"])
    columns = _axis(split["columns"], payload["columns"])
    frame = pd.DataFrame(split["data"], index=index, columns=columns, dtype=object)
    for i, dtype in enumerate(payload["dtypes"]):
        series = frame.iloc[:, i]
        if dtype.startswith("datetime64["):
            series = pd.to_datetime(series, utc=", " in dtype, format="ISO8601")
            if ", " in dtype:
                series = series.dt.tz_convert(dtype.split(", ", 1)[1][:-1])
        elif dtype.startswith("timedelta64["):
            series = pd.to_timedelta(series)
        frame.isetitem(i, series.astype(dtype))
    return frame


def pack(value):
    """Encode supported provider values with explicit tags for pandas and SEC types."""
    if isinstance(value, pd.DataFrame):
        return {"frame": _pack_frame(value)}
    if isinstance(value, pd.Series):
        return {"series": _pack_frame(value.to_frame()), "name": value.name}
    if isinstance(value, dict):
        # The store sorts JSON object keys. Option expiries must keep their selection order.
        return {"mapping": [(key, pack(item)) for key, item in value.items()]}
    if isinstance(value, (tuple, list)):
        return {"tuple" if isinstance(value, tuple) else "list": [pack(item) for item in value]}
    if isinstance(value, (FilingEvent, EdgarFundamentals)):
        return {"edgar": codec.encode(value)}
    if isinstance(value, datetime):
        return {"datetime": value.isoformat()}
    if isinstance(value, date):
        return {"date": value.isoformat()}
    if isinstance(value, np.generic):
        value = value.item()
    if isinstance(value, float) and not isfinite(value):
        return None
    return codec.encode(value)


def unpack(value):
    """Restore a dataset encoded by :func:`pack`."""
    if not isinstance(value, dict):
        return value
    if "frame" in value:
        return _unpack_frame(value["frame"])
    if "series" in value:
        return _unpack_frame(value["series"]).iloc[:, 0].rename(value["name"])
    if "mapping" in value:
        return {key: unpack(item) for key, item in dict(value["mapping"]).items()}
    if "tuple" in value:
        return tuple(unpack(item) for item in value["tuple"])
    if "list" in value:
        return [unpack(item) for item in value["list"]]
    if "edgar" in value:
        data = value["edgar"]
        return codec.decode(_EDGAR_TYPES[data["$type"]], data)
    if "datetime" in value:
        return datetime.fromisoformat(value["datetime"])
    if "date" in value:
        return date.fromisoformat(value["date"])
    raise ValueError("Unknown analysis dataset type")
