"""Input generators for the hidden tests of the AtCoder tasks (`atcoder.py`).

Each generator takes a seeded `random.Random` and a size, "small", "mid" or "max", and
returns one input in the format of the statement, within its constraints. "max" inputs
sit at the upper limits, so an answer that is correct but too slow fails them. The same
seed gives the same inputs on every machine.
"""

from __future__ import annotations

import random
from collections.abc import Callable

Gen = Callable[[random.Random, str], str]


def _n(rng: random.Random, size: str, small: int, mid: int, big: int, low: int = 1) -> int:
    if size == "small":
        return rng.randint(low, max(low, small))
    if size == "mid":
        return rng.randint(low, max(low, mid))
    return big


def _join(xs: list[int]) -> str:
    return " ".join(map(str, xs))


def _tree(rng: random.Random, n: int) -> list[tuple[int, int]]:
    """A random tree on 1..n: random parents, a path or a star now and then."""
    shape = rng.random()
    order = list(range(1, n + 1))
    rng.shuffle(order)
    edges = []
    for i in range(1, n):
        if shape < 0.2:
            p = order[i - 1]  # a path
        elif shape < 0.35:
            p = order[0]  # a star
        else:
            p = order[rng.randrange(max(0, i - 5) if shape < 0.5 else 0, i)]
        edges.append((min(p, order[i]), max(p, order[i])))
    rng.shuffle(edges)
    return edges


def abc477_b(rng: random.Random, size: str) -> str:
    n = _n(rng, size, 6, 100, 100, low=2)
    hi = rng.choice([10, 100, 10**9])
    d = rng.randint(1, hi if rng.random() < 0.8 else 10**9)
    xs = [rng.randint(1, hi) for _ in range(n)]
    return f"{n} {d}\n{_join(xs)}\n"


def abc478_b(rng: random.Random, size: str) -> str:
    n = _n(rng, size, 8, 100, 100, low=3)
    v = rng.randint(6, 3 * n - 3)
    hi = rng.choice([10, 10**6])
    w = [rng.randint(1, hi) for _ in range(n)]
    return f"{n} {v}\n{_join(w)}\n"


def abc479_b(rng: random.Random, size: str) -> str:
    n = _n(rng, size, 8, 100, 100)
    p = rng.random()
    s = "".join("R" if rng.random() < p else "S" for _ in range(n))
    return f"{n}\n{s}\n"


def abc483_a(rng: random.Random, size: str) -> str:
    return f"{rng.randint(1, 100) if size != 'max' else rng.choice([1, 99, 100])}\n"


def abc484_a(rng: random.Random, size: str) -> str:
    return f"{rng.randint(1, 29)} {rng.randint(1, 29)}\n"


def abc486_a(rng: random.Random, size: str) -> str:
    n = _n(rng, size, 5, 100, 100)
    return f"{n}\n{''.join(rng.choice('ABC') for _ in range(n))}\n"


def abc479_c(rng: random.Random, size: str) -> str:
    n = _n(rng, size, 5, 20, 20)
    hi = rng.choice([10, 1000, 10**9])
    rows = [f"{rng.randint(1, 10**9)} {rng.randint(1, hi)}" for _ in range(n)]
    w = rng.randint(1, hi * n if rng.random() < 0.8 else 10**9)
    return f"{n} {min(w, 10**9)}\n" + "\n".join(rows) + "\n"


def abc483_c(rng: random.Random, size: str) -> str:
    n = _n(rng, size, 5, 1000, 2 * 10**5, low=2)
    m = _n(rng, size, 8, 1000, 2 * 10**5)
    k = n if rng.random() < 0.6 else rng.randint(2, n)  # votes spread or concentrated
    rows = []
    for _ in range(m):
        a = rng.randint(1, k)
        b = rng.randint(1, n - 1)
        rows.append(f"{a} {b + (b >= a)}")
    return f"{n} {m}\n" + "\n".join(rows) + "\n"


def abc484_c(rng: random.Random, size: str) -> str:
    n = _n(rng, size, 6, 1000, 2 * 10**5)
    vals = rng.randint(1, n)
    a = [rng.randint(1, vals) for _ in range(n)]
    b = a[:]
    roll = rng.random()
    if roll < 0.6:  # one move, often a yes
        i, j = rng.randrange(n), rng.randrange(n)
        y = b.pop(i)
        b.insert(j, y)
        if roll < 0.15 and n > 2:  # a second move, often a no
            i, j = rng.randrange(n), rng.randrange(n)
            b.insert(j, b.pop(i))
    elif roll < 0.8:
        b = sorted(a) if rng.random() < 0.5 else a[::-1]
    else:
        b[rng.randrange(n)] = rng.randint(1, vals)  # a different multiset, mostly
    return f"{n}\n{_join(a)}\n{_join(b)}\n"


def abc484_d(rng: random.Random, size: str) -> str:
    n = _n(rng, size, 7, 1000, 2 * 10**5)
    vals = rng.choice([1, 2, 3, n])
    a = [rng.randint(1, max(1, min(vals, n))) for _ in range(n)]
    return f"{n}\n{_join(a)}\n"


