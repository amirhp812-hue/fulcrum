"""Client-side helpers for Fulcrum: commitments, split arithmetic and the awarding rule.

Everything here is a deliberately independent re-implementation of the contract's pure
functions. A claimant needs the same bytes the contract hashes to seal a position, and anyone
can check an outcome offline: given the revealed proposals and the umpire estimate stored in
the case, :func:`award` reproduces the settled split. The test-suite compares these helpers
with the contract on random inputs, so a drift in either direction is caught.
"""

from __future__ import annotations

import hashlib
import re
import secrets
from typing import Iterable, Optional, Sequence

BPS = 10_000
COMMITMENT_DOMAIN = "fulcrum-position-v1"
FENCE_DOMAIN = "fulcrum-fence-v1"
NEAR_BPS = 1000
MARGIN_BPS = 500
MIN_CLAIMANTS = 2
MAX_CLAIMANTS = 5


def clean_text(value: object) -> str:
    """Whitespace-normalise exactly like the contract before it hashes or stores a text."""
    return " ".join(str(value).replace("\x00", " ").split())


def new_salt() -> str:
    """A fresh 48-hex-character salt (the contract accepts 16..64 of ``[A-Za-z0-9_.~-]``)."""
    return secrets.token_hex(24)


def canonical_shares(shares: Iterable[int]) -> str:
    return ",".join(str(int(value)) for value in shares)


def parse_shares(text: str) -> list[int]:
    return [int(part) for part in str(text).split(",")] if str(text) else []


def case_key(sponsor: str, case_id: str) -> str:
    return sponsor.lower() + ":" + case_id


def commitment(case_key_value: str, claimant: str, statement: str, shares: Iterable[int],
               salt: str) -> str:
    """The 0x-prefixed SHA-256 a claimant seals: length-prefixed, domain-separated fields."""
    fields = [
        COMMITMENT_DOMAIN,
        case_key_value,
        claimant.lower(),
        clean_text(statement),
        canonical_shares(shares),
        salt,
    ]
    data = b""
    for field in fields:
        encoded = field.encode("utf-8")
        data += len(encoded).to_bytes(4, "big") + encoded
    return "0x" + hashlib.sha256(data).hexdigest()


def sha256_text(text: str) -> str:
    return "0x" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def l1(left: Sequence[int], right: Sequence[int]) -> int:
    return sum(abs(int(a) - int(b)) for a, b in zip(left, right))


def average(vectors: Sequence[Sequence[int]]) -> list[int]:
    """Average of basis-point vectors that sums to exactly 10000 (largest remainder)."""
    count = len(vectors)
    width = len(vectors[0])
    sums = [sum(int(vector[i]) for vector in vectors) for i in range(width)]
    base = [total // count for total in sums]
    remainders = [total % count for total in sums]
    leftover = BPS - sum(base)
    order = sorted(range(width), key=lambda i: (-remainders[i], i))
    for i in order[:leftover]:
        base[i] += 1
    return base


def split_pot(pot: int, shares: Sequence[int]) -> list[int]:
    """Pay ``pot`` wei at ``shares`` basis points; any remainder goes to the largest share."""
    payouts = [pot * int(share) // BPS for share in shares]
    remainder = pot - sum(payouts)
    if remainder:
        top = max(range(len(shares)), key=lambda i: (int(shares[i]), -i))
        payouts[top] += remainder
    return payouts


def near_agreement(vectors: Sequence[Sequence[int]]) -> bool:
    return all(l1(vectors[i], vectors[j]) <= NEAR_BPS
               for i in range(len(vectors)) for j in range(i + 1, len(vectors)))


def award(offers: Sequence[Optional[Sequence[int]]], estimate_permille: Sequence[int],
          struck: Iterable[int] = ()) -> Optional[dict]:
    """The contract's awarding rule.

    ``offers[i]`` is a basis-point vector, or ``None`` for a claimant without a valid proposal.
    Returns ``None`` when fewer than two valid proposals remain (the default split applies),
    otherwise the distances, the winning slots and the resulting final split.
    """
    struck_set = set(struck)
    valid = [i for i, vector in enumerate(offers) if vector is not None and i not in struck_set]
    if len(valid) < MIN_CLAIMANTS:
        return None
    estimate = [10 * int(value) for value in estimate_permille]
    distances = {i: l1(offers[i], estimate) for i in valid}
    best = min(distances.values())
    winners = [i for i in valid if distances[i] <= best + MARGIN_BPS]
    return {
        "valid": valid,
        "winners": winners,
        "distances": distances,
        "final_shares": average([offers[i] for i in winners]),
    }


def resolve_offline(offers: Sequence[Optional[Sequence[int]]], default_shares: Sequence[int],
                    estimate_permille: Optional[Sequence[int]] = None,
                    struck: Iterable[int] = ()) -> tuple[str, list[int]]:
    """Reproduce the route and split of a case from public data.

    Pass the umpire estimate stored in the case (``umpire_shares_permille``) and the struck
    slots (the set bits of ``umpire_tamper_mask``) to verify an umpire settlement. Leave the
    estimate out to see what the deterministic routes alone would do.
    """
    valid = [list(vector) for vector in offers if vector is not None]
    if len(valid) < MIN_CLAIMANTS:
        return "default_insufficient_proposals", list(default_shares)
    if near_agreement(valid):
        return "peaceful_agreement", average(valid)
    if estimate_permille is None:
        return "needs_umpire", []
    result = award(offers, estimate_permille, struck)
    if result is None:
        return "default_after_strikes", list(default_shares)
    return "umpire_estimate", result["final_shares"]


def mask_slots(mask: int) -> list[int]:
    return [slot for slot in range(MAX_CLAIMANTS) if mask >> slot & 1]


_UNTRUSTED_FENCE = re.compile(r"(?i)(begin|end)_untrusted_")


def quote_for_prompt(text: str) -> str:
    """Mirror of the contract's delimiter neutralisation (for off-chain prompt rebuilding)."""
    return _UNTRUSTED_FENCE.sub(r"\1-untrusted-", text)


def fence_tag(case_key_value: str, commitments: Sequence[str]) -> str:
    data = (FENCE_DOMAIN + "|" + case_key_value + "|" + "|".join(commitments)).encode("utf-8")
    return hashlib.sha256(data).hexdigest()[:16]
