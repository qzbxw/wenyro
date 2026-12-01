"""Pure mathematical Secret Santa draw engine.

No DB, no settings, no I/O — `solve_draw` is a pure function so Stage 05 can
call it inside the assignment-creation endpoint and Stage 14 can reuse it for
the CupidMatrix validation indicator.

Contract (see stage-04 brief):
- Input: participant UUIDs, forced pairs (giver, receiver), excluded pairs,
  and `no_mutual_pairs` flag.
- Output: `{giver_id: receiver_id}` covering every participant exactly once as
  giver and once as receiver (a derangement with constraints), or a raised
  `DrawError` with a machine-readable `code`, the offending `participant_id`
  (when applicable) and a human-readable `detail`.

Error codes:
- `too_few_participants` — fewer than 3 participants.
- `duplicate_participants` — the same UUID appears twice in `participant_ids`.
- `unknown_participant` — a forced/excluded endpoint is not among the
  participants (`participant_id` = the offender).
- `self_assignment` — a forced pair A→A (`participant_id` = A).
- `duplicate_forced_outgoing` — the same giver pinned twice.
- `duplicate_forced_incoming` — the same receiver pinned twice.
- `forced_conflicts_excluded` — the same directed pair is forced and excluded.
- `no_solution` — backtracking exhausted the graph (`participant_id` = the
  most-constrained participant at the final failing state, i.e. the giver the
  MRV heuristic last found with zero candidates).

Mutual-pair rule: with `no_mutual_pairs=True` a 2-cycle A→B & B→A in the
RESULT is forbidden unless the newly placed directed edge itself is forced
(forced pairs override the ban — both directions forced is the Cupid case).

Algorithm: iterative backtracking (no recursion — safe for the 500-participant
tariff) over giver→receiver assignment with the MRV heuristic. Candidate
receiver sets are kept as Python int bitmasks, so the per-step MRV scan is
O(n) bitmask operations; candidate order is shuffled with `random.shuffle`
before each frame's candidates are tried.
"""

from __future__ import annotations

import random
import uuid

__all__ = ["DrawError", "solve_draw"]


class DrawError(Exception):
    """Structured draw failure, introspectable by the API layer."""

    def __init__(
        self,
        code: str,
        participant_id: uuid.UUID | None = None,
        detail: str | None = None,
    ) -> None:
        self.code = code
        self.participant_id = participant_id
        self.detail = detail
        super().__init__(code if detail is None else f"{code}: {detail}")


