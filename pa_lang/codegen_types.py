"""Shared LLVM IR types, constants, builder wrapper, and type helpers for Pa codegen."""
from __future__ import annotations

from . import _ir as ir
from .types import (
    BYTES_VIEW, I32, I64, STR_VIEW, U8, U32, U64,
    FixedList, Span, StackVec, StructT, Type, Vec, resolve,
)

UNSIGNED = (U8, U32, U64)
INT_SCALARS = (I32, I64, U8, U32, U64)

PTR = ir.PointerType()
PTRT = PTR
I1, I8, I32T, I64T = ir.IntType(1), ir.IntType(8), ir.IntType(32), ir.IntType(64)
I1T, I8T = I1, I8
F32T, F64T, VOIDT = ir.FloatType(), ir.DoubleType(), ir.VoidType()
VEC = ir.LiteralStructType([PTR, I64T, I64T])
CSR = ir.LiteralStructType([VEC, VEC])
VIEW = ir.LiteralStructType([PTR, I64T])
RAII_NODE = ir.LiteralStructType([PTR, PTR, PTR])
PAARG = ir.LiteralStructType([I32T, I32T, I64T, F64T, PTR, I64T])
PARET = ir.LiteralStructType([I64T, F64T, PTR, I64T])
TAG_INT, TAG_FLOAT, TAG_BOOL, TAG_STR, TAG_BUF, TAG_VOID = range(6)


class PBuilder(ir.IRBuilder):
    """IRBuilder that reports every pointer as the opaque `ptr` type (llvmlite tracks typed ones)."""

    def gep(self, *a, **k):
        r = super().gep(*a, **k)
        r.type = PTR
        return r

    def alloca(self, *a, **k):
        r = super().alloca(*a, **k)
        r.type = PTR
        return r


class CodegenError(Exception):
    def __init__(self, msg: str, node=None):
        super().__init__(msg)
        self.line = getattr(node, "lineno", 0)


def is_agg(t: Type) -> bool:
    return isinstance(resolve(t), (FixedList, Vec, StackVec, StructT))


def is_view(t: Type) -> bool:
    r = resolve(t)
    return isinstance(r, Span) or r in (STR_VIEW, BYTES_VIEW)


def is_int(t: Type) -> bool:
    return t in INT_SCALARS


def ci(n: int, ty=I32T) -> ir.Constant:
    return ir.Constant(ty, n)
