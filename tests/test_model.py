import ctypes
from pathlib import Path
import random
import shutil
import subprocess
import tempfile
import unittest

from algosynth.model import (
    MASK, Op, emit_assembly, evaluate, instruction_count, make_grammar,
    parse_assembly, program_from_json, program_json,
)


class ModelTests(unittest.TestCase):
    def test_wrapping_and_shifts(self):
        self.assertEqual(evaluate([Op(5, 1)], MASK, 0), 0)
        self.assertEqual(evaluate([Op(6)], 13, 0), 0)
        self.assertEqual(evaluate([Op(11, MASK)], 3, 0), MASK - 2)
        self.assertEqual(evaluate([Op(24, 63)], 1 << 63, 0), 1)
        for opcode in (23, 24, 25, 26):
            self.assertEqual(evaluate([Op(opcode, 64)], MASK, 0), MASK)
        self.assertEqual(evaluate([Op(25, 1)], 1 << 63, 0), 1)
        self.assertEqual(evaluate([Op(26, 1)], 1, 0), 1 << 63)

    def test_json_validation(self):
        program = [Op(29, 2), Op(5, MASK)]
        self.assertEqual(program_from_json(program_json(program)), program)
        for value in ({}, [{}], [{"code": True, "arg": 0}],
                      [{"code": 31, "arg": 0}], [{"code": 5, "arg": -1}],
                      [{"code": 5, "arg": False}],
                      [{"code": 5, "arg": 1, "extra": 0}],
                      [{"code": 29, "arg": 3}]):
            with self.subTest(value=value), self.assertRaises(ValueError):
                program_from_json(value)

    def test_parser_accepts_reference(self):
        reference = ".text\n.globl baseline\nbaseline:\nmovq %rdi, %rax\naddq %rsi, %rax\naddq %rsi, %rax\nret\n"
        self.assertEqual(parse_assembly(reference), [Op(4), Op(4)])
        self.assertEqual(parse_assembly("xorq %rax, %rax\nret"), [Op(2, 0)])
        self.assertEqual(parse_assembly("leaq (%rdi,%rsi,2), %rax\nret"), [Op(29, 2)])
        self.assertEqual(parse_assembly("movq %rdi,%rax\nimulq $3,%rax,%rax\nret"), [Op(11, 3)])

    def test_parser_rejects_unmodeled_behavior(self):
        rejected = (
            "ret", "addq %rdi,%rax\nret", "movl %edi,%eax\nret",
            "movq %rdi,%rax\ncall other\nret", "movq (%rdi),%rax\nret",
            "movq %rdi,%rax\njmp end\nret", "movq %rdi,%rax\nret\nnop",
            "first:\nmovq %rdi,%rax\nret\nsecond:\nret",
            ".byte 0x90\nmovq %rdi,%rax\nret", ".include \"evil.s\"\nret",
            ".intel_syntax noprefix\nmov rax,rdi\nret",
            "movq %rdi,%rax; ret", "movq %rdi,%rax\n.p2align 4\nret",
            ".p2align 4,0xcc\nmovq %rdi,%rax\nret",
            "movq %rdi,%rax\nshlq $256,%rax\nret",
            "movq %rdi,%rax\naddq $0x100000000,%rax\nret",
            "movabsq $0x100000000,%r11\nmovq %rdi,%rax\naddq %r11,%rax\nret",
            "movq %rdi,%rax\nmovabsq $0x100000000,%r11\nret",
            "movq %rdi,%rax\naddq %r11,%rax\nret",
            ".globl wrong\nright:\nmovq %rdi,%rax\nret",
            ".section .note.GNU-stack,\"\",@progbits\nmovq %rdi,%rax\nret",
            "movabsq %rdi,%rax\nret", "movq %rdi,%rax\naddq %rax,%rdi\nret",
        )
        for source in rejected:
            with self.subTest(source=source), self.assertRaises(ValueError):
                parse_assembly(source)

    def test_instruction_count(self):
        self.assertEqual(instruction_count([]), 1)
        self.assertEqual(instruction_count([Op(29, 2)]), 1)
        self.assertEqual(instruction_count([Op(4), Op(4)]), 3)
        self.assertEqual(instruction_count([Op(5, MASK)]), 2)
        self.assertEqual(instruction_count([Op(5, 1 << 40)]), 3)

    def test_grammar(self):
        grammar = make_grammar([-1, 1, 1], [1, 64], ["add", "rol", "lea_xy"])
        self.assertIn(Op(5, MASK), grammar)
        self.assertIn(Op(25, 0), grammar)
        self.assertIn(Op(29, 8), grammar)
        self.assertEqual(len(grammar), len(set(grammar)))
        self.assertEqual(make_grammar([], [], []), [])
        for arguments in (([True], [], None), ([], [-1], None), ([], [], ["unknown"])):
            with self.subTest(arguments=arguments), self.assertRaises(ValueError):
                make_grammar(*arguments)

    @unittest.skipUnless(shutil.which("cc"), "native validation requires cc")
    def test_all_operations_match_native(self):
        programs = [[]]
        for opcode in range(31):
            args = (1, 2, 4, 8) if opcode >= 27 else (0, 1, 31, 63, 64, 127, MASK) if opcode >= 23 else (0, 1, (1 << 31) - 1, 1 << 31, 1 << 63, MASK) if opcode in (2, 5, 8, 11, 14, 17, 20) else (0,)
            programs.extend([Op(opcode, arg)] for arg in args)
        rng = random.Random(4491)
        alphabet = make_grammar([0, 1, 7, 1 << 63, MASK], [0, 1, 17, 63])
        programs.extend([rng.choice(alphabet) for _ in range(6)] for _ in range(40))
        values = (0, 1, 2, (1 << 31) - 1, 1 << 32, (1 << 63) - 1, 1 << 63, MASK)
        pairs = [(x, y) for x in values for y in values]
        pairs.extend((rng.getrandbits(64), rng.getrandbits(64)) for _ in range(64))
        with tempfile.TemporaryDirectory() as directory:
            assembly = Path(directory) / "functions.s"
            library = Path(directory) / "functions.so"
            assembly.write_text("\n".join(emit_assembly(program, f"candidate_{index}") for index, program in enumerate(programs)))
            subprocess.run(["cc", "-shared", "-fPIC", str(assembly), "-o", str(library)], check=True, capture_output=True, text=True)
            native = ctypes.CDLL(str(library))
            for index, program in enumerate(programs):
                function = getattr(native, f"candidate_{index}")
                function.argtypes = (ctypes.c_uint64, ctypes.c_uint64)
                function.restype = ctypes.c_uint64
                reparsed = parse_assembly(emit_assembly(program))
                for x, y in pairs:
                    expected = evaluate(program, x, y)
                    with self.subTest(program=index, x=x, y=y):
                        self.assertEqual(function(x, y), expected)
                        self.assertEqual(evaluate(reparsed, x, y), expected)


if __name__ == "__main__":
    unittest.main()
