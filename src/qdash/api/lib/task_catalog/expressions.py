"""Restricted, side-effect-free evaluation of constant expressions in task sources.

Task metadata is read from source without importing it, so default values such as
``interval = 150 * 1024`` or ``time_range = (2.0, np.log10(500_000), 51)`` are
evaluated from the AST by this module. The accepted language is deliberately small:

- Literals: ``str``, ``int``, ``float``, and ``bool`` constants. ``None``, bytes,
  complex numbers, and ellipsis are rejected.
- Collections: tuple and list displays whose items are themselves accepted
  expressions. Dict and set displays, comprehensions, starred items, and slicing
  are rejected.
- Names: a bare name is looked up in the namespace the caller passes; an unknown
  name is unresolved and rejected. Attribute access is rejected.
- Unary operators: ``+x`` and ``-x``.
- Binary operators: ``+``, ``-``, ``*``, ``/``, ``//``, ``%``, and ``**``. ``%`` is
  numeric modulo only; string formatting is rejected.
- Math calls: ``math.<fn>(...)`` and ``np.<fn>(...)`` for the functions in
  ``MATH_FUNCTIONS``, with positional arguments only. The call is dispatched to the
  standard ``math`` module; ``numpy`` is never imported.

Resource limits keep a declaration from exhausting memory or time:

- An expression may contain at most ``MAX_EXPRESSION_NODES`` AST nodes; nesting
  too deep for the interpreter is rejected.
- Exponents are capped at ``MAX_POWER_EXPONENT``, and every integer, including an
  estimate of a power before it is computed, at ``MAX_INT_BITS`` bits.
- Sequence concatenation and repetition may produce at most ``MAX_SEQUENCE_LENGTH``
  items or characters.
- A result may contain at most ``MAX_VALUE_NODES`` values, counting every
  occurrence of a container that is referenced more than once.

Every number in a result must be finite and real: ``inf`` and ``nan`` (from
overflow, a literal such as ``1e999``, or a math function) and complex results are
rejected, because the catalog is serialized as strict JSON. Rejected input raises
``UnsupportedExpressionError``; arithmetic failures such as division by zero raise
the underlying ``ArithmeticError``, ``TypeError``, or ``ValueError``. Callers catch
``EVALUATION_ERRORS`` to treat any of them as "not statically known".
"""

from __future__ import annotations

import ast
import itertools
import math
import operator
from typing import TYPE_CHECKING, Any, Final

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

SAFE_CONSTANT_TYPES: Final = (str, int, float, bool, tuple, list)
MAX_EXPRESSION_NODES: Final = 10_000
MAX_POWER_EXPONENT: Final = 1024
MAX_INT_BITS: Final = 4096
MAX_SEQUENCE_LENGTH: Final = 100_000
MAX_VALUE_NODES: Final = 200_000

BINARY_OPERATORS: Final[dict[type[ast.operator], Callable[[Any, Any], Any]]] = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}
UNARY_OPERATORS: Final[dict[type[ast.unaryop], Callable[[Any], Any]]] = {
    ast.UAdd: operator.pos,
    ast.USub: operator.neg,
}
MATH_FUNCTIONS: Final[dict[str, Callable[..., float]]] = {
    "log": math.log,
    "log10": math.log10,
    "sqrt": math.sqrt,
}
MATH_MODULE_NAMES: Final = frozenset({"math", "np"})

_SEQUENCE_TYPES: Final = (str, tuple, list)


class UnsupportedExpressionError(ValueError):
    """The expression is outside the language or the limits this module evaluates."""


EVALUATION_ERRORS: Final = (ArithmeticError, TypeError, ValueError)


def evaluate_expression(node: ast.expr, namespace: Mapping[str, object]) -> object:
    """Evaluate ``node`` with the restricted rules described in the module docstring.

    Parameters
    ----------
    node : ast.expr
        Expression to evaluate. It is never compiled or executed.
    namespace : Mapping[str, object]
        Values of the names the expression may reference.

    Raises
    ------
    UnsupportedExpressionError
        If the expression uses an unsupported form or an unresolved name, exceeds a
        resource limit, or yields a non-finite or complex number.
    ArithmeticError, TypeError, ValueError
        If evaluating a supported form fails, for example on division by zero.

    """
    if any(True for _ in itertools.islice(ast.walk(node), MAX_EXPRESSION_NODES, None)):
        raise UnsupportedExpressionError("expression is too large")
    try:
        value = _evaluate(node, namespace)
    except RecursionError:
        raise UnsupportedExpressionError("expression is nested too deeply") from None
    return validate_value(value)


def validate_value(value: object) -> object:
    """Return ``value`` unchanged when it is a bounded value of finite real numbers.

    Lists, tuples, sets, and dict keys and values are checked recursively.

    Raises
    ------
    UnsupportedExpressionError
        If ``value`` is, or contains, ``inf``, ``nan``, a complex number, or an
        integer over ``MAX_INT_BITS`` bits, or contains more than
        ``MAX_VALUE_NODES`` values.

    """
    budget = MAX_VALUE_NODES
    pending: list[object] = [value]
    while pending:
        budget -= 1
        if budget < 0:
            raise UnsupportedExpressionError("value is too large")
        item = pending.pop()
        if isinstance(item, dict):
            pending.extend(item.keys())
            pending.extend(item.values())
        elif isinstance(item, (tuple, list, set, frozenset)):
            pending.extend(item)
        else:
            check_scalar(item)
    return value


