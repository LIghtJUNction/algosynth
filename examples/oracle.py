#!/usr/bin/env python3
import sys

for line in sys.stdin:
    x, y = map(int, line.split())
    print(((x ^ y) + 7) & ((1 << 64) - 1))
