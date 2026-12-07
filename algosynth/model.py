"""A pure two-input, wrapping uint64 machine and its x86-64 assembly encoding.

The function ABI observes the return value only. Flags and caller-saved r11
are scratch state; input registers rdi/rsi and all callee-saved registers stay
unchanged. Programs start with the accumulator equal to the first input.
"""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Sequence


MASK = (1 << 64) - 1
OP_NAMES = (
    "mov_x", "mov_y", "const", "add_x", "add_y", "add_const",
    "sub_x", "sub_y", "sub_const", "mul_x", "mul_y", "mul_const",
    "xor_x", "xor_y", "xor_const", "and_x", "and_y", "and_const",
    "or_x", "or_y", "or_const", "bitnot", "neg", "shl", "shr",
    "rol", "ror", "lea_x", "lea_y", "lea_xy", "lea_yx",
)
_CONST_CODES = frozenset((2, 5, 8, 11, 14, 17, 20))
_OVERWRITES = frozenset((0, 1, 2, 29, 30))
_SYMBOL = re.compile(r"[A-Za-z_][A-Za-z_0-9]*\Z")


@dataclass(frozen=True)
class Op:
    code: int
    arg: int = 0

    def __post_init__(self) -> None:
        if type(self.code) is not int or not 0 <= self.code < len(OP_NAMES):
            raise ValueError("instruction code must be an integer from 0 to 30")
        if type(self.arg) is not int or not 0 <= self.arg <= MASK:
            raise ValueError("instruction argument must be an unsigned 64-bit integer")
        if self.code >= 27 and self.arg not in (1, 2, 4, 8):
            raise ValueError("LEA scale must be 1, 2, 4, or 8")

    @property
    def name(self) -> str:
        return OP_NAMES[self.code]


def _input_word(value: int) -> int:
    if type(value) is not int:
        raise ValueError("word values must be integers, not booleans")
    return value & MASK


def evaluate(program: Sequence[Op], x: int, y: int) -> int:
    """Interpret a program with modulo-2**64 arithmetic and masked shifts."""
    x, y = _input_word(x), _input_word(y)
    acc = x
    for op in program:
        code, arg = op.code, op.arg
        if code == 0:
            acc = x
        elif code == 1:
            acc = y
        elif code == 2:
            acc = arg
        elif 3 <= code <= 20:
            family, source = divmod(code - 3, 3)
            value = (x, y, arg)[source]
            if family == 0:
                acc += value
            elif family == 1:
                acc -= value
            elif family == 2:
                acc *= value
            elif family == 3:
                acc ^= value
            elif family == 4:
                acc &= value
            else:
                acc |= value
        elif code == 21:
            acc = ~acc
        elif code == 22:
            acc = -acc
        elif code in (23, 24, 25, 26):
            shift = arg & 63
            if code == 23:
                acc <<= shift
            elif code == 24:
                acc >>= shift
            elif shift:
                if code == 25:
                    acc = (acc << shift) | (acc >> (64 - shift))
                else:
                    acc = (acc >> shift) | (acc << (64 - shift))
        elif code == 27:
            acc = x + acc * arg
        elif code == 28:
            acc = y + acc * arg
        elif code == 29:
            acc = x + y * arg
        else:
            acc = y + x * arg
        acc &= MASK
    return acc


def _signed(value: int) -> int:
    return value if value < (1 << 63) else value - (1 << 64)


