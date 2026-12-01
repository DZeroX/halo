#!/usr/bin/env python3
"""Write a minimal GGUF header (a small dense model) to each path given, so
the memory plan can size its KV cache. Empty stub weights have no header,
and a KV cache the plan cannot size makes halo preload just one model.

  python3 tests/fixtures/gguf_stub.py <file.gguf>...
"""
import struct
import sys


def s(x):
    b = x.encode()
    return struct.pack("<Q", len(b)) + b


def u32(key, n):
    return s("stub." + key) + struct.pack("<I", 4) + struct.pack("<I", n)


kv = [u32("block_count", 4), u32("attention.head_count", 8), u32("attention.head_count_kv", 2),
      u32("attention.key_length", 64), u32("attention.value_length", 64)]
header = (b"GGUF" + struct.pack("<IQQ", 3, 0, len(kv) + 1)
          + s("general.architecture") + struct.pack("<I", 8) + s("stub") + b"".join(kv))
for path in sys.argv[1:]:
    with open(path, "wb") as fh:
        fh.write(header)
