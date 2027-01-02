"""Deterministic, bounded grading of synthetic benchmark answers.

Model text is data: Python-expression questions use a small AST interpreter,
never eval/exec, subprocesses, imports, or access to host files.
"""
from __future__ import annotations

import ast
import json
import operator
import re
from collections.abc import Mapping
from typing import Any

from src.llm.text_records import log_dropped, read_records

VERSION = 2
MAX_OUTPUT = 65_536
MAX_EXPRESSION = 2048
MAX_ITEMS = 1024
MAX_STEPS = 20_000
TIERS = ("light", "standard", "hard")


class ExpressionRejected(ValueError):
    pass


def equal(actual: Any, expected: Any) -> bool:
    if type(actual) is not type(expected):
        return False
    if isinstance(expected, list):
        return len(actual) == len(expected) and all(equal(a, b) for a, b in zip(actual, expected))
    if isinstance(expected, dict):
        return actual.keys() == expected.keys() and all(equal(actual[k], v) for k, v in expected.items())
    return actual == expected


class PureExpression:
    """Interpret a deliberately small subset over bounded synthetic JSON inputs."""

    _binary = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
               ast.FloorDiv: operator.floordiv, ast.Mod: operator.mod}
    _compare = {ast.Eq: operator.eq, ast.NotEq: operator.ne, ast.Lt: operator.lt,
                ast.LtE: operator.le, ast.Gt: operator.gt, ast.GtE: operator.ge,
                ast.In: lambda a, b: a in b, ast.NotIn: lambda a, b: a not in b}
    _functions = {"len": len, "sum": sum, "min": min, "max": max, "abs": abs,
                  "all": all, "any": any, "sorted": sorted, "set": set,
                  "list": list, "tuple": tuple, "dict": dict, "bool": bool}

    def __init__(self, source: str):
        if not isinstance(source, str) or len(source) > MAX_EXPRESSION:
            raise ExpressionRejected("expression_size")
        try:
            self.tree = ast.parse(source, mode="eval").body
        except (SyntaxError, ValueError, RecursionError):
            raise ExpressionRejected("expression_syntax") from None
        if sum(1 for _ in ast.walk(self.tree)) > 256:
            raise ExpressionRejected("expression_complexity")
        self.steps = MAX_STEPS

    def tick(self):
        self.steps -= 1
        if self.steps < 0:
            raise ExpressionRejected("evaluation_budget")

    def bounded(self, value, depth=0):
        if depth > 10:
            raise ExpressionRejected("value_depth")
        if type(value) is int and value.bit_length() > 63:
            raise ExpressionRejected("integer_size")
        if type(value) is str and len(value) > 4096:
            raise ExpressionRejected("string_size")
        if type(value) in (list, tuple, set, dict, range):
            if len(value) > MAX_ITEMS:
                raise ExpressionRejected("container_size")
            if not isinstance(value, range):
                for item in value:
                    self.tick()
                    self.bounded(item, depth + 1)
                    if isinstance(value, dict):
                        self.bounded(value[item], depth + 1)
        elif type(value) not in (int, bool, str, type(None), slice):
            raise ExpressionRejected("value_type")
        return value

    def bind(self, target, value, env):
        if isinstance(target, ast.Name):
            if target.id.startswith("_"):
                raise ExpressionRejected("name")
            env[target.id] = value
        elif isinstance(target, (ast.Tuple, ast.List)) and type(value) in (tuple, list):
            if len(target.elts) != len(value):
                raise ExpressionRejected("unpack")
            for node, part in zip(target.elts, value):
                self.bind(node, part, env)
        else:
            raise ExpressionRejected("assignment")

    def environments(self, generators, index, env):
        self.tick()
        if index == len(generators):
            yield env
            return
        gen = generators[index]
        if gen.is_async:
            raise ExpressionRejected("async")
        values = self.node(gen.iter, env)
        if type(values) not in (tuple, list, set, dict, str, range):
            raise ExpressionRejected("iteration")
        for value in values:
            self.tick()
            scope = dict(env)
            self.bind(gen.target, value, scope)
            if all(self.node(cond, scope) for cond in gen.ifs):
                yield from self.environments(generators, index + 1, scope)

    def node(self, n, env):
        self.tick()
        if isinstance(n, ast.Constant):
            return self.bounded(n.value)
        if isinstance(n, ast.Name):
            if n.id not in env:
                raise ExpressionRejected("unknown_name")
            return env[n.id]
        if isinstance(n, (ast.List, ast.Tuple, ast.Set)):
            seq = [self.node(x, env) for x in n.elts]
            return self.bounded(list(seq) if isinstance(n, ast.List) else tuple(seq) if isinstance(n, ast.Tuple) else set(seq))
        if isinstance(n, ast.Dict):
            if any(k is None for k in n.keys):
                raise ExpressionRejected("dict_unpack")
            return self.bounded({self.node(k, env): self.node(v, env) for k, v in zip(n.keys, n.values)})
        if isinstance(n, ast.Slice):
            return slice(*(self.node(x, env) if x is not None else None for x in (n.lower, n.upper, n.step)))
        if isinstance(n, ast.Subscript):
            return self.bounded(self.node(n.value, env)[self.node(n.slice, env)])
        if isinstance(n, ast.IfExp):
            return self.node(n.body if self.node(n.test, env) else n.orelse, env)
        if isinstance(n, ast.UnaryOp):
            x = self.node(n.operand, env)
            if isinstance(n.op, ast.Not):
                return not x
            if isinstance(n.op, (ast.UAdd, ast.USub)) and type(x) is int:
                return self.bounded(x if isinstance(n.op, ast.UAdd) else -x)
            raise ExpressionRejected("unary_operator")
        if isinstance(n, ast.BoolOp):
            value = None
            for part in n.values:
                value = self.node(part, env)
                if isinstance(n.op, ast.And) and not value:
                    break
                if isinstance(n.op, ast.Or) and value:
                    break
            return value
        if isinstance(n, ast.BinOp) and type(n.op) in self._binary:
            a, b = self.node(n.left, env), self.node(n.right, env)
            # Prevent allocation-heavy multiplication and string-format modulo.
            # Only + may combine bounded same-type sequences.
            numeric = type(a) is int and type(b) is int
            sequence_add = isinstance(n.op, ast.Add) and type(a) is type(b) and type(a) in (str, list, tuple)
            if not (numeric or sequence_add):
                raise ExpressionRejected("arithmetic_types")
            return self.bounded(self._binary[type(n.op)](a, b))
        if isinstance(n, ast.Compare):
            a = self.node(n.left, env)
            for op, part in zip(n.ops, n.comparators):
                b = self.node(part, env)
                if type(op) not in self._compare:
                    raise ExpressionRejected("comparison")
                if not self._compare[type(op)](a, b):
                    return False
                a = b
            return True
        if isinstance(n, (ast.ListComp, ast.SetComp, ast.GeneratorExp, ast.DictComp)):
            out = []
            for scope in self.environments(n.generators, 0, env):
                out.append((self.node(n.key, scope), self.node(n.value, scope)) if isinstance(n, ast.DictComp)
                           else self.node(n.elt, scope))
                if len(out) > MAX_ITEMS:
                    raise ExpressionRejected("comprehension_size")
            return self.bounded(dict(out) if isinstance(n, ast.DictComp) else set(out) if isinstance(n, ast.SetComp) else out)
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and not n.keywords:
            name = n.func.id
            args = [self.node(x, env) for x in n.args]
            if name == "range":
                if not 1 <= len(args) <= 3 or any(type(x) is not int for x in args):
                    raise ExpressionRejected("range")
                return self.bounded(range(*args))
            if name in ("enumerate", "zip"):
                it = enumerate(*args) if name == "enumerate" else zip(*args)
                result = []
                for item in it:
                    self.tick()
                    if len(result) >= MAX_ITEMS:
                        raise ExpressionRejected("iterator_size")
                    result.append(item)
                return self.bounded(result)
            if name in self._functions:
                return self.bounded(self._functions[name](*args))
        raise ExpressionRejected("unsupported_expression")

    def run(self, variables):
        self.steps = MAX_STEPS
        self.bounded(variables)
        try:
            return self.bounded(self.node(self.tree, variables))
        except (TypeError, ValueError, ArithmeticError, IndexError, KeyError, RecursionError) as exc:
            if isinstance(exc, ExpressionRejected):
                raise
            raise ExpressionRejected(type(exc).__name__) from None