def _instructions(program: Sequence[Op]) -> list[str]:
    result = []
    if not program or program[0].code not in _OVERWRITES:
        result.append("movq %rdi, %rax")
    for op in program:
        code, arg = op.code, op.arg
        if code in (0, 1):
            result.append(f"movq {'%rdi' if code == 0 else '%rsi'}, %rax")
        elif code == 2:
            result.append(f"movabsq ${arg:#x}, %rax")
        elif 3 <= code <= 20:
            family, source = divmod(code - 3, 3)
            mnemonic = ("addq", "subq", "imulq", "xorq", "andq", "orq")[family]
            if source < 2:
                operand = ("%rdi", "%rsi")[source]
            elif -(1 << 31) <= _signed(arg) < (1 << 31):
                operand = f"${_signed(arg)}"
            else:
                result.append(f"movabsq ${arg:#x}, %r11")
                operand = "%r11"
            result.append(f"{mnemonic} {operand}, %rax")
        elif code in (21, 22):
            result.append(f"{'notq' if code == 21 else 'negq'} %rax")
        elif 23 <= code <= 26:
            result.append(f"{('shlq', 'shrq', 'rolq', 'rorq')[code - 23]} ${arg & 63}, %rax")
        else:
            base, index = {
                27: ("%rdi", "%rax"), 28: ("%rsi", "%rax"),
                29: ("%rdi", "%rsi"), 30: ("%rsi", "%rdi"),
            }[code]
            result.append(f"leaq ({base},{index},{arg}), %rax")
    return result


def instruction_count(program: Sequence[Op]) -> int:
    """Count emitted machine instructions, including setup and excluding RET."""
    return len(_instructions(program))


def emit_assembly(program: Sequence[Op], symbol: str = "algorithm") -> str:
    if not isinstance(symbol, str) or not _SYMBOL.fullmatch(symbol):
        raise ValueError("symbol must contain only ASCII letters, digits, and underscores")
    body = "".join(f"    {line}\n" for line in _instructions(program))
    return (
        f".text\n.globl {symbol}\n.type {symbol}, @function\n{symbol}:\n"
        f"{body}    ret\n.size {symbol}, .-{symbol}\n"
        '.section .note.GNU-stack,"",@progbits\n'
    )


def _immediate(operand: str, line: int) -> int:
    if not operand.startswith("$"):
        raise ValueError(f"line {line}: expected an immediate integer")
    value = operand[1:]
    if not re.fullmatch(r"[+-]?(?:0[xX][0-9a-fA-F]+|0[bB][01]+|[0-9]+)", value):
        raise ValueError(f"line {line}: expressions and symbolic immediates are unsupported")
    unsigned = value.lstrip("+-")
    radix = 16 if unsigned.lower().startswith("0x") else 2 if unsigned.lower().startswith("0b") else 10
    number = int(value, radix)
    if not -(1 << 63) <= number <= MASK:
        raise ValueError(f"line {line}: immediate is outside the 64-bit range")
    return number & MASK


