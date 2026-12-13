"""An MCP tool's arguments checked against the schema it advertises (#1709).

Language-model clients often send the text "false" for a yes/no, one name
where a list is asked for, or null for an argument they do not use. Text is
never empty, so a route reading it as yes did the reverse of what the agent
asked. check() refuses a wrong type before anything runs or is filed for a
person. Null is never a value: an argument the agent does not mean to give
is left out, so null for any argument the schema declares, at any depth, is
refused. Inside a free-form object (no declared properties, such as
settings) the route checks what it reads, as before.

Only the JSON-Schema keywords the tool catalogue uses are understood;
unknown_keywords() names any other, and a test holds every tool to it."""
import ipaddress
import math
import re

KNOWN = {"type", "description", "properties", "required", "additionalProperties", "items", "enum",
         "minimum", "maximum", "exclusiveMinimum", "minItems", "maxItems", "minLength", "maxLength",
         "pattern", "format"}
FORMATS = {"ipv4"}

_WANTS = {"string": "text", "boolean": "true or false", "integer": "a whole number", "number": "a number",
          "array": "a list", "object": "an object"}


class ArgumentError(ValueError):
    """One argument does not match what the tool takes."""


def _shown(value):
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        return f'the text "{value[:40]}"'
    if isinstance(value, (int, float)):
        return f"the number {value}"
    if isinstance(value, list):
        return "a list"
    return "an object"


def _is(kind, value):
    if kind == "string":
        return isinstance(value, str)
    if kind == "boolean":
        return isinstance(value, bool)
    if kind == "integer":   # 5.0 is a whole number; true and false never count as numbers
        return not isinstance(value, bool) and (isinstance(value, int) or (isinstance(value, float) and value.is_integer()))
    if kind == "number":   # NaN and Infinity (Python's json reads them) are not numbers a tool can use
        return not isinstance(value, bool) and isinstance(value, (int, float)) and math.isfinite(value)
    if kind == "array":
        return isinstance(value, list)
    if kind == "object":
        return isinstance(value, dict)
    raise ArgumentError(f"the schema names an unknown type {kind}")


def _ipv4(value):
    try:   # spaces around it are fine: the IPAM routes strip them
        ipaddress.IPv4Address(value.strip())
        return True
    except ValueError:
        return False


def _check(where, value, schema):
    """value as the tool gets it (a whole number sent as 5.0 becomes 5), or ArgumentError."""
    kind = schema.get("type")
    if value is None:
        raise ArgumentError(f"{where} must be {_WANTS.get(kind, 'given')}, not null; leave it out instead")
    if kind and not _is(kind, value):
        raise ArgumentError(f"{where} must be {_WANTS.get(kind, kind)}, not {_shown(value)}")
    if kind == "integer":
        value = int(value)
    if "enum" in schema and value not in schema["enum"]:
        raise ArgumentError(f"{where} must be one of {', '.join(map(str, schema['enum']))}, not {_shown(value)}")
    if "minimum" in schema and value < schema["minimum"]:
        raise ArgumentError(f"{where} must be at least {schema['minimum']}, not {value}")
    if "maximum" in schema and value > schema["maximum"]:
        raise ArgumentError(f"{where} must be at most {schema['maximum']}, not {value}")
    if "exclusiveMinimum" in schema and value <= schema["exclusiveMinimum"]:
        raise ArgumentError(f"{where} must be more than {schema['exclusiveMinimum']}, not {value}")
    if kind == "string":
        if "minLength" in schema and len(value) < schema["minLength"]:
            raise ArgumentError(f"{where} must be at least {schema['minLength']} characters long")
        if "maxLength" in schema and len(value) > schema["maxLength"]:
            raise ArgumentError(f"{where} must be at most {schema['maxLength']} characters long")
        if "pattern" in schema and not re.search(schema["pattern"], value):   # JSON Schema: a search, not a full match
            raise ArgumentError(f"{where} does not have the form {schema['pattern']}, {_shown(value)}")
        if schema.get("format") == "ipv4" and not _ipv4(value):
            raise ArgumentError(f"{where} must be an IPv4 address, not {_shown(value)}")
    if kind == "array":
        if "minItems" in schema and len(value) < schema["minItems"]:
            raise ArgumentError(f"{where} must have at least {schema['minItems']} item(s)")
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            raise ArgumentError(f"{where} must have at most {schema['maxItems']} items")
        value = [_check(f"{where}[{i}]", item, schema.get("items") or {}) for i, item in enumerate(value)]
    if kind == "object" and ("properties" in schema or schema.get("additionalProperties") is False):
        value = _check_object(where, value, schema)
    return value


def _check_object(where, value, schema):
    props = schema.get("properties") or {}
    inside = f"{where}." if where else ""
    if schema.get("additionalProperties") is False:
        extra = sorted(set(value) - set(props))
        if extra:
            raise ArgumentError(f"{where or 'it'} takes no {', '.join(extra)}")
    for name in schema.get("required") or ():
        if name not in value:
            raise ArgumentError(f"{inside}{name} is required")
    out = dict(value)
    for name, sub in props.items():
        if name in value:
            out[name] = _check(inside + name, value[name], sub)
    return out


def check(args, schema):
    """args as the tool will see them, or ArgumentError naming the argument
    and what it takes: a wrong type, null, or a missing required argument."""
    return _check_object("", args, schema)


def unknown_keywords(schema, where="$"):
    """Keywords (and formats) in a schema the check does not understand, with where they are."""
    found = [f"{where}.{k}" for k in schema if k not in KNOWN]
    if "format" in schema and schema["format"] not in FORMATS:
        found.append(f"{where}.format={schema['format']}")
    for name, sub in (schema.get("properties") or {}).items():
        found += unknown_keywords(sub, f"{where}.{name}")
    if isinstance(schema.get("items"), dict):
        found += unknown_keywords(schema["items"], f"{where}[]")
    if isinstance(schema.get("additionalProperties"), dict):
        found += unknown_keywords(schema["additionalProperties"], f"{where}.*")
    return found
