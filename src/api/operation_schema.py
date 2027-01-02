"""Compile OpenAPI from the same authorization, parameter and DTO plans used at run time.

Schema generation never starts a listener or calls a domain function. Operation
IDs, validation aliases, wire defaults and the existing client error envelopes
are part of the public contract.
"""

from __future__ import annotations

import inspect
import re
from copy import deepcopy
from http import HTTPStatus
from typing import Any

from pydantic import TypeAdapter
from starlette.responses import JSONResponse

from .operations import Application, HTTPBearer, Operation
from .operations.binding import Argument, Plan

_REF = "#/components/schemas/{model}"
_VALIDATION = {
    "ValidationError": {
        "type": "object",
        "title": "ValidationError",
        "required": ["loc", "msg", "type"],
        "properties": {
            "loc": {
                "type": "array",
                "title": "Location",
                "items": {"anyOf": [{"type": "string"}, {"type": "integer"}]},
            },
            "msg": {"type": "string", "title": "Message"},
            "type": {"type": "string", "title": "Error Type"},
            "input": {"title": "Input"},
            "ctx": {"title": "Context", "type": "object"},
        },
    },
    "HTTPValidationError": {
        "type": "object",
        "title": "HTTPValidationError",
        "properties": {
            "detail": {
                "title": "Detail",
                "type": "array",
                "items": {"$ref": _REF.format(model="ValidationError")},
            }
        },
    },
}


def _merge(base: dict, extra: dict) -> None:
    for key, value in extra.items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            _merge(base[key], value)
        elif isinstance(value, list) and isinstance(base.get(key), list):
            base[key].extend(deepcopy(value))
        else:
            base[key] = deepcopy(value)


def _plans(plan: Plan):
    for _, _, dependency in plan._dependencies:
        yield from _plans(dependency)
    yield plan


def _label(name: str) -> str:
    return name.replace("_", " ").title()


def _required(field: Argument) -> bool:
    return (
        field.default is inspect.Parameter.empty
        and "default_factory" not in field.declaration.options
    )


