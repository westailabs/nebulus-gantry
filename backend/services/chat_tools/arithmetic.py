"""Safe arithmetic parser for the calculator tool. Never uses eval."""
from __future__ import annotations

import ast
import operator
from typing import Callable

MAX_EXPRESSION_CHARS = 200
MAX_ABS_VALUE = 1e12
MAX_POW_EXPONENT = 12

_BIN_OPS: dict[type, Callable[[float, float], float]] = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}
_UNARY_OPS: dict[type, Callable[[float], float]] = {
    ast.UAdd: operator.pos,
    ast.USub: operator.neg,
}


class ArithmeticError(ValueError):
    """Raised when an expression is not a safe arithmetic formula."""


def evaluate_arithmetic(expression: str) -> float:
    """Parse and evaluate a numeric expression with a restricted AST walk.

    Allowed: numbers, parentheses, unary +/-, and + - * / // % **.
    Names, calls, attributes, and comprehensions are rejected.
    """
    if not isinstance(expression, str):
        raise ArithmeticError("expression must be a string")
    text = expression.strip()
    if not text:
        raise ArithmeticError("expression is empty")
    if len(text) > MAX_EXPRESSION_CHARS:
        raise ArithmeticError("expression is too long")
    try:
        tree = ast.parse(text, mode="eval")
    except SyntaxError as exc:
        raise ArithmeticError("expression is not valid arithmetic") from exc
    value = _eval_node(tree.body)
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        raise ArithmeticError("expression did not produce a number")
    number = float(value)
    if number != number or abs(number) == float("inf"):  # NaN or inf
        raise ArithmeticError("expression produced a non-finite result")
    if abs(number) > MAX_ABS_VALUE:
        raise ArithmeticError("result is out of range")
    return number


def _eval_node(node: ast.AST) -> float:
    if isinstance(node, ast.Constant):
        return _eval_constant(node)
    if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY_OPS:
        return _UNARY_OPS[type(node.op)](_eval_node(node.operand))
    if isinstance(node, ast.BinOp) and type(node.op) in _BIN_OPS:
        return _eval_binop(node)
    raise ArithmeticError("expression contains a disallowed operation")


def _eval_constant(node: ast.Constant) -> float:
    value = node.value
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ArithmeticError("only numeric literals are allowed")
    number = float(value)
    if abs(number) > MAX_ABS_VALUE:
        raise ArithmeticError("literal is out of range")
    return number


def _eval_binop(node: ast.BinOp) -> float:
    left = _eval_node(node.left)
    right = _eval_node(node.right)
    if isinstance(node.op, ast.Pow):
        if abs(right) > MAX_POW_EXPONENT:
            raise ArithmeticError("exponent is out of range")
        if left == 0 and right < 0:
            raise ArithmeticError("division by zero")
    if isinstance(node.op, (ast.Div, ast.FloorDiv, ast.Mod)) and right == 0:
        raise ArithmeticError("division by zero")
    try:
        result = _BIN_OPS[type(node.op)](left, right)
    except (OverflowError, ZeroDivisionError, TypeError, ValueError) as exc:
        raise ArithmeticError("arithmetic failed") from exc
    if isinstance(result, complex):
        raise ArithmeticError("expression did not produce a real number")
    try:
        return float(result)
    except (TypeError, ValueError) as exc:
        raise ArithmeticError("expression did not produce a real number") from exc