def _scalar(text: str):
    if re.fullmatch(r"-?\d{1,19}", text):
        return int(text)
    return {"true": True, "false": False, "none": None}.get(text.casefold(), text)


def _fields(line: str, expected: Mapping) -> dict:
    fields = {}
    for part in re.split("[|｜]", line):
        key, _, value = part.replace("＝", "=").partition("=")
        key, value = key.strip(), value.strip()
        if not key or not value or key in fields:
            raise ValueError("invalid_field")
        if isinstance(expected.get(key), list):
            fields[key] = [] if value == "空" else [_scalar(v.strip()) for v in re.split("[,，、]", value)]
        else:
            fields[key] = _scalar(value)
    return fields


def parse_answers(cases: list[dict], raw: str) -> tuple[dict, list[str]]:
    by_id = {case["id"]: case for case in cases}
    # Include extra case labels so an answer for a different suite is still
    # excluded from calibration, while the assigned cases can be graded.
    labels = {s.casefold() for s in re.findall(r"\b[a-zA-Z]+-\d+\b", raw)}
    answers, unexpected, duplicates = {}, set(), set()
    dropped = 0
    for key, line in read_records(raw, labels | by_id.keys(), job="model_benchmark"):
        if key not in by_id:
            unexpected.add(key)
            dropped += 1
            continue
        if key in answers or key in duplicates:
            duplicates.add(key)
            answers.pop(key, None)
            dropped += 1
            continue
        case = by_id[key]
        if case["kind"] == "expression":
            answers[key] = {"expression": line.strip("`")}
        else:
            try:
                answers[key] = _fields(line, case["expected"])
            except ValueError:
                dropped += 1
    log_dropped("model_benchmark", dropped)
    return answers, sorted(unexpected)