def solve_draw(
    participant_ids: list[uuid.UUID],
    forced: list[tuple[uuid.UUID, uuid.UUID]] = [],
    excluded: list[tuple[uuid.UUID, uuid.UUID]] = [],
    no_mutual_pairs: bool = True,
) -> dict[uuid.UUID, uuid.UUID]:
    """Solve the constrained derangement; raise `DrawError` on any failure.

    Every participant gives exactly one gift and receives exactly one; forced
    pairs are pinned, excluded pairs (and, when `no_mutual_pairs` is set,
    random 2-cycles) are forbidden. UUID input is strict — no str coercion.
    """
    ids = list(participant_ids)
    forced = list(forced)
    excluded = list(excluded)

    index: dict[uuid.UUID, int] = {}
    for pid in ids:
        if pid in index:
            raise DrawError("duplicate_participants", pid, "participant listed more than once")
        index[pid] = len(index)
    n = len(ids)
    if n < 3:
        raise DrawError("too_few_participants", detail=f"got {n}, need at least 3")

    for name, pairs in (("forced", forced), ("excluded", excluded)):
        for giver, receiver in pairs:
            for pid in (giver, receiver):
                if pid not in index:
                    raise DrawError(
                        "unknown_participant",
                        pid,
                        f"{name} pair ({giver}, {receiver}) references a non-participant",
                    )

    for giver, receiver in forced:
        if giver == receiver:
            raise DrawError("self_assignment", giver, "forced pair assigns a gift to oneself")

    seen_out: set[uuid.UUID] = set()
    seen_in: set[uuid.UUID] = set()
    for giver, receiver in forced:
        if giver in seen_out:
            raise DrawError("duplicate_forced_outgoing", giver, "giver forced more than once")
        if receiver in seen_in:
            raise DrawError("duplicate_forced_incoming", receiver, "receiver forced more than once")
        seen_out.add(giver)
        seen_in.add(receiver)

    excluded_set = set(excluded)
    for pair in forced:
        if pair in excluded_set:
            raise DrawError(
                "forced_conflicts_excluded",
                pair[0],
                f"pair ({pair[0]}, {pair[1]}) is both forced and excluded",
            )

    # Pinned assignments: giver index -> receiver index.
    pinned: dict[int, int] = {index[g]: index[r] for g, r in forced}

    # Static per-giver forbidden receiver bitmask: excluded pairs + self.
    excl_mask = [(1 << g) for g in range(n)]
    for giver, receiver in excluded:
        excl_mask[index[giver]] |= 1 << index[receiver]

    n_free = n - len(pinned)
    full = (1 << n) - 1
    assign = [-1] * n  # giver -> receiver (-1 = unassigned)
    recv_giver = [-1] * n  # receiver -> the giver assigned to it
    avail = full  # bitmask of receivers not yet assigned
    for g, r in pinned.items():
        assign[g] = r
        recv_giver[r] = g
        avail &= ~(1 << r)

    def candidates(g: int) -> int:
        """Bitmask of receivers giver g may currently take."""
        mask = avail & ~excl_mask[g]
        if no_mutual_pairs:
            # g→r is banned iff r→g is already assigned (2-cycle), i.e. the
            # receiver g has been taken by exactly the giver we would collide with.
            blocker = recv_giver[g]
            if blocker != -1:
                mask &= ~(1 << blocker)
        return mask

    stack: list[list] = []  # frames: [giver, candidate_list, next_idx, placed, resume]
    last_stuck = -1

    def backtrack_one() -> bool:
        """Pop the top frame, undo its placement; True if a parent remains."""
        nonlocal avail, last_stuck
        g, r = stack[-1][0], stack[-1][3]
        stack.pop()
        last_stuck = g
        if r != -1:
            assign[g] = -1
            recv_giver[r] = -1
            avail |= 1 << r
        return bool(stack)

    while True:
        if len(stack) == n_free and not (stack and stack[-1][4]):
            return {ids[g]: ids[r] for g, r in enumerate(assign)}

        if stack and stack[-1][4]:
            # Resume a frame we backtracked into: release its previous
            # placement first (the child's undo only popped the child), then
            # try its remaining candidates against the restored state.
            frame = stack[-1]
            frame[4] = False
            g, cand_list, idx = frame[0], frame[1], frame[2]
            old_r = frame[3]
            if old_r != -1:
                assign[g] = -1
                recv_giver[old_r] = -1
                avail |= 1 << old_r
                frame[3] = -1
            mask = candidates(g)
            placed = False
            while idx < len(cand_list):
                r = cand_list[idx]
                idx += 1
                if (mask >> r) & 1:
                    assign[g] = r
                    recv_giver[r] = g
                    avail &= ~(1 << r)
                    frame[2] = idx
                    frame[3] = r
                    placed = True
                    break
            frame[2] = idx
            if not placed:
                if not backtrack_one():
                    raise DrawError(
                        "no_solution",
                        ids[last_stuck],
                        "backtracking exhausted the constraint graph",
                    )
                stack[-1][4] = True
        else:
            # MRV: pick the unassigned giver with the fewest candidates.
            best_g = -1
            best_count = n + 1
            best_mask = 0
            for g in range(n):
                if assign[g] != -1:
                    continue
                mask = candidates(g)
                count = mask.bit_count()
                if count < best_count:
                    best_g, best_count, best_mask = g, count, mask
                    if count == 0:
                        break
            if best_count == 0:
                if not stack:
                    raise DrawError(
                        "no_solution",
                        ids[best_g],
                        "backtracking exhausted the constraint graph",
                    )
                if not backtrack_one():
                    raise DrawError(
                        "no_solution",
                        ids[last_stuck],
                        "backtracking exhausted the constraint graph",
                    )
                stack[-1][4] = True
                continue
            cand_list = _bits(best_mask)
            random.shuffle(cand_list)
            stack.append([best_g, cand_list, 0, -1, True])


def _bits(mask: int) -> list[int]:
    """Set-bit indices of a bitmask, ascending."""
    out = []
    while mask:
        low = mask & -mask
        out.append(low.bit_length() - 1)
        mask ^= low
    return out
