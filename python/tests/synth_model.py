"""A synthetic CR4G model (random int4 weights in the real file layout) so the native runtime can be exercised end to end
without any real ModCluster weights. The numbers are meaningless; the point is that every variant of the runtime
loads the file and produces the same tokens."""
import random
import struct

V, DM, NL, DI, NS, R, G, DP = 32768, 768, 24, 1536, 16, 48, 64, 128
NXP = R + 2 * NS


def _h(values):
    return struct.pack("<%de" % len(values), *values)


def write_model(path, seed=7):
    rnd = random.Random(seed)
    out = bytearray(b"CR4G" + bytes(24))

    def q4(rows, cols, scale):
        pcols = (cols + G - 1) // G * G
        out.extend(rnd.randbytes(rows * pcols // 2))
        out.extend(struct.pack("<e", scale) * (rows * (pcols // G)))

    def vec(n, fn):
        out.extend(_h([fn() for _ in range(n)]))

    q4(V, DM, 0.05)
    for _ in range(NL):
        vec(DM, lambda: 1.0)
        q4(2 * DI, DM, 0.02)
        vec(DI * 4, lambda: rnd.uniform(-0.3, 0.3))
        vec(DI, lambda: 0.0)
        q4(NXP, DI, 0.02)
        q4(DI, R, 0.02)
        vec(DI, lambda: rnd.uniform(-2.0, -1.0))
        out.extend(_h([__import__("math").log(1 + (i % NS)) for i in range(DI * NS)]))
        vec(DI, lambda: 1.0)
        q4(DM, DI, 0.02)
    vec(DM, lambda: 1.0)
    vec(DP * DM, lambda: rnd.uniform(-0.05, 0.05))
    vec(DP * DM, lambda: rnd.uniform(-0.05, 0.05))
    vec(2 * DM, lambda: rnd.uniform(-0.05, 0.05))
    vec(1, lambda: 0.0)
    out.extend(b"END!")
    with open(path, "wb") as f:
        f.write(out)


def write_ident(path):
    with open(path, "wb") as f:
        f.write(bytes(1 if i % 7 == 0 else 0 for i in range(V)))
