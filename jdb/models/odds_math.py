"""Probabilità implicite dalle quote senza il margine del bookmaker.

Metodo di Shin (lo stesso usato da librerie come penaltyblog, MIT): tiene conto che il margine
non è distribuito in modo uniforme ma pesa di più sugli esiti sfavoriti ("favourite-longshot bias").
Per 2-3 esiti è più accurato della semplice normalizzazione."""
from __future__ import annotations


def normalize(odds: list[float]) -> list[float]:
    inv = [1 / o for o in odds]
    s = sum(inv)
    return [x / s for x in inv]


def shin(odds: list[float], tol: float = 1e-10) -> list[float]:
    if len(odds) < 2 or any(o <= 1 for o in odds):
        return normalize(odds)
    pi = [1 / o for o in odds]
    S = sum(pi)
    if S <= 1:                     # nessun margine (o quote "boost"): niente da togliere
        return normalize(odds)

    def probs(z):
        return [((z * z + 4 * (1 - z) * p * p / S) ** 0.5 - z) / (2 * (1 - z)) for p in pi]
    lo, hi = 0.0, 0.5
    for _ in range(200):
        mid = (lo + hi) / 2
        if sum(probs(mid)) > 1:
            lo = mid
        else:
            hi = mid
        if hi - lo < tol:
            break
    p = probs((lo + hi) / 2)
    s = sum(p)
    return [x / s for x in p]