def abc485_c(rng: random.Random, size: str) -> str:
    n = _n(rng, size, 6, 1000, 3 * 10**5, low=2)
    vals = rng.choice([2, 3, n])
    if rng.random() < 0.3:  # long runs of one color
        c, x = [], rng.randint(1, vals)
        while len(c) < n:
            run = rng.randint(1, max(1, n // rng.randint(1, 4)))
            c += [x] * run
            x = rng.choice([v for v in range(1, min(vals, n) + 1) if v != x] or [x])
        c = c[:n]
    else:
        c = [rng.randint(1, min(vals, n)) for _ in range(n)]
    if len(set(c)) < 2:
        c[rng.randrange(n)] = c[0] % n + 1
    return f"{n}\n{_join(c)}\n"


def abc486_c(rng: random.Random, size: str) -> str:
    n = _n(rng, size, 8, 1000, 3 * 10**5, low=2)
    k = rng.choice([1, 2, rng.randint(1, n - 1), n - 1])
    p = rng.random()
    s = "".join("o" if rng.random() < p else "." for _ in range(n))
    return f"{n} {k}\n{s}\n"


def abc479_e(rng: random.Random, size: str) -> str:
    n = _n(rng, size, 9, 1001, 2 * 10**5 - 1, low=3)
    n -= n % 2 == 0
    edges = _tree(rng, n)
    return f"{n}\n" + "\n".join(f"{a} {b}" for a, b in edges) + "\n"


def abc480_e(rng: random.Random, size: str) -> str:
    if size == "small":
        return f"{rng.randint(1, 1000)}\n"
    if size == "mid":
        return f"{rng.randint(1, 10 ** rng.randint(4, 12))}\n"
    return f"{rng.choice([10**18, 10**18 - 1, rng.randint(10**17, 10**18)])}\n"


def abc483_e(rng: random.Random, size: str) -> str:
    n = _n(rng, size, 8, 2000, 2 * 10**5, low=2)
    m = rng.randint(2, 6) if size != "max" else rng.choice([2, 6])
    letters = "abcdefghijklmnopqrstuvwxyz"[: rng.choice([2, 3, 5, 26])]
    base = ["".join(rng.choice(letters) for _ in range(m)) for _ in range(max(1, n // 50))]
    out = []
    for _ in range(n):
        if rng.random() < 0.5:
            s = list(rng.choice(base))
            for _ in range(rng.randint(0, 3)):
                s[rng.randrange(m)] = rng.choice(letters)
            out.append("".join(s))
        else:
            out.append("".join(rng.choice(letters) for _ in range(m)))
    return f"{n} {m}\n" + "\n".join(out) + "\n"


def abc484_e(rng: random.Random, size: str) -> str:
    n = _n(rng, size, 7, 2000, 3 * 10**5)
    hi = rng.choice([3, 10**6, 10**12])
    a = [rng.randint(-hi, hi) for _ in range(n)]
    if rng.random() < 0.3:
        a = [abs(x) for x in a]
    span = hi * min(n, 50)
    lo = rng.randint(-span, span)
    r = lo + rng.randint(0, span)
    if rng.random() < 0.1:
        lo, r = -(10**18), 10**18
    return f"{n} {lo} {min(r, 10**18)}\n{_join(a)}\n"


def _graph(rng: random.Random, n: int, m: int, cmax: int) -> list[str]:
    m = min(m, n * (n - 1) // 2)
    seen: set[tuple[int, int]] = set()
    rows = []
    while len(rows) < m:
        u, v = rng.randint(1, n), rng.randint(1, n)
        if u == v:
            continue
        u, v = min(u, v), max(u, v)
        if (u, v) in seen:
            continue
        seen.add((u, v))
        rows.append(f"{u} {v} {rng.randint(1, cmax)}")
    return rows


def abc486_e(rng: random.Random, size: str) -> str:
    total_n = _n(rng, size, 8, 2000, 2 * 10**5, low=2)
    total_m = _n(rng, size, 10, 2000, 2 * 10**5)
    t = 1 if size == "max" and rng.random() < 0.5 else rng.randint(1, max(1, total_n // 4))
    cases = []
    for _ in range(t):
        n = max(2, total_n // t)
        m = max(1, min(total_m // t, n * (n - 1) // 2))
        cmax = rng.choice([3, 10, 10**9])
        cases.append(f"{n} {m}\n" + "\n".join(_graph(rng, n, m, cmax)))
    return f"{len(cases)}\n" + "\n".join(cases) + "\n"


def abc486_f(rng: random.Random, size: str) -> str:
    total = _n(rng, size, 10, 2000, 2 * 10**5)
    t = rng.choice([1, rng.randint(1, max(1, total // 3)), total]) if total > 1 else 1
    cases = []
    for _ in range(t):
        n = max(1, total // t)
        spread = rng.choice([n + 2, 10 * n, 10**9])
        a = rng.sample(range(1, min(spread, 10**9) + 1), n)
        bmax = rng.choice([1, 3, 10**9])
        rows = [f"{x} {rng.randint(1, bmax)}" for x in a]
        m = rng.choice([0, rng.randint(0, 10), rng.randint(0, 10**9), rng.randint(0, 10**18)])
        cases.append(f"{n} {m}\n" + "\n".join(rows))
    return f"{len(cases)}\n" + "\n".join(cases) + "\n"


GENERATORS: dict[str, Gen] = {
    name: fn for name, fn in globals().items() if name.startswith("abc") and callable(fn)
}

# How many hidden inputs of each size, besides the examples from the statement.
PLAN = {"small": 12, "mid": 10, "max": 3}
