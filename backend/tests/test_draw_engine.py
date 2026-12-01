"""Tests for the pure draw engine (backend/app/services/draw_engine.py).

Pure Python — no DB/redis fixtures. All randomness goes through fixed seeds.
"""

import random
import time
import uuid

import pytest

from app.services.draw_engine import DrawError, solve_draw


def uid(i: int) -> uuid.UUID:
    """Deterministic UUID for a small integer (stable across runs)."""
    return uuid.UUID(int=i)


def assert_valid_draw(
    result: dict[uuid.UUID, uuid.UUID],
    ids: list[uuid.UUID],
    forced: list[tuple[uuid.UUID, uuid.UUID]] | None = None,
    excluded: list[tuple[uuid.UUID, uuid.UUID]] | None = None,
    no_mutual_pairs: bool = True,
) -> None:
    """Oracle: result is a constrained derangement covering every participant."""
    forced = forced or []
    excluded = excluded or []
    id_set = set(ids)
    assert set(result) == id_set, "every participant gives exactly once"
    assert set(result.values()) == id_set, "every participant receives exactly once"
    forced_set = set(forced)
    excluded_set = set(excluded)
    for giver, receiver in result.items():
        assert giver != receiver, f"self-assignment {giver} -> {receiver}"
        assert (giver, receiver) not in excluded_set, f"excluded pair {giver} -> {receiver}"
    for giver, receiver in forced:
        assert result[giver] == receiver, f"forced pair {giver} -> {receiver} not honored"
    if no_mutual_pairs:
        for giver, receiver in result.items():
            if result.get(receiver) == giver:
                assert (giver, receiver) in forced_set or (receiver, giver) in forced_set, (
                    f"random 2-cycle {giver} <-> {receiver} is not allowed"
                )


def find_two_cycle(result: dict[uuid.UUID, uuid.UUID]) -> tuple[uuid.UUID, uuid.UUID] | None:
    for giver, receiver in result.items():
        if result.get(receiver) == giver:
            return (giver, receiver)
    return None


def test_three_participants_simple() -> None:
    ids = [uid(1), uid(2), uid(3)]
    result = solve_draw(ids)
    assert_valid_draw(result, ids)


def test_fifty_participants_random() -> None:
    ids = [uid(i) for i in range(50)]
    random.seed(20261201)
    result = solve_draw(ids)
    assert_valid_draw(result, ids)
    assert len(result) == 50


def test_forced_mutual_pair_plus_random() -> None:
    a, b = uid(1), uid(2)
    ids = [a, b, uid(3), uid(4), uid(5)]
    random.seed(7)
    result = solve_draw(ids, forced=[(a, b), (b, a)], no_mutual_pairs=True)
    assert_valid_draw(result, ids, forced=[(a, b), (b, a)])
    assert result[a] == b and result[b] == a


def test_no_random_mutual_pairs() -> None:
    ids = [uid(i) for i in range(6)]
    for seed in range(200):
        random.seed(seed)
        result = solve_draw(ids)
        assert_valid_draw(result, ids)
        assert find_two_cycle(result) is None, f"seed {seed} produced a random 2-cycle"


def test_no_mutual_pairs_false_allows_two_cycles() -> None:
    # Deterministic construction: 4 people where every pair is excluded except
    # A<->B and C<->D. The only perfect matchings are the two 2-cycles, so
    # no_mutual_pairs=True is unsolvable while False solves with both 2-cycles.
    a, b, c, d = (uid(i) for i in range(4))
    ids = [a, b, c, d]
    allowed = {(a, b), (b, a), (c, d), (d, c)}
    excluded = [(x, y) for x in ids for y in ids if x != y and (x, y) not in allowed]
    with pytest.raises(DrawError) as exc_info:
        solve_draw(ids, excluded=excluded, no_mutual_pairs=True)
    assert exc_info.value.code == "no_solution"

    random.seed(0)
    result = solve_draw(ids, excluded=excluded, no_mutual_pairs=False)
    assert_valid_draw(result, ids, excluded=excluded, no_mutual_pairs=False)
    assert find_two_cycle(result) is not None

    # Across seeds the flag False also yields 2-cycles on an unconstrained draw.
    ids6 = [uid(i) for i in range(6)]
    seen_two_cycle = False
    for seed in range(200):
        random.seed(seed)
        result = solve_draw(ids6, no_mutual_pairs=False)
        assert_valid_draw(result, ids6, no_mutual_pairs=False)
        if find_two_cycle(result) is not None:
            seen_two_cycle = True
    assert seen_two_cycle, "flag=False never produced a 2-cycle across 200 seeds"


def test_exclusion_chain() -> None:
    ids = [uid(i) for i in range(5)]
    excluded = [(ids[i], ids[i + 1]) for i in range(4)]
    random.seed(11)
    result = solve_draw(ids, excluded=excluded)
    assert_valid_draw(result, ids, excluded=excluded)


