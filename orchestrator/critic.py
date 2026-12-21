"""Multi-agent debate: proposer, critics and a judge, scored openly.

Three roles, all deterministic and dependency-free:

- A ``Proposer`` turns candidate answers into ``Proposal`` objects.
- ``Critic`` agents each review every proposal through one lens
  (relevance, evidence, risk by default), scoring transparent lexical
  criteria in ``[0, 1]`` and naming strengths and concerns.
- A ``Judge`` averages the critics, ranks the proposals, and reports
  how much the critics *disagreed* (population stdev of their scores)
  plus a heuristic ``confidence`` for the winner.

``Debate`` runs several rounds: after the first, each critic's score
moves part-way toward the other critics' mean for that proposal, so
disagreement shrinks round by round and the history shows whether the
panel converged or stayed split.

Honesty note: the criteria are lexical heuristics — term overlap with
the question, evidence count and overlap, specificity, clarity, and
penalties for absolute or vague wording. They do not verify facts and
cannot tell a true claim from a fluent false one. ``confidence`` is a
bounded heuristic combining winner score, critic agreement and winning
margin; it is not a calibrated probability. Use this to rank and
surface disagreement, not as proof an answer is correct.
"""
import math
import re
from dataclasses import dataclass, field

from .retrieval import tokenize

_STOPWORDS = frozenset(
    "a an and are as at be by for from how in into is it of on or "
    "should that the this to what when where which who why with".split()
)
_ABSOLUTE = frozenset(
    "always never guaranteed guarantee certainly definitely impossible "
    "everyone nobody perfect flawless".split()
)
_VAGUE = frozenset(
    "maybe perhaps stuff things something somehow generally probably "
    "various etc whatever likely".split()
)
_NUMBER = re.compile(r"\d")

CRITERIA = ("relevance", "evidence", "specificity", "clarity", "caution")


def _content_terms(text):
    return [t for t in tokenize(text) if t not in _STOPWORDS]


def _clamp01(value):
    return max(0.0, min(1.0, value))


def disagreement(scores):
    """Population stdev of critic scores: 0 = unanimous, max 0.5."""
    scores = list(scores)
    if len(scores) < 2:
        return 0.0
    mean = sum(scores) / len(scores)
    return math.sqrt(sum((s - mean) ** 2 for s in scores) / len(scores))


@dataclass
class Proposal:
    """One candidate answer. ``evidence`` holds supporting snippets."""

    id: str
    text: str
    evidence: tuple = ()
    author: str = "proposer"

    def __post_init__(self):
        self.id = str(self.id)
        self.text = str(self.text)
        if isinstance(self.evidence, str):
            self.evidence = (self.evidence,)
        else:
            self.evidence = tuple(str(e) for e in self.evidence)


@dataclass
class Critique:
    """One critic's review of one proposal."""

    proposal_id: str
    critic: str
    score: float
    criteria: dict = field(default_factory=dict)
    strengths: tuple = ()
    concerns: tuple = ()

    def to_dict(self):
        return {
            "proposal_id": self.proposal_id,
            "critic": self.critic,
            "score": round(self.score, 4),
            "criteria": {k: round(v, 4) for k, v in self.criteria.items()},
            "strengths": list(self.strengths),
            "concerns": list(self.concerns),
        }