def grade_case(case: Mapping, answer: Any) -> dict:
    checks = []
    if case["kind"] == "fields":
        expected = case["expected"]
        actual = answer if isinstance(answer, dict) else {}
        for key, value in expected.items():
            checks.append({"label": key, "expected": value, "actual": actual.get(key),
                           "passed": key in actual and equal(actual[key], value)})
        if set(actual) - set(expected):
            checks.append({"label": "unexpected_fields", "expected": [], "actual": sorted(set(actual) - set(expected)),
                           "passed": False})
    elif case["kind"] == "expression":
        source = answer.get("expression") if isinstance(answer, dict) and set(answer) == {"expression"} else None
        for index, vector in enumerate(case["tests"], 1):
            try:
                value = PureExpression(source).run(dict(zip(case["variables"], vector["args"], strict=True)))
                ok = equal(value, vector["expected"])
                # Preserve JSON-compatible results only; non-JSON values are
                # a failed answer and get a bounded type description.
                if type(value) not in (dict, list, str, int, bool, type(None)) or not ok:
                    try:
                        json.dumps(value, allow_nan=False, sort_keys=True)
                    except (ValueError, TypeError, OverflowError):
                        value = f"<{type(value).__name__}>"
                checks.append({"label": f"test-{index}", "expected": vector["expected"],
                               "actual": value, "passed": ok})
            except ExpressionRejected as exc:
                checks.append({"label": f"test-{index}", "expected": vector["expected"],
                               "actual": None, "passed": False, "reason": str(exc)})
    else:
        raise ValueError("unknown_grader")
    return {"id": case["id"], "title": case["title"], "tier": case["tier"], "prompt": case["prompt"],
            "answer": answer, "passed": bool(checks) and all(c["passed"] for c in checks), "checks": checks}


def grade(cases: list[dict], raw: str) -> dict:
    if not isinstance(raw, str) or len(raw) > MAX_OUTPUT:
        answers, unexpected, error = {}, [], "answer_size"
    else:
        answers, unexpected = parse_answers(cases, raw)
        error = None if answers else "no_answers"
    results = [grade_case(case, answers.get(case["id"])) for case in cases]
    # One independent problem counts once, not once per hidden test vector.
    tiers = {tier: {"passed": sum(r["passed"] for r in results if r["tier"] == tier),
                    "total": sum(r["tier"] == tier for r in results)} for tier in TIERS}
    passed = sum(r["passed"] for r in results)
    total = len(results)
    return {"raw_score": round(100 * passed / total, 2) if total else None,
            "passed": passed, "total": total, "tiers": tiers, "cases": results,
            "format_error": error, "unexpected_ids": unexpected}

