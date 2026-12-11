# Fulcrum design notes

## Problem

Several people share a pot of money and disagree about who contributed what. A human arbiter is slow
and trusted by some and not others; a majority vote between interested parties is meaningless; a coin
flip ignores the facts. What the parties can agree on is a *procedure*, written down in advance and
executed by neutral machinery.

## Mechanism: final-offer apportionment

Final-offer arbitration (as used in baseball salary disputes) has each side name a number, and an
arbiter must choose one of the two. Fulcrum generalises it to a multi-way split:

1. Each claimant proposes a complete split of the pot and describes their contribution.
2. An independent estimate of a fair split is produced *without knowing the proposals*.
3. The pot is paid at the proposal closest to that estimate.

Why this is hard to game:

* A claimant gains nothing by an extreme proposal: the closest proposal to the estimate wins, so
  inflating your own share moves your proposal *away* from the estimate and the award goes to someone
  else's.
* A claimant gains nothing by copying a rival: commitments are bound to the claimant, the case and a
  salt, and nobody can reveal someone else's.
* The estimate cannot be anchored by the proposals because the model never sees them.
* If the claimants already agree (pairwise within 1000 bps), the umpire is not consulted at all.
  Most honest cases end there, which keeps the AI path for genuine disputes.

## Where the LLM sits

The contract uses the model for exactly two judgments, both over prose:

1. *Estimate*: percent share per claimant under the charter, from the statements alone.
2. *Tamper flag*: does a statement address the umpire or the output format instead of describing
   facts?

Everything that moves value is deterministic: selecting the closest proposal, averaging, splitting the
pot (floored payouts, leftover wei to the largest share), bond forfeiture, credit ledger.

### Equivalence argument

`gl.vm.run_nondet(leader_fn, validator_fn)` is used with an explicit validator function. Two honest LLM
runs never print identical numbers, so the validator does not compare numbers. It compares what the numbers
*do*.

* Leader and validators run the same `_observe(snapshot)`: forward-order pass, reverse-order pass,
  combine. The snapshot is built *before* the non-deterministic block from storage, so the block
  neither reads nor writes storage.
* Each pass is normalised (shares rescaled to 100 if the model's sum is within 90..110, tamper flags
  lower-cased and restricted to yes/no/unclear, confidence and rationale bounded). Anything else is a
  typed failure, not an exception.
* A node combines its two passes into permille shares. A split of more than 30 percentage points between
  the passes, or confidence below 70, makes the node report *inconclusive* instead of an estimate. These
  are node-local gates; what they decide (estimate or not) is part of the outcome below.
* `_outcome(result)` maps a ruling to everything it can change:
  * kind: estimate, inconclusive or failure;
  * for an estimate: the set of struck statements (flagged `yes` by both passes) and the set of winning
    proposals (the closest to the estimate plus those within the award margin).
* A validator accepts the leader's result only if both are well formed (`_valid_result`) and
  `_outcome(leader) == _outcome(validator)`.

Why this form. A rule such as "estimates within N points of each other" accepts rulings that pay out
differently: two estimates 15 points apart can sit on either side of the award margin, so one pays proposal
A and the other pays the average of A and B. Requiring identical outcomes removes the problem at its root:
whatever the validators accept, strikes, forfeitures, winners and payouts are the same to the wei.

* Struck set: exact. A claimant counts as struck only when both passes say `yes`; `no` and `unclear` are
  equivalent for the outcome, and neither is stored.
* Winner set: exact (not merely overlapping). A dead-heat estimate that would average two proposals does
  not confirm a leader whose estimate picks one of them.
* Failure and inconclusive rulings agree with each other only by kind, never with an estimate, so a leader
  cannot turn a validator's "I do not know" into a payout, and a validator cannot do the reverse.
* Evidence versus authority: the estimate, the confidence and the rationale are stored for audit and are
  never used to compute a payout, a strike or a counter. The settlement recomputes winners from the
  estimate it stores, and the validators verified exactly that derived outcome. Recorded gaps measure each
  proposal against the split that was paid, not against the estimate.
* Labels of inconclusive and failed rulings come from fixed sets and drive no state change.

