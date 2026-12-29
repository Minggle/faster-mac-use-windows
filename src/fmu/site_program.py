# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""[4.4] Sandboxed multi-read orchestration (`run_program`), persistent `kept-programs`,
and compact 1-line operation signatures (~1/6 the token size of JSON Schema).

The program sandbox interprets a strict Python AST subset with ZERO imports,
ZERO filesystem/network/OS/dunder access, bounded step/call/time budgets, and
only exposes `call()`, `batch()`, `each()`, `progress()`, and pure builtins.
"""
from __future__ import annotations

import ast
import json
import operator
import os
from pathlib import Path
import re
import time
from typing import Any, Callable

from fmu import headlessify as hf

MAX_PROGRAM_CALLS = 200
MAX_PROGRAM_STEPS = 50_000
DEFAULT_PROGRAM_TIMEOUT_S = 30.0
_PROGRAM_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")


# --- Compact 1-line TS-style signatures ---------------------------------------------------------

def format_action_signature(site: str, action_name: str, spec: dict[str, Any]) -> str:
    """Format one adapter action as a compact 1-line signature."""
    arg_parts: list[str] = []
    for k, v in (spec.get("args") or {}).items():
        if not isinstance(v, dict):
            continue
        t = str(v.get("type") or "string")
        req = bool(v.get("required") and v.get("default") is None)
        opt = "" if req else "?"
        default = f"={json.dumps(v['default'], ensure_ascii=False)}" if v.get("default") is not None else ""
        arg_parts.append(f"{k}{opt}: {t}{default}")
    extract = spec.get("extract") if isinstance(spec.get("extract"), dict) else {}
    fields = [str(f) for f in (extract.get("fields") or [])[:6]]
    ret = "[{" + ", ".join(fields) + "}]" if (extract.get("items") and fields) else (
        "{" + ", ".join(fields) + "}" if fields else "any"
    )
    se = " [write]" if str(spec.get("side_effect") or "read").lower() != "read" else ""
    tier = str(spec.get("tier") or "http")
    return f"{site}.{action_name}({', '.join(arg_parts)}) -> {ret} [{tier}]{se}"


def format_signatures(
    adapters: list[dict[str, Any]] | None = None,
    *,
    sites: list[str] | None = None,
    sites_dir: Path | str | None = None,
) -> list[str]:
    """Return compact 1-line signatures for all (or selected) installed adapters."""
    if adapters is None:
        adapters = hf.list_adapters(sites_dir=sites_dir)
    wanted = {str(s) for s in (sites or [])}
    lines: list[str] = []
    for adapter in adapters:
        site = str(adapter.get("site") or "")
        dom = str(adapter.get("domain") or "")
        if wanted and site not in wanted and dom not in wanted:
            continue
        for act_name, spec in sorted((adapter.get("actions") or {}).items()):
            if isinstance(spec, dict):
                lines.append(format_action_signature(site, act_name, spec))
    return lines


# --- Sandboxed AST Interpreter (zero OS/net/import/dunder access) -------------------------------

class SandboxError(RuntimeError):
    """Raised when a sandboxed program violates safety or budget constraints."""


class _ReturnSignal(Exception):
    def __init__(self, value: Any) -> None:
        self.value = value


class _BreakSignal(Exception):
    pass


class _ContinueSignal(Exception):
    pass


_BIN_OPS: dict[type[ast.operator], Callable[[Any, Any], Any]] = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: lambda a, b: a ** b if abs(b) <= 64 else (_ for _ in ()).throw(SandboxError("Exponent out of bounds")),
}

_UNARY_OPS: dict[type[ast.unaryop], Callable[[Any], Any]] = {
    ast.UAdd: operator.pos,
    ast.USub: operator.neg,
    ast.Not: operator.not_,
}

_CMP_OPS: dict[type[ast.cmpop], Callable[[Any, Any], bool]] = {
    ast.Eq: operator.eq,
    ast.NotEq: operator.ne,
    ast.Lt: operator.lt,
    ast.LtE: operator.le,
    ast.Gt: operator.gt,
    ast.GtE: operator.ge,
    ast.In: lambda a, b: a in b,
    ast.NotIn: lambda a, b: a not in b,
    ast.Is: operator.is_,
    ast.IsNot: operator.is_not,
}

_SAFE_METHODS: dict[type, frozenset[str]] = {
    str: frozenset({"lower", "upper", "strip", "lstrip", "rstrip", "split", "rsplit", "join", "replace", "startswith", "endswith", "find", "count", "title"}),
    dict: frozenset({"get", "keys", "values", "items", "copy", "update", "pop", "setdefault"}),
    list: frozenset({"append", "extend", "pop", "sort", "reverse", "copy", "count", "index"}),
    set: frozenset({"add", "discard", "union", "intersection", "difference", "copy"}),
}


class _SandboxInterpreter:
    def __init__(
        self,
        env: dict[str, Any],
        *,
        max_steps: int = MAX_PROGRAM_STEPS,
        timeout_s: float = DEFAULT_PROGRAM_TIMEOUT_S,
    ) -> None:
        self.env = dict(env)
        self.max_steps = max_steps
        self.deadline = time.monotonic() + max(0.5, float(timeout_s))
        self.steps = 0

    def _tick(self) -> None:
        self.steps += 1
        if self.steps > self.max_steps:
            raise SandboxError(f"Program exceeded max step limit ({self.max_steps})")
        if self.steps % 256 == 0 and time.monotonic() > self.deadline:
            raise SandboxError("Program exceeded execution timeout")

    def exec_block(self, stmts: list[ast.stmt], scope: dict[str, Any]) -> None:
        for stmt in stmts:
            self._exec_stmt(stmt, scope)

    def _assign_target(self, target: ast.AST, value: Any, scope: dict[str, Any]) -> None:
        if isinstance(target, ast.Name):
            if target.id.startswith("__"):
                raise SandboxError(f"Dunder identifier forbidden: {target.id}")
            scope[target.id] = value
            return
        if isinstance(target, (ast.Tuple, ast.List)):
            seq = list(value)
            if len(seq) != len(target.elts):
                raise SandboxError("Unpacking length mismatch")
            for elt, val in zip(target.elts, seq):
                self._assign_target(elt, val, scope)
            return
        if isinstance(target, ast.Subscript):
            container = self._eval(target.value, scope)
            key = self._eval(target.slice, scope)
            container[key] = value
            return
        raise SandboxError(f"Unsupported assignment target: {type(target).__name__}")

    def _exec_stmt(self, stmt: ast.stmt, scope: dict[str, Any]) -> None:
        self._tick()
        if isinstance(stmt, ast.Expr):
            self._eval(stmt.value, scope)
        elif isinstance(stmt, ast.Assign):
            val = self._eval(stmt.value, scope)
            for tgt in stmt.targets:
                self._assign_target(tgt, val, scope)
        elif isinstance(stmt, ast.AugAssign):
            cur = self._eval(stmt.target, scope)
            rhs = self._eval(stmt.value, scope)
            op = _BIN_OPS.get(type(stmt.op))
            if op is None:
                raise SandboxError(f"Unsupported augmented op: {type(stmt.op).__name__}")
            self._assign_target(stmt.target, op(cur, rhs), scope)
        elif isinstance(stmt, ast.If):
            if self._eval(stmt.test, scope):
                self.exec_block(stmt.body, scope)
            else:
                self.exec_block(stmt.orelse, scope)
        elif isinstance(stmt, ast.For):
            iterable = self._eval(stmt.iter, scope)
            for item in iterable:
                self._tick()
                self._assign_target(stmt.target, item, scope)
                try:
                    self.exec_block(stmt.body, scope)
                except _ContinueSignal:
                    continue
                except _BreakSignal:
                    break
        elif isinstance(stmt, ast.While):
            while self._eval(stmt.test, scope):
                self._tick()
                try:
                    self.exec_block(stmt.body, scope)
                except _ContinueSignal:
                    continue
                except _BreakSignal:
                    break
        elif isinstance(stmt, ast.Return):
            raise _ReturnSignal(self._eval(stmt.value, scope) if stmt.value is not None else None)
        elif isinstance(stmt, ast.Break):
            raise _BreakSignal()
        elif isinstance(stmt, ast.Continue):
            raise _ContinueSignal()
        elif isinstance(stmt, ast.Pass):
            return
        elif isinstance(stmt, ast.FunctionDef):
            if stmt.name.startswith("__"):
                raise SandboxError("Dunder function names forbidden")
            param_names = [a.arg for a in stmt.args.args]
            defaults = [self._eval(d, scope) for d in stmt.args.defaults]

            def _user_fn(*call_args: Any, **call_kwargs: Any) -> Any:
                local = dict(scope)
                offset = len(param_names) - len(defaults)
                for idx, val in enumerate(defaults):
                    local[param_names[offset + idx]] = val
                for idx, val in enumerate(call_args):
                    local[param_names[idx]] = val
                for k, v in call_kwargs.items():
                    if k not in param_names:
                        raise SandboxError(f"Unexpected keyword argument: {k}")
                    local[k] = v
                try:
                    self.exec_block(stmt.body, local)
                except _ReturnSignal as sig:
                    return sig.value
                return None

            scope[stmt.name] = _user_fn
        else:
            raise SandboxError(f"Forbidden statement in sandbox: {type(stmt).__name__}")

    def _eval(self, node: ast.AST, scope: dict[str, Any]) -> Any:
        self._tick()
        if isinstance(node, ast.Constant):
            return node.value
        if isinstance(node, ast.Name):
            if node.id.startswith("__"):
                raise SandboxError(f"Dunder name forbidden: {node.id}")
            if node.id in scope:
                return scope[node.id]
            if node.id in self.env:
                return self.env[node.id]
            raise SandboxError(f"Undefined variable: {node.id}")
        if isinstance(node, ast.List):
            return [self._eval(e, scope) for e in node.elts]
        if isinstance(node, ast.Tuple):
            return tuple(self._eval(e, scope) for e in node.elts)
        if isinstance(node, ast.Set):
            return {self._eval(e, scope) for e in node.elts}
        if isinstance(node, ast.Dict):
            return {self._eval(k, scope): self._eval(v, scope) for k, v in zip(node.keys, node.values) if k is not None}
        if isinstance(node, ast.BinOp):
            op = _BIN_OPS.get(type(node.op))
            if op is None:
                raise SandboxError(f"Unsupported binary op: {type(node.op).__name__}")
            return op(self._eval(node.left, scope), self._eval(node.right, scope))
        if isinstance(node, ast.UnaryOp):
            op = _UNARY_OPS.get(type(node.op))
            if op is None:
                raise SandboxError(f"Unsupported unary op: {type(node.op).__name__}")
            return op(self._eval(node.operand, scope))
        if isinstance(node, ast.BoolOp):
            if isinstance(node.op, ast.And):
                val: Any = True
                for v in node.values:
                    val = self._eval(v, scope)
                    if not val:
                        return val
                return val
            val = False
            for v in node.values:
                val = self._eval(v, scope)
                if val:
                    return val
            return val
        if isinstance(node, ast.Compare):
            left = self._eval(node.left, scope)
            for op_node, comp in zip(node.ops, node.comparators):
                right = self._eval(comp, scope)
                fn = _CMP_OPS.get(type(op_node))
                if fn is None:
                    raise SandboxError(f"Unsupported comparison: {type(op_node).__name__}")
                if not fn(left, right):
                    return False
                left = right
            return True
        if isinstance(node, ast.IfExp):
            return self._eval(node.body, scope) if self._eval(node.test, scope) else self._eval(node.orelse, scope)
        if isinstance(node, ast.Subscript):
            container = self._eval(node.value, scope)
            if isinstance(node.slice, ast.Slice):
                lo = self._eval(node.slice.lower, scope) if node.slice.lower is not None else None
                hi = self._eval(node.slice.upper, scope) if node.slice.upper is not None else None
                st = self._eval(node.slice.step, scope) if node.slice.step is not None else None
                return container[slice(lo, hi, st)]
            return container[self._eval(node.slice, scope)]
        if isinstance(node, ast.Attribute):
            if node.attr.startswith("_"):
                raise SandboxError(f"Private attribute access forbidden: .{node.attr}")
            obj = self._eval(node.value, scope)
            allowed = _SAFE_METHODS.get(type(obj), frozenset())
            if node.attr not in allowed:
                raise SandboxError(f"Attribute '.{node.attr}' not allowed on {type(obj).__name__}")
            return getattr(obj, node.attr)
        if isinstance(node, ast.Lambda):
            param_names = [a.arg for a in node.args.args]

            def _lam(*args: Any) -> Any:
                local = dict(scope)
                for p, v in zip(param_names, args):
                    local[p] = v
                return self._eval(node.body, local)

            return _lam
        if isinstance(node, ast.Call):
            fn = self._eval(node.func, scope)
            if not callable(fn):
                raise SandboxError("Attempted to call non-callable object")
            pos = [self._eval(a, scope) for a in node.args]
            kw = {k.arg: self._eval(k.value, scope) for k in node.keywords if k.arg is not None}
            return fn(*pos, **kw)
        if isinstance(node, (ast.ListComp, ast.GeneratorExp)):
            return self._eval_comp(node.generators, lambda s: self._eval(node.elt, s), scope, list)
        if isinstance(node, ast.SetComp):
            return self._eval_comp(node.generators, lambda s: self._eval(node.elt, s), scope, set)
        if isinstance(node, ast.DictComp):
            pairs = self._eval_comp(
                node.generators,
                lambda s: (self._eval(node.key, s), self._eval(node.value, s)),
                scope,
                list,
            )
            return dict(pairs)
        if isinstance(node, ast.JoinedStr):
            return "".join(str(self._eval(v, scope)) for v in node.values)
        if isinstance(node, ast.FormattedValue):
            return self._eval(node.value, scope)
        raise SandboxError(f"Forbidden expression in sandbox: {type(node).__name__}")

    def _eval_comp(self, generators: list[ast.comprehension], emit: Callable[[dict[str, Any]], Any], scope: dict[str, Any], out_type: type) -> Any:
        acc: list[Any] = []

        def _recurse(idx: int, cur_scope: dict[str, Any]) -> None:
            if idx == len(generators):
                acc.append(emit(cur_scope))
                return
            gen = generators[idx]
            for item in self._eval(gen.iter, cur_scope):
                self._tick()
                nxt = dict(cur_scope)
                self._assign_target(gen.target, item, nxt)
                if all(self._eval(cond, nxt) for cond in gen.ifs):
                    _recurse(idx + 1, nxt)

        _recurse(0, scope)
        return out_type(acc)


def run_program(
    code: str,
    *,
    call_fn: Callable[[str, str, dict[str, Any] | None], dict[str, Any]],
    batch_fn: Callable[[list[dict[str, Any]]], list[dict[str, Any]]] | None = None,
    max_calls: int = MAX_PROGRAM_CALLS,
    max_steps: int = MAX_PROGRAM_STEPS,
    timeout_s: float = DEFAULT_PROGRAM_TIMEOUT_S,
) -> dict[str, Any]:
    """Execute a sandboxed multi-read orchestration program with zero OS/network/import access."""
    t0 = time.perf_counter()
    try:
        tree = ast.parse(code, mode="exec")
    except SyntaxError as exc:
        raise SandboxError(f"Program syntax error: {exc}") from exc

    call_count = [0]
    progress_log: list[str] = []
    call_cap = max(1, min(MAX_PROGRAM_CALLS, int(max_calls)))

    def _guarded_call(site: str, action: str = "", args: dict[str, Any] | None = None) -> Any:
        call_count[0] += 1
        if call_count[0] > call_cap:
            raise SandboxError(f"Program exceeded max read calls ({call_cap})")
        return call_fn(str(site), str(action), dict(args) if isinstance(args, dict) else {})

    def _guarded_batch(calls: list[dict[str, Any]]) -> list[Any]:
        if not isinstance(calls, list):
            raise SandboxError("batch() requires a list of call dicts")
        if call_count[0] + len(calls) > call_cap:
            raise SandboxError(f"Program batch exceeds max read calls ({call_cap})")
        call_count[0] += len(calls)
        if batch_fn is not None:
            return batch_fn(calls)
        return [
            call_fn(str(c.get("site") or ""), str(c.get("action") or ""), dict(c.get("args") or {}))
            for c in calls
        ]

    def _guarded_each(site: str, action: str, param: str, values: list[Any], base_args: dict[str, Any] | None = None) -> list[Any]:
        calls = [
            {"site": site, "action": action, "args": {**(base_args or {}), param: val}}
            for val in values
        ]
        return _guarded_batch(calls)

    def _progress(msg: Any) -> None:
        if len(progress_log) < 50:
            progress_log.append(str(msg)[:200])

    _SAFE_TYPES = (dict, list, tuple, set, str, int, float, bool)

    def _safe_isinstance(obj: Any, cls: Any) -> bool:
        if isinstance(cls, tuple):
            if not all(c in _SAFE_TYPES for c in cls):
                raise SandboxError("isinstance() only permits pure data types")
            return isinstance(obj, cls)
        if cls not in _SAFE_TYPES:
            raise SandboxError("isinstance() only permits pure data types")
        return isinstance(obj, cls)

    safe_builtins: dict[str, Any] = {
        "call": _guarded_call,
        "batch": _guarded_batch,
        "each": _guarded_each,
        "progress": _progress,
        "isinstance": _safe_isinstance,
        "len": len,
        "min": min,
        "max": max,
        "sum": sum,
        "sorted": sorted,
        "any": any,
        "all": all,
        "enumerate": enumerate,
        "zip": zip,
        "range": lambda *a: range(*a) if len(range(*a)) <= 10000 else (_ for _ in ()).throw(SandboxError("range too large")),
        "dict": dict,
        "list": list,
        "set": set,
        "tuple": tuple,
        "str": str,
        "int": int,
        "float": float,
        "bool": bool,
        "round": round,
        "abs": abs,
    }

    interp = _SandboxInterpreter(safe_builtins, max_steps=max_steps, timeout_s=timeout_s)
    scope: dict[str, Any] = {}
    returned: Any = None
    try:
        interp.exec_block(tree.body, scope)
        returned = scope.get("result")
    except _ReturnSignal as sig:
        returned = sig.value

    return {
        "ok": True,
        "result": returned,
        "calls": call_count[0],
        "steps": interp.steps,
        "progress": progress_log,
        "ms": round((time.perf_counter() - t0) * 1000.0, 2),
    }


# --- Kept programs (persistent zero-LLM repeatable scripts) -------------------------------------

def _programs_dir(base_dir: Path | str | None = None) -> Path:
    root = Path(base_dir).expanduser() if base_dir is not None else (hf.get_headlessify_dir().parent / "programs")
    root.mkdir(parents=True, exist_ok=True)
    os.chmod(root, 0o700)
    return root


def save_kept_program(
    name: str,
    code: str,
    *,
    description: str = "",
    programs_dir: Path | str | None = None,
) -> Path:
    if not _PROGRAM_NAME_RE.fullmatch(name):
        raise ValueError(f"Invalid program name: {name!r} (use lowercase letters, digits, -, _)")
    # Validate AST parse before saving
    ast.parse(code, mode="exec")
    pdir = _programs_dir(programs_dir)
    dest = pdir / f"{name}.json"
    record = {
        "name": name,
        "description": description,
        "code": code,
        "saved_at": time.time(),
    }
    hf._write_private_text(dest, json.dumps(record, ensure_ascii=False, indent=2))
    return dest


def load_kept_program(name: str, *, programs_dir: Path | str | None = None) -> dict[str, Any]:
    if not _PROGRAM_NAME_RE.fullmatch(name):
        raise ValueError(f"Invalid program name: {name!r}")
    dest = _programs_dir(programs_dir) / f"{name}.json"
    if not dest.is_file():
        raise FileNotFoundError(f"Kept program not found: {name}")
    return json.loads(dest.read_text(encoding="utf-8"))


def list_kept_programs(*, programs_dir: Path | str | None = None) -> list[dict[str, Any]]:
    pdir = _programs_dir(programs_dir)
    out: list[dict[str, Any]] = []
    for p in sorted(pdir.glob("*.json")):
        try:
            rec = json.loads(p.read_text(encoding="utf-8"))
            out.append({"name": rec.get("name", p.stem), "description": rec.get("description", ""), "saved_at": rec.get("saved_at", 0)})
        except (OSError, ValueError):
            continue
    return out
