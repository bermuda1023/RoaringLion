"""Shared Pydantic base model (camelCase JSON on the wire, snake_case in Python)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


def _to_camel(s: str) -> str:
    parts = s.split("_")
    return parts[0] + "".join(w.capitalize() for w in parts[1:])


def _cython_ignored_types() -> tuple[type, ...]:
    """Allow compiled Cython `.so` methods (`cython_function_or_method`) on CamelModel subclasses."""
    try:
        from app.services import runtime_profile as _rp

        fn_type = type(_rp.resolve_profile_name)
        if fn_type.__name__ == "cython_function_or_method":
            return (fn_type,)
    except Exception:
        pass
    return ()


class CamelModel(BaseModel):
    model_config = ConfigDict(
        alias_generator=_to_camel,
        populate_by_name=True,
        from_attributes=True,
        ignored_types=_cython_ignored_types(),
    )