Cost of exactness: a borderline case (two proposals almost equally close to the estimate) can fail to reach
consensus when nodes land on different sides of the margin. That is the designed safe direction: the call is
charged to the bounded retry budget and, after it, the sponsor's published default split applies.

### Why two passes and a blind prompt

LLMs are sensitive to the order of items. Presenting the statements forward and then reversed and
requiring the two answers to be close turns order bias into a rejected (inconclusive) ruling instead of
a biased payout. The same logic protects against a single noisy validator.

### Prompt-injection handling

Claimant text is the attack surface. Defences, from outermost to innermost:

1. Length bounds and whitespace canonicalisation at input; commitments bind the canonical text.
2. Control, invisible and bidirectional characters (including Unicode tag characters, variation selector
   supplements and formatting marks) are stripped from the prompt copy; the committed bytes are untouched.
3. Every untrusted block (title, charter, each statement) is fenced by `BEGIN_UNTRUSTED_*#tag` /
   `END_UNTRUSTED_*#tag`, and the prompt closes with a reminder after the last block. The tag is a
   SHA-256 prefix over the case key and *every* sealed commitment. Each commitment contains the
   claimant's own statement, so a statement cannot know the tag it will be fenced with. Any text that
   imitates a delimiter is rewritten.
4. The prompt states that quoted text is data and defines tampering explicitly.
5. The model also reports tampering per claimant. A statement flagged by *both* passes of *both*
   consenting validators is a strike: bond forfeited, proposal removed from the award, pot share still paid
   at the final split. A split vote is `unclear`, which is not a strike; striking requires agreement.

### Failure handling

The non-deterministic block never raises on bad model output; it returns a typed result. If consensus
itself fails, the call is charged against a bounded retry budget and the case remains open. A call can
end in: estimate (settles), inconclusive (counted, max 3), failure (counted, cooldown). After 6 calls,
3 inconclusive rulings, or the ruling deadline (reveal deadline + 3 days) the case settles at the default
split that the sponsor published at opening. Cooldowns are 60 s doubling to 1 h so a loop of calls cannot
burn validator work for free. Free text chosen by the leader (the rationale and a failure reason) is
stored without control or invisible characters, because validators do not compare it.

Trade-off: tamper flags only count in a decisive ruling. A statement that makes the model unsure
yields an inconclusive ruling and, after the budget, the default split, without a strike. The default
split is published when the case opens, so every claimant can see the fallback before sealing.

## Money

An internal pull-payment ledger holds all balances:

| Account | Grows when | Shrinks when |
| --- | --- | --- |
| `credit[owner]` | deposit, payout, refund, forfeit share | open_case (pot), seal (bond), withdraw |
| locked pot | open_case | settle / lapse / cancel |
| locked bonds | seal / reseal keeps bond | settle / lapse / withdraw_position |

Invariant checked by the tests: `sum(credits) + locked pots + locked bonds <= contract balance`, and
per-account credits sum to the aggregate counter. Settlement is a pure ledger update, so there are no
external calls to fail halfway. `withdraw_credit` is the only function that sends native tokens.

Rounding: `_split_pot` floors every payout and gives the leftover wei to the largest share (lowest claimant
index on ties), so the payouts always sum to the pot exactly. `_average` floors every coordinate and hands
the leftover basis points to the largest fractional remainders (lowest index on ties), so an averaged split
still sums to 10000. The umpire's percent shares are rescaled with the same largest-remainder rule.

## Timeline guarantees

* `seal_by`: from now + 2 minutes up to 30 days.
* `reveal_by`: at least 2 minutes and at most 7 days after `seal_by`.
* `rule_by = reveal_by + 3 days`. After it, only deterministic routes remain.
* If every claimant has revealed, resolution is available immediately; nobody has to wait for the window.
* A case can never get stuck: every state has a deterministic way out.

## What is intentionally not here

* No appeals, no multi-round bargaining. One sealed round keeps the equivalence problem small enough to
  be decided reliably by validators.
* No external data or web access. The charter and statements are the evidence; the contract makes no
  claim about their truth beyond what the claimants stake bonds on.
* No admin keys, upgrade hooks, or owner-only functions.