def check_scalar(value: object) -> object:
    """Return ``value`` unless it is a non-finite, complex, or oversized number.

    Raises
    ------
    UnsupportedExpressionError
        If ``value`` is ``inf``, ``nan``, complex, or an integer over
        ``MAX_INT_BITS`` bits.

    """
    if isinstance(value, complex):
        raise UnsupportedExpressionError("complex values are not supported")
    if isinstance(value, float) and not math.isfinite(value):
        raise UnsupportedExpressionError("non-finite values are not supported")
    if isinstance(value, int) and value.bit_length() > MAX_INT_BITS:
        raise UnsupportedExpressionError("integer is too large")
    return value


def _evaluate(node: ast.expr, namespace: Mapping[str, object]) -> object:
    if isinstance(node, ast.Constant):
        return _evaluate_constant(node)
    if isinstance(node, (ast.Tuple, ast.List)):
        return _evaluate_sequence(node, namespace)
    if isinstance(node, ast.Name):
        return _evaluate_name(node, namespace)
    if isinstance(node, ast.BinOp):
        return _evaluate_binary(node, namespace)
    if isinstance(node, ast.UnaryOp):
        return _evaluate_unary(node, namespace)
    if isinstance(node, ast.Call):
        return _evaluate_math_call(node, namespace)
    raise UnsupportedExpressionError("unsupported parameter expression")


def _evaluate_constant(node: ast.Constant) -> object:
    # bool is an int subclass and str is checked explicitly, so None, bytes,
    # complex, and Ellipsis are the constants rejected here.
    if isinstance(node.value, SAFE_CONSTANT_TYPES):
        return check_scalar(node.value)
    raise UnsupportedExpressionError("unsupported parameter expression")


def _evaluate_sequence(
    node: ast.Tuple | ast.List, namespace: Mapping[str, object]
) -> tuple[object, ...] | list[object]:
    values = [_evaluate(item, namespace) for item in node.elts]
    return tuple(values) if isinstance(node, ast.Tuple) else values


def _evaluate_name(node: ast.Name, namespace: Mapping[str, object]) -> object:
    if node.id not in namespace:
        raise UnsupportedExpressionError(f"unresolved name: {node.id}")
    return namespace[node.id]


def _evaluate_binary(node: ast.BinOp, namespace: Mapping[str, object]) -> object:
    apply = BINARY_OPERATORS.get(type(node.op))
    if apply is None:
        raise UnsupportedExpressionError("unsupported parameter expression")
    left = _evaluate(node.left, namespace)
    right = _evaluate(node.right, namespace)
    _check_operands(node.op, left, right)
    return check_scalar(apply(left, right))


def _check_operands(op: ast.operator, left: object, right: object) -> None:
    """Reject operations whose result would exceed a resource limit before computing it."""
    if isinstance(op, ast.Mod) and not (_is_number(left) and _is_number(right)):
        raise UnsupportedExpressionError("% is supported for numbers only")
    if isinstance(op, ast.Pow):
        _check_power(left, right)
    elif isinstance(op, ast.Add):
        _check_concatenation(left, right)
    elif isinstance(op, ast.Mult):
        _check_repetition(left, right)


def _is_number(value: object) -> bool:
    return isinstance(value, (int, float))


def _check_power(base: object, exponent: object) -> None:
    if not isinstance(exponent, (int, float)):
        return
    if abs(exponent) > MAX_POWER_EXPONENT:
        raise UnsupportedExpressionError("exponent is too large")
    if (
        isinstance(base, int)
        and isinstance(exponent, int)
        and exponent > 0
        and base.bit_length() * exponent > MAX_INT_BITS
    ):
        raise UnsupportedExpressionError("integer is too large")


def _check_concatenation(left: object, right: object) -> None:
    if (
        isinstance(left, _SEQUENCE_TYPES)
        and isinstance(right, _SEQUENCE_TYPES)
        and len(left) + len(right) > MAX_SEQUENCE_LENGTH
    ):
        raise UnsupportedExpressionError("concatenated sequence is too long")


def _check_repetition(left: object, right: object) -> None:
    for sequence, count in ((left, right), (right, left)):
        if (
            isinstance(sequence, _SEQUENCE_TYPES)
            and isinstance(count, int)
            and len(sequence) * count > MAX_SEQUENCE_LENGTH
        ):
            raise UnsupportedExpressionError("repeated sequence is too long")


def _evaluate_unary(node: ast.UnaryOp, namespace: Mapping[str, object]) -> object:
    apply = UNARY_OPERATORS.get(type(node.op))
    if apply is None:
        raise UnsupportedExpressionError("unsupported parameter expression")
    return apply(_evaluate(node.operand, namespace))


def _evaluate_math_call(node: ast.Call, namespace: Mapping[str, object]) -> float:
    func = node.func
    if (
        not isinstance(func, ast.Attribute)
        or not isinstance(func.value, ast.Name)
        or func.value.id not in MATH_MODULE_NAMES
        or func.attr not in MATH_FUNCTIONS
        or node.keywords
        or any(isinstance(arg, ast.Starred) for arg in node.args)
    ):
        raise UnsupportedExpressionError("unsupported parameter expression")
    arguments = [_evaluate(arg, namespace) for arg in node.args]
    for argument in arguments:
        if not _is_number(argument):
            raise TypeError(f"{func.attr}() expects real numbers")
    result = MATH_FUNCTIONS[func.attr](*arguments)
    check_scalar(result)
    return result
