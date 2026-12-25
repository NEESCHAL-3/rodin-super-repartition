#!/usr/bin/env python3
import json
import struct
import subprocess
import sys
import tempfile
import uuid
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
p = json.loads((ROOT / 'profiles' / 'rodin.json').read_text())
assert p['sector_size'] == 4096
assert p['disk_bytes'] == 264_484_421_632
assert p['disk_lbas'] == 64_571_392
stock = {k: tuple(v['stock']) for k, v in p['partitions'].items()}
dev = {k: tuple(v['development']) for k, v in p['partitions'].items()}
order = ['super', 'ffu', 'mem', 'countrycode_a', 'countrycode_b', 'oops', 'charger', 'rescue', 'blackbox', 'userdata', 'flashinfo']
for L in (stock, dev):
    for a, b in zip(order, order[1:]):
        assert L[a][1] + 1 == L[b][0], (a, b)
assert (stock['super'][1] - stock['super'][0] + 1) * 4096 == 11 * 1024**3
assert (dev['super'][1] - dev['super'][0] + 1) * 4096 == 20 * 1024**3
shift = dev['ffu'][0] - stock['ffu'][0]
assert shift == 2_359_296 and shift * 4096 == 9 * 1024**3
for n in ['ffu', 'mem', 'countrycode_a', 'countrycode_b', 'oops', 'charger', 'rescue', 'blackbox']:
    assert dev[n][0] - stock[n][0] == shift and dev[n][1] - stock[n][1] == shift
assert dev['super'][0] == stock['super'][0]
assert dev['userdata'][1] == stock['userdata'][1]
assert dev['flashinfo'] == stock['flashinfo']
assert (dev['userdata'][1] - dev['userdata'][0] + 1) * 4096 == 240_506_601_472
print('rodin GPT geometry: OK')

# ---------------------------------------------------------------------------
# 512 GiB (12 GB / 512 GB variant) coverage.
#
# super (#83) through blackbox (#91) are identical to the 256 GiB profile; only
# the disk tail differs: userdata (#92) end, flashinfo (#93) and the backup GPT.
# ---------------------------------------------------------------------------
SS = 4096
FLASHINFO_LBAS = 4096
DISK_LBAS = {'256g': 64_571_392, '512g': 129_153_024}
DISK_BYTES = {'256g': 264_484_421_632, '512g': 529_010_786_304}
STOCK_USERDATA = {'256g': 250_170_277_888, '512g': 514_696_642_560}
DEV_USERDATA = {'256g': 240_506_601_472, '512g': 505_032_966_144}


def tail_geometry(disk):
    flashinfo_e = disk - 9
    flashinfo_s = flashinfo_e - FLASHINFO_LBAS + 1
    return dict(backup_header=disk - 1, backup_entries=disk - 8,
                flashinfo=(flashinfo_s, flashinfo_e), userdata_end=flashinfo_s - 1)


def expected_layout(disk, key):
    t = tail_geometry(disk)
    L = {k: tuple(v[key]) for k, v in p['partitions'].items()}
    L['userdata'] = (L['userdata'][0], t['userdata_end'])
    L['flashinfo'] = t['flashinfo']
    return L


for cap, disk in DISK_LBAS.items():
    assert disk * SS == DISK_BYTES[cap]
    t = tail_geometry(disk)
    for key, sizes in (('stock', STOCK_USERDATA), ('development', DEV_USERDATA)):
        L = expected_layout(disk, key)
        for a, b in zip(order, order[1:]):
            assert L[a][1] + 1 == L[b][0], (cap, key, a, b)
        assert L['flashinfo'][1] + 1 == t['backup_entries']
        assert (L['userdata'][1] - L['userdata'][0] + 1) * SS == sizes[cap], (cap, key)
    # partitions #83..#91 keep the 256 GiB LBAs on the 512 GiB variant
    for n in order[:9]:
        assert expected_layout(disk, 'stock')[n] == stock[n]
        assert expected_layout(disk, 'development')[n] == dev[n]
assert tail_geometry(DISK_LBAS['256g'])['userdata_end'] == stock['userdata'][1]
assert tail_geometry(DISK_LBAS['256g'])['flashinfo'] == stock['flashinfo']
assert tail_geometry(DISK_LBAS['256g'])['backup_header'] == p['gpt']['backup_header_lba']
assert tail_geometry(DISK_LBAS['512g']) == dict(backup_header=129_153_023, backup_entries=129_153_016,
                                               flashinfo=(129_148_920, 129_153_015), userdata_end=129_148_919)
print('rodin 256/512 GiB tail geometry: OK')


def crc32(b):
    return zlib.crc32(b) & 0xffffffff


def make_header(cur, bak, ent, last, ecrc, guid):
    h = bytearray(SS)
    h[0:8] = b'EFI PART'
    struct.pack_into('<IIII', h, 8, 0x10000, 92, 0, 0)
    struct.pack_into('<QQQQ', h, 24, cur, bak, 6, last)
    h[56:72] = guid
    struct.pack_into('<QIII', h, 72, ent, 93, 128, ecrc)
    struct.pack_into('<I', h, 16, crc32(bytes(h[:92])))
    return bytes(h)