@dataclass
class Judgement:
    """The judge's verdict for one round of critiques."""

    question: str
    winner: Proposal
    ranking: tuple          # proposal ids, best first
    scores: dict            # proposal id -> mean critic score
    confidence: float       # heuristic in [0, 1], not a probability
    disagreement: float     # mean per-proposal critic stdev
    disagreement_by_proposal: dict
    margin: float           # winner score minus runner-up (0 if alone)
    critiques: tuple = ()

    def to_dict(self):
        return {
            "question": self.question,
            "winner_id": self.winner.id,
            "ranking": list(self.ranking),
            "scores": {k: round(v, 4) for k, v in self.scores.items()},
            "confidence": round(self.confidence, 4),
            "disagreement": round(self.disagreement, 4),
            "disagreement_by_proposal": {
                k: round(v, 4)
                for k, v in self.disagreement_by_proposal.items()
            },
            "margin": round(self.margin, 4),
            "critiques": [c.to_dict() for c in self.critiques],
        }

    def summary(self):
        lines = [
            f"winner: {self.winner.id} "
            f"(score {self.scores[self.winner.id]:.2f}, "
            f"confidence {self.confidence:.2f}, "
            f"disagreement {self.disagreement:.2f}, "
            f"margin {self.margin:.2f})"
        ]
        for proposal_id in self.ranking:
            lines.append(
                f"  {proposal_id}: score {self.scores[proposal_id]:.2f}, "
                f"disagreement "
                f"{self.disagreement_by_proposal[proposal_id]:.2f}")
        return "\n".join(lines)


@dataclass
class DebateResult:
    """Every round's judgement; ``final`` is the last round."""

    question: str
    judgements: tuple

    @property
    def final(self):
        return self.judgements[-1]

    @property
    def winner(self):
        return self.final.winner

    @property
    def confidence(self):
        return self.final.confidence

    @property
    def disagreement(self):
        return self.final.disagreement

    @property
    def converged(self):
        """True when final disagreement is no worse than round one's."""
        return (len(self.judgements) == 1
                or self.final.disagreement
                <= self.judgements[0].disagreement + 1e-9)

    def to_dict(self):
        return {
            "question": self.question,
            "rounds": len(self.judgements),
            "converged": self.converged,
            "final": self.final.to_dict(),
            "disagreement_by_round": [
                round(j.disagreement, 4) for j in self.judgements
            ],
        }

    def summary(self):
        header = (f"debate over {len(self.judgements)} round(s), "
                  f"disagreement "
                  f"{' -> '.join(f'{j.disagreement:.2f}' for j in self.judgements)}")
        return header + "\n" + self.final.summary()


class Proposer:
    """Wraps candidate answers as proposals with stable ids."""

    def __init__(self, name="proposer"):
        self.name = name

    def propose(self, candidates):
        """Strings become ``p1``, ``p2``, ...; Proposals pass through.

        A candidate may also be a dict with ``text`` and optional
        ``id``/``evidence``. Authorship is stamped with this proposer's
        name unless a passed-in proposal already names someone else.
        """
        proposals = []
        for index, candidate in enumerate(candidates, start=1):
            if isinstance(candidate, Proposal):
                proposal = candidate
            elif isinstance(candidate, dict):
                proposal = Proposal(
                    candidate.get("id", f"p{index}"),
                    candidate["text"],
                    candidate.get("evidence", ()),
                )
            else:
                proposal = Proposal(f"p{index}", candidate)
            if proposal.author == "proposer":
                proposal.author = self.name
            proposals.append(proposal)
        return proposals


