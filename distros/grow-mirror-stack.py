"""Give the threads of Alpine's cephfs-mirror an 8 MiB stack.

PeerReplayer::propagate_deleted_entries allocates 512 dirent records on the
stack, which exceeds musl's default thread stack. The size is requested through
PT_GNU_STACK; the executable permissions and every other ELF byte stay as they
are. modifications.json in the notice directory records the change.

  python3 grow-mirror-stack.py /usr/bin/cephfs-mirror /usr/share/ceph-testcontainers
"""
import hashlib
import json
from pathlib import Path
import struct
import sys

binary, notice = map(Path, sys.argv[1:])
original = binary.read_bytes()
if original[:6] != b'\x7fELF\x02\x01':
    raise SystemExit('Expected a little-endian ELF64 cephfs-mirror')
machine = struct.unpack_from('<H', original, 18)[0]
if machine not in (62, 183):
    raise SystemExit('Expected AMD64 or ARM64 cephfs-mirror')
offset = struct.unpack_from('<Q', original, 32)[0]
stride, count = struct.unpack_from('<HH', original, 54)
if stride != 56 or offset + stride * count > len(original):
    raise SystemExit('Invalid ELF program header table')
headers = [offset + stride * i for i in range(count)
           if struct.unpack_from('<I', original, offset + stride * i)[0] == 0x6474e551]
if len(headers) != 1:
    raise SystemExit('Expected exactly one PT_GNU_STACK header')
field = headers[0] + 40
before = struct.unpack_from('<Q', original, field)[0]
after = max(before, 8 * 1024 * 1024)
modified = bytearray(original)
struct.pack_into('<Q', modified, field, after)
assert modified[:field] == original[:field] and modified[field + 8:] == original[field + 8:]
binary.write_bytes(modified)
notice.mkdir(parents=True, exist_ok=True)
(notice / 'modifications.json').write_text(json.dumps({
    'file': str(binary), 'change': 'PT_GNU_STACK p_memsz',
    'before_bytes': before, 'after_bytes': after,
    'original_sha256': hashlib.sha256(original).hexdigest(),
    'modified_sha256': hashlib.sha256(modified).hexdigest(),
    'reason': 'CephFS mirror uses a stack allocation larger than the musl default',
}, indent=2) + '\n')