class Schema:
    def __init__(self, routes: list[Operation]):
        self.schemes: dict[str, dict] = {}
        self.extras: dict[tuple[int, str], TypeAdapter] = {}
        adapters = []
        for r in routes:
            for plan in _plans(r.plan):
                for field in plan.arguments:
                    if field.declaration.kind != "file":
                        adapters.append((id(field), "validation", field.adapter))
            if r.reply.adapter is not None:
                adapters.append((id(r), "serialization", r.reply.adapter))
            for code, options in r.options.get("responses", {}).items():
                if "model" in options:
                    key = (id(r), str(code))
                    adapter = TypeAdapter(options["model"])
                    self.extras[key] = adapter
                    adapters.append((key, "serialization", adapter))

        self.references, root = TypeAdapter.json_schemas(adapters, ref_template=_REF)
        self.models = root.get("$defs", {})

    def field(self, field: Argument) -> dict:
        if field.declaration.kind == "file":
            schema = {"type": "string", "contentMediaType": "application/octet-stream"}
            if field.multiple:
                schema = {"type": "array", "items": schema}
            if type(None) in getattr(field.annotation, "__args__", ()):
                schema = {"anyOf": [schema, {"type": "null"}]}
        else:
            schema = dict(self.references[id(field), "validation"])
        options = field.declaration.options
        if "$ref" not in schema:
            schema.setdefault("title", options.get("title") or _label(field.alias))
        if field.default is not inspect.Parameter.empty and field.default is not None:
            schema["default"] = field.adapter.dump_python(field.default, mode="json", exclude_none=True)
        if "description" in options:
            schema["description"] = options["description"]
        return schema

    def inputs(self, op: dict, route: Operation) -> None:
        parameters = {}
        body = {}
        for plan in _plans(route.plan):
            if isinstance(plan.endpoint, HTTPBearer):
                bearer = plan.endpoint
                self.schemes[bearer.scheme_name] = {
                    k: v
                    for k, v in {
                        "type": "http",
                        "scheme": "bearer",
                        "bearerFormat": bearer.bearerFormat,
                        "description": bearer.description,
                    }.items()
                    if v is not None
                }
                op.setdefault("security", []).append({bearer.scheme_name: []})
            for field in plan.arguments:
                options = field.declaration.options
                if not options.get("include_in_schema", True):
                    continue
                kind = field.declaration.kind
                if kind in {"body", "file", "form"}:
                    body[field.name] = field
                    continue
                param = {
                    "name": field.alias,
                    "in": kind,
                    "required": _required(field),
                    "schema": self.field(field),
                }
                if "description" in options:
                    param["description"] = options["description"]
                parameters[kind, field.alias] = param
        if parameters:
            order = {"path": 0, "query": 1, "header": 2}
            op["parameters"] = sorted(parameters.values(), key=lambda p: order[p["in"]])
        if not body:
            return
        fields = list(body.values())
        parts = {p.declaration.kind for p in fields}
        media = "application/json"
        if "file" in parts:
            media = "multipart/form-data"
        elif "form" in parts:
            media = "application/x-www-form-urlencoded"
        required = [p.alias for p in fields if _required(p)]
        if (
            len(fields) == 1
            and media == "application/json"
            and not fields[0].declaration.options.get("embed")
        ):
            shape = self.field(fields[0])
        else:
            name = "Body_" + op["operationId"]
            model = {
                "type": "object",
                "title": name,
                "properties": {p.alias: self.field(p) for p in fields},
            }
            if required:
                model["required"] = required
            self.models[name] = model
            shape = {"$ref": _REF.format(model=name)}
        op["requestBody"] = {"content": {media: {"schema": shape}}}
        if required:
            op["requestBody"]["required"] = True

    def operation(self, route: Operation, verb: str) -> dict:
        options = route.options
        op_id = (
            route.operation_id
            or re.sub(r"\W", "_", route.name + route.path_format) + "_" + verb
        )
        status = route.reply.status
        result = {
            "description": options.get("response_description", "Successful Response")
        }
        responses = {str(status): result}
        op = {
            "operationId": op_id,
            "summary": options.get("summary") or _label(route.name),
            "responses": responses,
        }
        if route.tags:
            op["tags"] = route.tags
        description = options.get("description") or inspect.getdoc(route.endpoint)
        if description:
            op["description"] = description.split("\f")[0].strip()
        self.inputs(op, route)
        response_cls = options.get("response_class", JSONResponse)
        media = response_cls.media_type
        if media and status >= 200 and status not in (204, 205, 304):
            shape = {}
            if not issubclass(response_cls, JSONResponse):
                shape = {"type": "string"}
            elif route.reply.adapter is not None:
                shape = dict(self.references[id(route), "serialization"])
                if "$ref" not in shape:
                    shape.setdefault("title", _label("Response_" + op_id))
            elif route.response_model is Any:
                shape = {"title": _label("Response_" + op_id)}
            result["content"] = {media: {"schema": shape}}
        for key, value in options.get("responses", {}).items():
            code = str(key)
            extra = {k: v for k, v in value.items() if k != "model"}
            response = responses.setdefault(code, {})
            if "model" in value:
                shape = dict(self.references[(id(route), code), "serialization"])
                if "$ref" not in shape:
                    shape.setdefault("title", _label(f"Response_{code}_{op_id}"))
                response["content"] = {media or "application/json": {"schema": shape}}
            _merge(response, extra)
            if "description" not in response:
                response["description"] = (
                    HTTPStatus(int(code)).phrase
                    if code.isdigit()
                    else "Additional Response"
                )
        if ("parameters" in op or "requestBody" in op) and not {
            "422",
            "4XX",
            "default",
        }.intersection(responses):
            self.models.update(_VALIDATION)
            responses["422"] = {
                "description": "Validation Error",
                "content": {
                    "application/json": {
                        "schema": {"$ref": _REF.format(model="HTTPValidationError")}
                    }
                },
            }
        _merge(op, options.get("openapi_extra") or {})
        return op


def _canonical(value):
    """Omit unset optional defaults while preserving nullable schemas and enum values."""
    if isinstance(value, dict):
        return {
            k: _canonical(v) for k, v in value.items()
            if k != "default" or v is not None
        }
    if isinstance(value, list):
        return [_canonical(v) for v in value]
    return value


def schema_for(app: Application) -> dict[str, Any]:
    routes = [r for r in app.routes if isinstance(r, Operation) and r.include_in_schema]
    compiler = Schema(routes)
    paths = {}
    ids = set()
    for route in routes:
        for method in sorted(route.methods):
            verb = method.lower()
            item = paths.setdefault(route.path_format, {})
            value = compiler.operation(route, verb)
            if verb in item or value["operationId"] in ids:
                raise ValueError(
                    f"Operation already registered: {method} {route.path_format}"
                )
            ids.add(value["operationId"])
            item[verb] = value
    document = {
        "openapi": "3.1.0",
        "info": {"title": app.title, "version": app.metadata.get("version", "0.1.0")},
        "paths": paths,
    }
    components = {}
    if compiler.models:
        components["schemas"] = compiler.models
    if compiler.schemes:
        components["securitySchemes"] = compiler.schemes
    if app.metadata.get("native_workspace"):
        import json
        from src.native_engine import native

        fragment = json.loads(native().workspace_schema())
        for route_path, item in fragment["paths"].items():
            if route_path in paths or any(value["operationId"] in ids for value in item.values()):
                raise ValueError(f"Overlapping native operation: {route_path}")
            paths[route_path] = item
        for name, model in fragment["components"]["schemas"].items():
            if name in compiler.models:
                raise ValueError(f"Overlapping native schema: {name}")
            compiler.models[name] = model
        components["schemas"] = compiler.models
    if components:
        document["components"] = components
    return _canonical(document)