def parse_assembly(text: str) -> list[Op]:
    """Parse one straight-line GAS function, rejecting anything unmodeled.

    A function label is optional for instruction fragments. RAX must be
    initialized before it is read; RET is mandatory. Only 64-bit operations
    in this module's machine are accepted. Large immediates may be staged in
    R11 immediately before their use, as in emit_assembly's output.
    """
    if not isinstance(text, str):
        raise ValueError("assembly source must be text")
    program: list[Op] = []
    initialized = False
    returned = False
    label: str | None = None
    declarations: set[str] = set()
    pending: tuple[int, int] | None = None
    started = False
    in_note = False
    for line_number, raw in enumerate(text.splitlines(), 1):
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        if ";" in line:
            raise ValueError(f"line {line_number}: use one instruction per line")
        if line.startswith("."):
            if pending is not None:
                raise ValueError(f"line {line_number}: R11 immediate must be consumed by the next instruction")
            if line == ".text":
                if started or returned or in_note:
                    raise ValueError(f"line {line_number}: unexpected section change")
                continue
            declaration = re.fullmatch(r"\.(?:globl|global)\s+([A-Za-z_][A-Za-z_0-9]*)", line)
            typed = re.fullmatch(r"\.type\s+([A-Za-z_][A-Za-z_0-9]*)\s*,\s*[@%]function", line)
            if declaration or typed:
                if started or returned:
                    raise ValueError(f"line {line_number}: function declarations must precede instructions")
                declarations.add((declaration or typed).group(1))
                continue
            size = re.fullmatch(r"\.size\s+([A-Za-z_][A-Za-z_0-9]*)\s*,\s*\.\s*-\s*([A-Za-z_][A-Za-z_0-9]*)", line)
            if size:
                if not returned or size.group(1) != size.group(2) or size.group(1) != label:
                    raise ValueError(f"line {line_number}: invalid function size directive")
                continue
            align = re.fullmatch(r"\.(p2align|align)\s+([0-9]+)", line)
            if align:
                amount = int(align.group(2))
                valid = 0 <= amount <= 6 if align.group(1) == "p2align" else amount in (1, 2, 4, 8, 16, 32, 64)
                if started or returned or not valid:
                    raise ValueError(f"line {line_number}: alignment is allowed only before the function body")
                continue
            if re.fullmatch(r'\.section\s+\.note\.GNU-stack\s*,\s*""\s*,\s*[@%]progbits', line):
                if not returned:
                    raise ValueError(f"line {line_number}: stack note must follow RET")
                in_note = True
                continue
            raise ValueError(f"line {line_number}: unsupported directive {line.split()[0]}")
        if line.endswith(":"):
            candidate = line[:-1].strip()
            if label is not None or started or returned or not _SYMBOL.fullmatch(candidate):
                raise ValueError(f"line {line_number}: expected one function label")
            label = candidate
            continue
        if returned or in_note:
            raise ValueError(f"line {line_number}: executable content after RET is unsupported")
        parts = line.split(None, 1)
        mnemonic = parts[0].lower()
        operands = parts[1].strip() if len(parts) == 2 else ""
        if mnemonic in ("ret", "retq") and not operands:
            if pending is not None:
                raise ValueError(f"line {line_number}: unused R11 immediate")
            if not initialized:
                raise ValueError(f"line {line_number}: return value RAX is uninitialized")
            returned = True
            continue
        if mnemonic == "nop" and not operands:
            if pending is not None:
                raise ValueError(f"line {line_number}: R11 immediate must be used immediately")
            started = True
            continue
        op: Op | None = None
        if mnemonic == "leaq":
            lea = re.fullmatch(r"(?:0)?\(\s*(%rdi|%rsi)\s*,\s*(%rax|%rdi|%rsi)\s*,\s*([1248])\s*\)\s*,\s*%rax", operands)
            codes = {("%rdi", "%rax"): 27, ("%rsi", "%rax"): 28,
                     ("%rdi", "%rsi"): 29, ("%rsi", "%rdi"): 30}
            if lea and (lea.group(1), lea.group(2)) in codes:
                op = Op(codes[lea.group(1), lea.group(2)], int(lea.group(3)))
        elif mnemonic in ("notq", "negq") and operands == "%rax":
            op = Op(21 if mnemonic == "notq" else 22)
        elif mnemonic in ("incq", "decq") and operands == "%rax":
            op = Op(5 if mnemonic == "incq" else 8, 1)
        else:
            args = [part.strip() for part in operands.split(",")]
            if mnemonic == "imulq" and len(args) == 3 and args[1:] == ["%rax", "%rax"]:
                args = [args[0], "%rax"]
            if len(args) == 2:
                source, destination = args
                if mnemonic in ("movq", "movabsq") and destination == "%r11" and source.startswith("$"):
                    if pending is not None:
                        raise ValueError(f"line {line_number}: previous R11 immediate was not consumed")
                    pending = (_immediate(source, line_number), line_number)
                    started = True
                    continue
                if destination == "%rax":
                    if mnemonic in ("movq", "movabsq"):
                        if source == "%rdi" and mnemonic == "movq":
                            op = Op(0)
                        elif source == "%rsi" and mnemonic == "movq":
                            op = Op(1)
                        elif source.startswith("$"):
                            op = Op(2, _immediate(source, line_number))
                        elif source == "%r11" and pending is not None and mnemonic == "movq":
                            op = Op(2, pending[0])
                            pending = None
                    elif mnemonic in ("addq", "subq", "imulq", "xorq", "andq", "orq"):
                        base = {"addq": 3, "subq": 6, "imulq": 9, "xorq": 12, "andq": 15, "orq": 18}[mnemonic]
                        if source in ("%rdi", "%rsi"):
                            op = Op(base + (source == "%rsi"))
                        elif source.startswith("$"):
                            value = _immediate(source, line_number)
                            if not -(1 << 31) <= _signed(value) < (1 << 31):
                                raise ValueError(f"line {line_number}: arithmetic immediates require signed 32-bit encoding; load R11 first")
                            op = Op(base + 2, value)
                        elif source == "%r11" and pending is not None:
                            op = Op(base + 2, pending[0])
                            pending = None
                        elif mnemonic in ("xorq", "subq") and source == "%rax":
                            op = Op(2, 0)
                    elif mnemonic in ("shlq", "salq", "shrq", "rolq", "rorq") and source.startswith("$"):
                        value = _immediate(source, line_number)
                        if value > 255:
                            raise ValueError(f"line {line_number}: shift immediate must fit in one unsigned byte")
                        op = Op({"shlq": 23, "salq": 23, "shrq": 24, "rolq": 25, "rorq": 26}[mnemonic], value)
        if op is None:
            raise ValueError(f"line {line_number}: unsupported instruction or operands: {line}")
        if pending is not None:
            raise ValueError(f"line {line_number}: R11 immediate must be consumed by the next instruction")
        if not initialized and op.code not in _OVERWRITES:
            raise ValueError(f"line {line_number}: instruction reads uninitialized RAX")
        if initialized or op.code != 0:
            program.append(op)
        initialized = True
        started = True
    if not returned:
        raise ValueError("assembly must end in RET")
    if declarations and (label is None or declarations != {label}):
        raise ValueError("function declarations must name the single function label")
    return program


