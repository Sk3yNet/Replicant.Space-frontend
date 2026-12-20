"""Each module has its own `_now()` / `_ts()`: in some they give datetimes (engine_base and the engine mixins that
star-import it), in others float seconds (chase_engine, rockmining, tf_engine …). 1.613.0 copied
`(_now() - _ts(t)).total_seconds()` from a datetime module into chase_engine, where both are floats: rock_chase_pass
crashed every tick for a day and every rock chaser sat idle. This check reads every module and flags mixing the two."""
import ast
import pathlib

import rsweb

SRC = pathlib.Path(rsweb.__file__).parent
HELPERS = ("_now", "_ts")


def _kinds(tree: ast.Module) -> dict[str, str]:
    """helper name -> 'float' | 'datetime' | 'other' for this module (its own def, else engine_base's via *)."""
    out: dict[str, str] = {}
    star = any(isinstance(n, ast.ImportFrom) and n.module in ("engine_base", "automations") and n.names[0].name == "*"
               for n in tree.body)
    if star:
        out = {"_now": "datetime", "_ts": "datetime"}
    for n in tree.body:
        if isinstance(n, ast.FunctionDef) and n.name in HELPERS:
            ann = ast.unparse(n.returns) if n.returns else ""
            out[n.name] = "float" if "float" in ann else "datetime" if "datetime" in ann else "other"
    return out


def _calls(node: ast.AST, kinds: dict[str, str], kind: str) -> bool:
    return any(isinstance(c, ast.Call) and isinstance(c.func, ast.Name) and kinds.get(c.func.id) == kind
               for c in ast.walk(node))


def _numeric(node: ast.AST) -> bool:
    if isinstance(node, ast.Constant):
        return isinstance(node.value, (int, float)) and not isinstance(node.value, bool)
    if isinstance(node, ast.Name):
        return node.id.isupper()                      # a constant such as FULL_HOLD_S
    if isinstance(node, ast.Attribute):
        return node.attr.isupper()                    # rm.FULL_HOLD_S
    if isinstance(node, ast.BinOp):
        return _numeric(node.left) and _numeric(node.right)
    return False


def test_time_helpers_are_used_as_the_module_defines_them():
    bad = []
    for p in sorted(SRC.glob("*.py")):
        tree = ast.parse(p.read_text(), str(p))
        kinds = _kinds(tree)
        if not kinds:
            continue
        for n in ast.walk(tree):
            # float seconds have no .total_seconds()
            if isinstance(n, ast.Attribute) and n.attr == "total_seconds" and isinstance(n.value, ast.BinOp) \
                    and isinstance(n.value.op, ast.Sub) and _calls(n.value, kinds, "float"):
                bad.append(f"{p.name}:{n.lineno} .total_seconds() on float _now()/_ts()")
            # a datetime difference is a timedelta: comparing it with a number raises TypeError
            if isinstance(n, ast.Compare) and isinstance(n.left, ast.BinOp) and isinstance(n.left.op, ast.Sub) \
                    and _calls(n.left, kinds, "datetime") and any(_numeric(c) for c in n.comparators):
                bad.append(f"{p.name}:{n.lineno} timedelta from _now()/_ts() compared with a number")
    assert not bad, "\n".join(bad)