def test_unsolvable_graph() -> None:
    # All off-diagonal pairs excluded: no giver has any candidate receiver.
    ids = [uid(i) for i in range(3)]
    excluded = [(x, y) for x in ids for y in ids if x != y]
    with pytest.raises(DrawError) as exc_info:
        solve_draw(ids, excluded=excluded)
    assert exc_info.value.code == "no_solution"
    assert exc_info.value.participant_id in ids


def test_no_self_assignment() -> None:
    a, b, c = uid(1), uid(2), uid(3)
    with pytest.raises(DrawError) as exc_info:
        solve_draw([a, b, c], forced=[(a, a)])
    assert exc_info.value.code == "self_assignment"
    assert exc_info.value.participant_id == a


def test_duplicate_forced() -> None:
    a, b, c = uid(1), uid(2), uid(3)
    with pytest.raises(DrawError) as exc_info:
        solve_draw([a, b, c], forced=[(a, b), (a, c)])
    assert exc_info.value.code == "duplicate_forced_outgoing"
    assert exc_info.value.participant_id == a

    with pytest.raises(DrawError) as exc_info:
        solve_draw([a, b, c], forced=[(a, b), (c, b)])
    assert exc_info.value.code == "duplicate_forced_incoming"
    assert exc_info.value.participant_id == b

    with pytest.raises(DrawError) as exc_info:
        solve_draw([a, b, c], forced=[(a, b)], excluded=[(a, b)])
    assert exc_info.value.code == "forced_conflicts_excluded"
    assert exc_info.value.participant_id == a


def test_unknown_participant_in_constraints() -> None:
    a, b, c = uid(1), uid(2), uid(3)
    stranger = uid(99)
    with pytest.raises(DrawError) as exc_info:
        solve_draw([a, b, c], forced=[(a, stranger)])
    assert exc_info.value.code == "unknown_participant"
    assert exc_info.value.participant_id == stranger

    with pytest.raises(DrawError) as exc_info:
        solve_draw([a, b, c], excluded=[(stranger, b)])
    assert exc_info.value.code == "unknown_participant"
    assert exc_info.value.participant_id == stranger


def test_too_few_participants() -> None:
    for count in (1, 2):
        with pytest.raises(DrawError) as exc_info:
            solve_draw([uid(i) for i in range(count)])
        assert exc_info.value.code == "too_few_participants"


def test_duplicate_participants() -> None:
    a, b = uid(1), uid(2)
    with pytest.raises(DrawError) as exc_info:
        solve_draw([a, b, a])
    assert exc_info.value.code == "duplicate_participants"
    assert exc_info.value.participant_id == a


def test_all_forced_solvable() -> None:
    # Full forced derangement (3-cycle) is returned as-is even though it is a
    # cycle — forced pairs override the mutual ban.
    a, b, c = uid(1), uid(2), uid(3)
    forced = [(a, b), (b, c), (c, a)]
    result = solve_draw([a, b, c], forced=forced)
    assert result == {a: b, b: c, c: a}


def test_backtracking_retry_n4_regression() -> None:
    # Regression for fix round 1 (C1): the resume path must release the
    # frame's previous placement before retrying. Witness solution for these
    # exclusions: A→D, B→C, C→A, D→B; the unfixed engine falsely returned
    # no_solution on 9/20 seeds (e.g. seed 1).
    a, b, c, d = (uid(i) for i in range(4))
    ids = [a, b, c, d]
    excluded = [(a, b), (b, a), (c, d), (d, a)]
    for seed in range(100):
        random.seed(seed)
        result = solve_draw(ids, excluded=excluded, no_mutual_pairs=True)
        assert_valid_draw(result, ids, excluded=excluded)
    random.seed(1)
    result = solve_draw(ids, excluded=excluded)
    assert result == {a: d, b: c, c: a, d: b}


def test_backtracking_heavy_dense_exclusions() -> None:
    # Backtracking-heavy: 12 people where every giver is excluded from their
    # 5 successors (mod 12). Solvable, but greedy chains dead-end often, so
    # the solver must retry at parent level across several seeds.
    n = 12
    ids = [uid(i) for i in range(n)]
    excluded = [(ids[i], ids[(i + k) % n]) for i in range(n) for k in range(1, 6)]
    for seed in range(20):
        random.seed(seed)
        result = solve_draw(ids, excluded=excluded)
        assert_valid_draw(result, ids, excluded=excluded)


def test_performance_100_under_50ms() -> None:
    solve_draw([uid(i) for i in range(100)])  # warm-up (imports, allocator)
    timings: list[float] = []
    for _ in range(20):
        ids = [uuid.uuid4() for _ in range(100)]
        start = time.perf_counter()
        result = solve_draw(ids)
        elapsed_ms = (time.perf_counter() - start) * 1000
        timings.append(elapsed_ms)
        assert len(result) == 100
        assert elapsed_ms < 50, f"draw took {elapsed_ms:.2f}ms"
    assert max(timings) < 50