def score_criteria(question, proposal):
    """Lexical criterion scores in ``[0, 1]`` for one proposal.

    - relevance: share of the question's content terms the proposal
      uses (0.5, neutral, when the question has no content terms).
    - evidence: snippet count (saturating at three) plus how much of
      the proposal's vocabulary the evidence actually covers.
    - specificity: length up to ~40 words, vocabulary variety, and
      whether any concrete number appears.
    - clarity: readable sentence length, minus vague wording.
    - caution: 1.0 minus penalties for absolute claims.
    """
    question_terms = set(_content_terms(question))
    proposal_terms = _content_terms(proposal.text)
    proposal_set = set(proposal_terms)
    words = tokenize(proposal.text)

    if question_terms:
        relevance = len(question_terms & proposal_set) / len(question_terms)
    else:
        relevance = 0.5

    if proposal.evidence:
        evidence_terms = set()
        for snippet in proposal.evidence:
            evidence_terms.update(_content_terms(snippet))
        coverage = (len(evidence_terms & proposal_set) / len(proposal_set)
                    if proposal_set else 0.0)
        evidence = 0.6 * min(1.0, len(proposal.evidence) / 3.0) \
            + 0.4 * coverage
    else:
        evidence = 0.0

    variety = len(set(words)) / len(words) if words else 0.0
    specificity = (0.4 * min(1.0, len(words) / 40.0)
                   + 0.3 * variety
                   + 0.3 * (1.0 if _NUMBER.search(proposal.text) else 0.0))

    sentences = [s for s in re.split(r"[.!?]+", proposal.text) if s.strip()]
    avg_sentence = len(words) / len(sentences) if sentences else 0.0
    if not words:
        clarity = 0.0
    elif 6 <= avg_sentence <= 28:
        clarity = 1.0
    elif avg_sentence < 6:
        clarity = 0.4 + 0.1 * avg_sentence
    else:
        clarity = max(0.2, 1.0 - (avg_sentence - 28) / 40.0)
    vague_hits = sum(1 for w in words if w in _VAGUE)
    clarity = _clamp01(clarity - 0.12 * vague_hits)

    absolute_hits = sum(1 for w in words if w in _ABSOLUTE)
    caution = _clamp01(1.0 - 0.2 * absolute_hits)

    return {
        "relevance": _clamp01(relevance),
        "evidence": _clamp01(evidence),
        "specificity": _clamp01(specificity),
        "clarity": clarity,
        "caution": caution,
    }


class Critic:
    """Reviews proposals through one weighted lens over the criteria."""

    def __init__(self, name, weights):
        if not weights:
            raise ValueError("a critic needs at least one criterion weight")
        unknown = set(weights) - set(CRITERIA)
        if unknown:
            raise ValueError(f"unknown criteria: {sorted(unknown)}")
        if any(w < 0 for w in weights.values()):
            raise ValueError("weights must be >= 0")
        total = sum(weights.values())
        if total == 0:
            raise ValueError("at least one weight must be > 0")
        self.name = str(name)
        self.weights = {k: v / total for k, v in weights.items()}

    def review(self, question, proposal):
        criteria = score_criteria(question, proposal)
        score = sum(self.weights[k] * criteria[k] for k in self.weights)
        strengths = tuple(
            f"{k} strong ({criteria[k]:.2f})"
            for k in self.weights if criteria[k] >= 0.7)
        concerns = tuple(
            f"{k} weak ({criteria[k]:.2f})"
            for k in self.weights if criteria[k] <= 0.35)
        if not proposal.evidence and "evidence" in self.weights:
            concerns += ("no evidence supplied",)
        return Critique(proposal.id, self.name, _clamp01(score),
                        criteria, strengths, concerns)


def default_critics():
    """The standard three-lens panel: relevance, evidence, risk."""
    return [
        Critic("relevance", {"relevance": 0.5, "specificity": 0.3,
                             "clarity": 0.2}),
        Critic("evidence", {"evidence": 0.55, "relevance": 0.25,
                            "specificity": 0.2}),
        Critic("risk", {"caution": 0.5, "evidence": 0.25,
                        "clarity": 0.25}),
    ]


def _coerce_proposals(proposals):
    coerced = Proposer().propose(list(proposals))
    if not coerced:
        raise ValueError("at least one proposal is required")
    ids = [p.id for p in coerced]
    if len(set(ids)) != len(ids):
        raise ValueError(f"proposal ids must be unique: {ids}")
    return coerced


