"""Source-independent dimension registry. Only static bindings may supply SQL identifiers."""
from datetime import date
import json
import re

# Intrinsic fields are read from the authorized record, including pre-upgrade data.
NATIVE = {
    "segment": {"source_kind": "src.kind", "language": "s.language", "speaker": "s.speaker"},
    "memory": {"source_kind": "src.kind", "kind": "m.kind"},
    "fact": {"type": "f.type", "category": "f.category", "state": "f.state", "origin": "f.origin"},
    "image": {},
}
# table, foreign key, outer SQL alias
BINDINGS = {
    "image": ("input_dimensions", "event", "e"),
    "segment": ("segment_dimensions", "segment", "s"),
    "memory": ("memory_dimensions", "memory", "m"),
    "fact": ("fact_dimensions", "fact", "f"),
}
# Registered derived values are visible to readers of the parent only.
INFERRED = {"inferred_subject": "主题", "inferred_place": "地点"}
COMMON = {}
DIMENSIONS = {
    "format": "text", "capture_basis": "text", "capture_date": "date",
    "capture_local": "text", "capture_offset": "text",
}
EXTRA = {"image": DIMENSIONS, "segment": {}, "memory": {}, "fact": {}}


def available(*targets):
    result = {}
    for target in targets:
        result.update(dict.fromkeys(INFERRED, "text"))
        result.update(COMMON)
        result.update(EXTRA[target])
        result.update(dict.fromkeys(NATIVE[target], "text"))
    return result


def register(name, kind="text", *, target=None, model_hint=None):
    """Trusted plugin startup only. An inference field is shared and must be named accordingly."""
    if kind not in ("text", "date") or not isinstance(name, str) or not re.fullmatch("[a-z][a-z0-9_]{0,62}", name):
        raise ValueError("维度名或类型无效")
    if name in available(*BINDINGS):
        raise ValueError("维度已注册")
    if model_hint is not None:
        if (target is not None or kind != "text" or not name.startswith("inferred_")
                or not isinstance(model_hint, str) or not model_hint.strip() or len(model_hint) > 48):
            raise ValueError("模型维度需要通用的 inferred_ 文本字段和提取说明")
        INFERRED[name] = model_hint
    elif target is None:
        COMMON[name] = kind
    elif target in EXTRA:
        EXTRA[target][name] = kind
    else:
        raise ValueError("未知记录类型")


def tool_schema(*targets):
    return {
        "type": "object",
        "description": "按登记维度组合精确筛选。inferred_subject 是推测主题，inferred_place 是推测地点。",
        "properties": {name: {"type": "string", **({"format": "date"} if kind == "date" else {})}
                       for name, kind in available(*targets).items()},
        "additionalProperties": False,
    }


def parse_filters(value):
    """GET endpoints encode the same object as JSON."""
    from .service import InvalidInput
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (ValueError, RecursionError) as exc:
            raise InvalidInput("filters 需要 JSON 对象") from exc
        if not isinstance(value, dict):
            raise InvalidInput("filters 需要 JSON 对象")
    return value


def validate(name, value, target="image"):
    from .service import InvalidInput
    kind = available(target).get(name)
    if not kind or not isinstance(value, str) or not value.strip() or len(value) > 128 or "\x00" in value:
        raise InvalidInput("检索维度未注册或值无效")
    if kind == "date":
        try:
            if date.fromisoformat(value).isoformat() != value:
                raise ValueError
        except ValueError as exc:
            raise InvalidInput("日期请使用 YYYY-MM-DD") from exc


def conditions(filters, target="image", *, mixed=False):
    from .service import InvalidInput
    if filters is None:
        return "", []
    if not isinstance(filters, dict) or len(filters) > 12:
        raise InvalidInput("最多组合 12 个检索维度")
    table, key, alias = BINDINGS[target]
    clauses, params = [], []
    for name, spec in filters.items():
        scope = target
        if mixed and name not in available(target):
            scope = "segment" if target == "memory" else "memory"
        tests = []
        if isinstance(spec, dict):
            if available(scope).get(name) != "date" or not spec or spec.keys() - {"gte", "lt"}:
                raise InvalidInput("日期范围支持 gte 和 lt")
            for op, symbol in (("gte", ">="), ("lt", "<")):
                if op in spec:
                    validate(name, spec[op], scope)
                    tests.append((symbol, spec[op]))
            if len(spec) == 2 and spec["gte"] >= spec["lt"]:
                raise InvalidInput("日期范围无效")
        else:
            validate(name, spec, scope)
            tests.append(("=", spec))
        if scope != target:
            clauses.append(" AND 0")
            continue
        if name in NATIVE[target]:
            clauses.append(" AND " + NATIVE[target][name] + "=?")
        else:
            params.append(name)
            match = " AND ".join("d.value" + op + "?" for op, _ in tests)
            clauses.append(f" AND EXISTS(SELECT 1 FROM {table} d WHERE d.{key}={alias}.id AND d.name=? AND {match})")
        params.extend(value for _, value in tests)
    return "".join(clauses), params


def constrain(where, params, filters, target, *, mixed=False):
    clause, values = conditions(filters, target, mixed=mixed)
    if clause:
        where.append(clause.removeprefix(" AND "))
        params.extend(values)


def save(c, event, values, target="image"):
    from .service import InvalidInput
    table, key, _ = BINDINGS[target]
    for name, value in values.items():
        validate(name, value, target)
        if name in NATIVE[target]:
            raise InvalidInput("原始字段不可覆盖")
        c.execute(f"INSERT OR REPLACE INTO {table}({key},name,value) VALUES(?,?,?)", (event, name, value))


def projection(target):
    """Fetch dynamic fields in the same SQL snapshot as the authorized parent."""
    table, key, alias = BINDINGS[target]
    return (f"(SELECT json_group_object(d.name,d.value) FROM {table} d "
            f"WHERE d.{key}={alias}.id) AS derived_dimensions")


def values(target, row):
    allowed = available(target)
    data = {k: v for k, v in json.loads(row["derived_dimensions"]).items() if k in allowed}
    for name, column in NATIVE[target].items():
        field = column.split(".")[1]
        if target == "memory" and name == "source_kind":
            field = "skind"
        if row[field] is not None:
            data[name] = row[field]
    return data


def attach(c, items):
    by_id = {item["id"]: item for item in items}
    for item in items:
        item["dimensions"] = {}
    if by_id:
        slots = ",".join("?" for _ in by_id)
        allowed = available("image")
        for event, name, value in c.execute(
                f"SELECT event,name,value FROM input_dimensions WHERE event IN ({slots})", tuple(by_id)):
            if name in allowed:
                by_id[event]["dimensions"][name] = value
    return items