def make_grammar(constants: Sequence[int], shifts: Sequence[int],
                 operations: Sequence[str] | None = None) -> list[Op]:
    """Build a deterministic instruction alphabet without semantic pruning.

    Operation selectors accept OP_NAMES or family names such as ``add`` and
    ``lea``. Signed constants are represented as uint64 words. Shift counts
    are masked as on x86-64; identical alphabet entries are included once.
    """
    values = []
    for value in constants:
        if type(value) is not int or not -(1 << 63) <= value <= MASK:
            raise ValueError("grammar constants must fit in a signed or unsigned 64-bit word")
        values.append(value & MASK)
    counts = []
    for shift in shifts:
        if type(shift) is not int or not 0 <= shift <= MASK:
            raise ValueError("grammar shifts must be unsigned 64-bit integers")
        counts.append(shift & 63)
    if operations is None:
        selected = set(range(len(OP_NAMES)))
    else:
        selected = set()
        aliases = {"mov": (0, 1, 2), "not": (21,), "lea": (27, 28, 29, 30)}
        aliases.update({name: tuple(range(start, start + 3)) for name, start in
                        (("add", 3), ("sub", 6), ("mul", 9), ("xor", 12), ("and", 15), ("or", 18))})
        for name in operations:
            if not isinstance(name, str):
                raise ValueError("grammar operation names must be strings")
            if name in OP_NAMES:
                selected.add(OP_NAMES.index(name))
            elif name in aliases:
                selected.update(aliases[name])
            else:
                raise ValueError(f"unknown grammar operation: {name}")
    result = []
    for code in range(len(OP_NAMES)):
        if code not in selected:
            continue
        arguments = values if code in _CONST_CODES else counts if 23 <= code <= 26 else (1, 2, 4, 8) if code >= 27 else (0,)
        result.extend(Op(code, argument) for argument in arguments)
    return list(dict.fromkeys(result))


def program_json(program: Sequence[Op]) -> list[dict[str, int]]:
    return [{"code": op.code, "arg": op.arg} for op in program]


def program_from_json(value: object) -> list[Op]:
    if not isinstance(value, list):
        raise ValueError("program must be a list of instruction objects")
    result = []
    for index, item in enumerate(value):
        if not isinstance(item, dict) or set(item) != {"code", "arg"}:
            raise ValueError(f"instruction {index} must have exactly code and arg fields")
        try:
            result.append(Op(item["code"], item["arg"]))
        except ValueError as error:
            raise ValueError(f"instruction {index}: {error}") from error
    return result
