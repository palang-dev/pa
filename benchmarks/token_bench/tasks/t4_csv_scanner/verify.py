import time
import numpy as np


def make_csv(rows=25000):
    lines = [b'id,name,notes,amount,tag\r\n']
    for i in range(rows):
        if i % 4 == 0:
            lines.append(f'{i},"Alice, ""The Great""","line1\nline2",{i * 1.5:.2f},ok\r\n'.encode())
        elif i % 4 == 1:
            lines.append(f'{i},Bob,plain_note,{i * 2.25:.2f},\n'.encode())
        elif i % 4 == 2:
            lines.append(f'{i},"Charlie","escaped """" quotes, comma",{i},gold\n'.encode())
        else:
            lines.append(f'{i},Dave,"simple quoted",{i * 0.5:.1f},silver\r\n'.encode())
    return b"".join(lines)


def verify(mod, ref_mod):
    cases = [
        b"",
        b"a,b,c\n1,2,3",
        b'"a,b","c""d","e\nf"\r\n1,,\r\n',
        make_csv(500),
    ]
    for data in cases:
        s_ref = np.zeros(5, dtype=np.int64)
        s_got = np.zeros(5, dtype=np.int64)
        r_ref = ref_mod.scan_csv(data, s_ref)
        r_got = mod.scan_csv(data, s_got)
        assert r_got == r_ref and np.array_equal(s_got, s_ref), f"mismatch: {r_got}/{s_got} vs {r_ref}/{s_ref}"

    bad_out = np.zeros(5, dtype=np.int64)
    assert mod.scan_csv(b'"unclosed', bad_out) == -1
    assert mod.scan_csv(b'"bad"x,1\n', bad_out) == -1
    assert mod.scan_csv(b"a,b\n", np.zeros(3, dtype=np.int64)) == -1


def benchmark(mod, runs=3):
    data = make_csv(rows=25000)
    out = np.zeros(5, dtype=np.int64)
    mod.scan_csv(data, out)
    times = []
    for _ in range(runs):
        t0 = time.perf_counter()
        mod.scan_csv(data, out)
        t1 = time.perf_counter()
        times.append((t1 - t0) * 1000.0)
    times.sort()
    return times[len(times) // 2]