def synthetic_backup(disk, layout_key='stock', unsupported=False):
    """Build sdc-first-4MiB.bin / sdc-last-4MiB.bin for a synthetic rodin GPT."""
    t = tail_geometry(disk)
    L = expected_layout(disk, layout_key)
    table = bytearray(3 * SS)
    for n in order:
        v = p['partitions'][n]
        o = (v['index'] - 1) * 128
        table[o:o + 16] = uuid.UUID('ebd0a0a2-b9e5-4433-87c0-68b6b72699c7').bytes_le
        table[o + 16:o + 32] = uuid.uuid5(uuid.NAMESPACE_DNS, f'rodin-{n}').bytes_le
        struct.pack_into('<QQ', table, o + 32, *L[n])
        name = n.encode('utf-16le')
        table[o + 56:o + 56 + len(name)] = name
    ecrc = crc32(bytes(table[:93 * 128]))
    guid = uuid.UUID('11111111-2222-3333-4444-555555555555').bytes_le
    cur = disk - 1
    if unsupported:
        cur = 100_000_000 - 1
    first = bytearray(1024 * SS)
    first[SS:2 * SS] = make_header(1, cur, 2, t['flashinfo'][1], ecrc, guid)
    first[2 * SS:5 * SS] = table
    tail = bytearray(1024 * SS)
    tail[1024 * SS - 8 * SS:1024 * SS - 5 * SS] = table
    tail[1024 * SS - SS:] = make_header(cur, 1, cur - 7, t['flashinfo'][1], ecrc, guid)
    return bytes(first), bytes(tail)


def run_make_gpt(first, tail, out):
    d = Path(tempfile.mkdtemp())
    (d / 'sdc-first-4MiB.bin').write_bytes(first)
    (d / 'sdc-last-4MiB.bin').write_bytes(tail)
    r = subprocess.run([sys.executable, str(ROOT / 'tools' / 'make_gpt.py'), '--profile', str(ROOT / 'profiles' / 'rodin.json'),
                        '--backup-dir', str(d), '--out', str(out)], capture_output=True, text=True)
    return r


def decode_entries(tab):
    out = {}
    for n in order:
        idx = p['partitions'][n]['index']
        o = (idx - 1) * 128
        first, last = struct.unpack_from('<QQ', tab, o + 32)
        name = bytes(tab[o + 56:o + 128]).decode('utf-16le').rstrip('\0')
        assert name == n, (name, n)
        out[n] = (first, last)
    return out


def check_set(d, disk, key):
    t = tail_geometry(disk)
    ph = (d / 'primary-header.bin').read_bytes()
    pe = (d / 'primary-entries.bin').read_bytes()
    be = (d / 'backup-entries.bin').read_bytes()
    bh = (d / 'backup-header.bin').read_bytes()
    assert pe[:93 * 128] == be[:93 * 128]
    assert decode_entries(pe) == expected_layout(disk, key)
    for h, cur, bak, ent in ((ph, 1, t['backup_header'], 2), (bh, t['backup_header'], 1, t['backup_entries'])):
        assert h[:8] == b'EFI PART'
        hsz = struct.unpack_from('<I', h, 12)[0]
        stored = struct.unpack_from('<I', h, 16)[0]
        x = bytearray(h[:hsz]); x[16:20] = b'\0' * 4
        assert crc32(bytes(x)) == stored, 'header CRC'
        assert struct.unpack_from('<QQ', h, 24) == (cur, bak)
        assert struct.unpack_from('<Q', h, 72)[0] == ent
        assert struct.unpack_from('<I', h, 88)[0] == crc32(pe[:93 * 128]), 'entry CRC'
    m = json.loads((d / 'manifest.json').read_text())
    assert m['disk_lbas'] == disk
    assert m['backup_header_lba'] == t['backup_header'] and m['backup_entries_lba'] == t['backup_entries']
    return pe


with tempfile.TemporaryDirectory() as tmp:
    tmp = Path(tmp)
    results = {}
    for cap, disk in DISK_LBAS.items():
        first, tail = synthetic_backup(disk)
        out = tmp / cap
        r = run_make_gpt(first, tail, out)
        assert r.returncode == 0, (cap, r.stdout, r.stderr)
        stock_pe = check_set(out / 'stock', disk, 'stock')
        dev_pe = check_set(out / 'dev20g', disk, 'development')
        # stock output is the exact original entry array
        assert stock_pe[:93 * 128] == first[2 * SS:2 * SS + 93 * 128]
        results[cap] = (stock_pe, dev_pe)
        print(f'make_gpt.py synthetic {cap.replace("g", " GiB")} stock backup -> stock/dev20g: OK')
    # entries #1..#91 and the #83..#91 geometry are the same on both capacities
    for i in (0, 1):
        a, b = results['256g'][i], results['512g'][i]
        assert a[:91 * 128] == b[:91 * 128]

    # already-expanded (dev20g) source is refused on both capacities
    for cap, disk in DISK_LBAS.items():
        first, tail = synthetic_backup(disk, 'development')
        r = run_make_gpt(first, tail, tmp / f'{cap}-dev-src')
        assert r.returncode != 0 and 'source geometry' in (r.stdout + r.stderr), (cap, r.stdout, r.stderr)
    print('make_gpt.py refuses non-stock source geometry (256/512 GiB): OK')

    # unsupported disk size is refused without producing output
    first, tail = synthetic_backup(DISK_LBAS['512g'], unsupported=True)
    r = run_make_gpt(first, tail, tmp / 'bad')
    assert r.returncode != 0 and 'unsupported rodin disk size' in (r.stdout + r.stderr), (r.stdout, r.stderr)
    assert not (tmp / 'bad').exists()
    print('make_gpt.py refuses unsupported disk size: OK')

print('all layout tests: OK')