class Judge:
    """Aggregates critic scores into a ranking, disagreement, confidence."""

    def __init__(self, critics=None):
        self.critics = list(critics) if critics is not None \
            else default_critics()
        if not self.critics:
            raise ValueError("a judge needs at least one critic")

    def critique_all(self, question, proposals):
        return [critic.review(question, proposal)
                for proposal in proposals for critic in self.critics]

    def judge(self, question, proposals, critiques=None):
        """Rank proposals; pass ``critiques`` to judge existing reviews."""
        proposals = _coerce_proposals(proposals)
        if critiques is None:
            critiques = self.critique_all(question, proposals)
        critiques = tuple(critiques)
        by_proposal = {p.id: [] for p in proposals}
        for critique in critiques:
            if critique.proposal_id not in by_proposal:
                raise ValueError(
                    f"critique for unknown proposal {critique.proposal_id!r}")
            by_proposal[critique.proposal_id].append(critique.score)
        if any(not scores for scores in by_proposal.values()):
            raise ValueError("every proposal needs at least one critique")

        scores = {pid: sum(s) / len(s) for pid, s in by_proposal.items()}
        spread = {pid: disagreement(s) for pid, s in by_proposal.items()}
        ranking = tuple(sorted(
            scores, key=lambda pid: (-scores[pid], spread[pid], pid)))
        winner = next(p for p in proposals if p.id == ranking[0])
        margin = (scores[ranking[0]] - scores[ranking[1]]
                  if len(ranking) > 1 else 0.0)
        # Heuristic confidence: winner quality, critic agreement about
        # the winner, and how clearly it beat the runner-up. A lone
        # proposal gets a neutral margin term — nothing to beat.
        agreement = 1.0 - min(1.0, spread[winner.id] * 2.0)
        margin_factor = min(1.0, margin / 0.25) if len(ranking) > 1 else 0.5
        confidence = _clamp01(0.45 * scores[winner.id]
                              + 0.30 * agreement
                              + 0.25 * margin_factor)
        return Judgement(
            question=str(question),
            winner=winner,
            ranking=ranking,
            scores=scores,
            confidence=confidence,
            disagreement=sum(spread.values()) / len(spread),
            disagreement_by_proposal=spread,
            margin=margin,
            critiques=critiques,
        )


class Debate:
    """Multi-round debate: critics see peer scores and partially converge.

    Each round after the first, every critic's score for a proposal
    moves ``peer_pull`` of the way toward the mean of the *other*
    critics' scores for it. Criteria, strengths and concerns stay as
    originally reviewed — only the headline score moves — so the
    history honestly shows convergence of opinion, not new evidence.
    """

    def __init__(self, judge=None, rounds=2, peer_pull=0.25):
        if rounds < 1:
            raise ValueError("rounds must be >= 1")
        if not 0.0 <= peer_pull <= 1.0:
            raise ValueError("peer_pull must be between 0 and 1")
        self.judge = judge if judge is not None else Judge()
        self.rounds = rounds
        self.peer_pull = peer_pull

    def run(self, question, proposals):
        proposals = _coerce_proposals(proposals)
        critiques = self.judge.critique_all(question, proposals)
        judgements = [self.judge.judge(question, proposals, critiques)]
        for _ in range(self.rounds - 1):
            critiques = self._pull_toward_peers(critiques)
            judgements.append(
                self.judge.judge(question, proposals, critiques))
        return DebateResult(str(question), tuple(judgements))

    def _pull_toward_peers(self, critiques):
        by_proposal = {}
        for critique in critiques:
            by_proposal.setdefault(critique.proposal_id, []).append(critique)
        adjusted = []
        for critique in critiques:
            peers = [c.score for c in by_proposal[critique.proposal_id]
                     if c is not critique]
            if not peers:
                adjusted.append(critique)
                continue
            peer_mean = sum(peers) / len(peers)
            new_score = _clamp01(
                critique.score
                + self.peer_pull * (peer_mean - critique.score))
            adjusted.append(Critique(
                critique.proposal_id, critique.critic, new_score,
                critique.criteria, critique.strengths, critique.concerns))
        return adjusted


def debate(question, proposals, rounds=2, critics=None):
    """One-call debate with the default panel (or supplied critics)."""
    return Debate(Judge(critics), rounds=rounds).run(question, proposals)
