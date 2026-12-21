import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).parents[1]))

from orchestrator.critic import (
    Critic, Debate, Judge, Proposal, Proposer, debate, default_critics,
    disagreement, score_criteria,
)
from orchestrator.memory import InMemoryMemory
from orchestrator.retrieval import (
    HybridRetriever, reciprocal_rank_fusion, tokenize,
)


def _corpus():
    retriever = HybridRetriever()
    retriever.add("bm25", "BM25 ranks documents by term frequency and "
                          "document length normalisation",
                  tags=("search",))
    retriever.add("tfidf", "TF-IDF cosine similarity compares document "
                           "term vectors", tags=("search",))
    retriever.add("cooking", "Boil pasta in salted water for nine minutes",
                  tags=("food",))
    retriever.add("agents", "Agents plan, route tools and remember "
                            "previous runs", tags=("agents",))
    return retriever


# -- retrieval -------------------------------------------------------

def test_tokenize_lowercases_and_splits_punctuation():
    assert tokenize("Hello, BM25! TF-IDF v2.") == [
        "hello", "bm25", "tf", "idf", "v2"]


def test_hybrid_search_ranks_relevant_document_first():
    hits = _corpus().search("term frequency document ranking")
    assert hits[0].id == "bm25"
    assert hits[0].bm25_rank == 1
    assert hits[0].tfidf_rank is not None
    assert hits[0].score > hits[-1].score
    assert "term" in hits[0].matched_terms
    assert "cooking" not in [h.id for h in hits]  # no shared terms


def test_search_is_deterministic_and_respects_top_k():
    retriever = _corpus()
    first = [h.to_dict() for h in retriever.search("document term", top_k=2)]
    second = [h.to_dict() for h in retriever.search("document term", top_k=2)]
    assert first == second
    assert len(first) == 2


def test_empty_query_and_no_overlap_return_no_hits():
    retriever = _corpus()
    assert retriever.search("") == []
    assert retriever.search("quantum entanglement photon") == []
    assert HybridRetriever().search("anything") == []


def test_tag_filter_restricts_results():
    hits = _corpus().search("document term", tag="food")
    assert hits == []
    hits = _corpus().search("document term", tag="search")
    assert {h.id for h in hits} == {"bm25", "tfidf"}


def test_add_replaces_and_remove_updates_index():
    retriever = _corpus()
    retriever.add("cooking", "document term frequency notes")
    assert len(retriever) == 4  # replaced, not duplicated
    assert retriever.search("pasta") == []  # old text gone
    assert retriever.remove("cooking") is True
    assert retriever.remove("cooking") is False
    assert "cooking" not in retriever
    assert len(retriever) == 3


def test_single_scorer_weights_and_validation():
    bm25_only = HybridRetriever(bm25_weight=1.0, tfidf_weight=0.0)
    bm25_only.add_many([("a", "alpha beta"), ("b", "alpha alpha gamma")])
    hits = bm25_only.search("alpha")
    assert hits and all(h.bm25_rank is not None for h in hits)
    for bad in ({"bm25_weight": 0, "tfidf_weight": 0}, {"b": 2.0},
                {"k1": -1}, {"rrf_k": -1}):
        try:
            HybridRetriever(**bad)
        except ValueError:
            pass
        else:
            raise AssertionError(f"expected ValueError for {bad}")
    try:
        bm25_only.search("alpha", top_k=0)
    except ValueError:
        pass
    else:
        raise AssertionError("expected ValueError for top_k=0")


def test_reciprocal_rank_fusion_combines_rankings():
    fused = reciprocal_rank_fusion(
        [["a", "b", "c"], ["b", "a", "d"]], weights=[1.0, 1.0], k=60)
    scores = dict(fused)
    # a and b hold ranks 1+2 in some order, so they tie at the top;
    # the deterministic tie-break orders them by id.
    assert [doc_id for doc_id, _ in fused[:2]] == ["a", "b"]
    assert scores["a"] == scores["b"] > scores["c"] == scores["d"]
    assert reciprocal_rank_fusion([["x"]], weights=[0.0]) == []


def test_retriever_indexes_memory_backend():
    memory = InMemoryMemory()
    memory.put("goal", "ship the agent orchestrator")
    memory.put("note", {"text": "buy milk and eggs"})
    retriever = HybridRetriever.from_memory(memory)
    assert len(retriever) == 2
    assert retriever.search("orchestrator")[0].id == "goal"
    assert retriever.search("milk")[0].id == "note"


def test_bm25_prefers_rare_term_match_over_common_term_match():
    retriever = HybridRetriever()
    retriever.add("common", "the agent runs the agent task")
    retriever.add("rare", "the agent runs the zephyr task")
    retriever.add("filler", "the agent runs the daily task")
    hits = retriever.search("zephyr")
    assert [h.id for h in hits] == ["rare"]
    assert hits[0].bm25_score > 0 and hits[0].tfidf_score > 0


# -- critic / debate ---------------------------------------------------

QUESTION = "How should the agent store memory between runs?"
STRONG = Proposal(
    "strong",
    "The agent should store memory between runs in SQLite with 3 "
    "indexed tables for goals, notes and run history, expiring stale "
    "entries after 30 days.",
    evidence=("SQLite memory backend stores goals and notes",
              "Run history table keeps previous runs for 30 days",
              "Indexed tables keep memory lookup fast between runs"),
)
WEAK = Proposal("weak", "Maybe just store stuff somehow, it always works.")


def test_proposer_wraps_strings_and_dicts():
    proposals = Proposer("planner").propose(
        ["first idea", {"text": "second", "evidence": "a snippet"}])
    assert [p.id for p in proposals] == ["p1", "p2"]
    assert proposals[0].author == "planner"
    assert proposals[1].evidence == ("a snippet",)


def test_criteria_reward_evidence_and_penalise_absolutes():
    strong = score_criteria(QUESTION, STRONG)
    weak = score_criteria(QUESTION, WEAK)
    assert strong["relevance"] > weak["relevance"]
    assert strong["evidence"] > 0.5
    assert weak["evidence"] == 0.0
    assert weak["caution"] < 1.0  # "always"
    assert all(0.0 <= v <= 1.0 for v in strong.values())


def test_critic_review_names_strengths_and_concerns():
    evidence_critic = default_critics()[1]
    review = evidence_critic.review(QUESTION, WEAK)
    assert "no evidence supplied" in review.concerns
    assert any("evidence weak" in c for c in review.concerns)
    strong_review = evidence_critic.review(QUESTION, STRONG)
    assert strong_review.score > review.score
    assert strong_review.strengths


def test_critic_rejects_unknown_criterion_and_bad_weights():
    for weights in ({"telepathy": 1.0}, {"relevance": -1.0}, {}):
        try:
            Critic("bad", weights)
        except ValueError:
            pass
        else:
            raise AssertionError(f"expected ValueError for {weights}")


def test_judge_ranks_strong_proposal_first_with_confidence():
    judgement = Judge().judge(QUESTION, [WEAK, STRONG])
    assert judgement.winner.id == "strong"
    assert judgement.ranking == ("strong", "weak")
    assert judgement.margin > 0
    assert 0.0 < judgement.confidence <= 1.0
    assert judgement.disagreement >= 0.0
    assert set(judgement.disagreement_by_proposal) == {"strong", "weak"}
    assert len(judgement.critiques) == 6  # 3 critics x 2 proposals
    payload = judgement.to_dict()
    assert payload["winner_id"] == "strong"
    assert "winner: strong" in judgement.summary()


def test_judge_is_deterministic_and_accepts_plain_strings():
    first = Judge().judge(QUESTION, [STRONG.text, WEAK.text])
    second = Judge().judge(QUESTION, [STRONG.text, WEAK.text])
    assert first.to_dict() == second.to_dict()
    assert first.winner.id == "p1"


def test_disagreement_is_zero_for_unanimous_scores():
    assert disagreement([0.5, 0.5, 0.5]) == 0.0
    assert disagreement([0.0, 1.0]) == 0.5
    assert disagreement([0.7]) == 0.0


def test_debate_rounds_reduce_disagreement():
    result = debate(QUESTION, [STRONG, WEAK], rounds=3)
    assert result.winner.id == "strong"
    spreads = [j.disagreement for j in result.judgements]
    assert spreads[-1] < spreads[0]
    assert result.converged is True
    assert result.to_dict()["rounds"] == 3
    assert "debate over 3 round(s)" in result.summary()


def test_single_proposal_and_validation_errors():
    judgement = Judge().judge(QUESTION, [STRONG])
    assert judgement.winner.id == "strong"
    assert judgement.margin == 0.0
    for call in (lambda: Judge().judge(QUESTION, []),
                 lambda: Judge().judge(QUESTION, [STRONG, STRONG]),
                 lambda: Debate(rounds=0),
                 lambda: Debate(peer_pull=2.0)):
        try:
            call()
        except ValueError:
            pass
        else:
            raise AssertionError("expected ValueError")


def test_custom_critic_panel_changes_lens():
    caution_only = Judge([Critic("caution", {"caution": 1.0})])
    judgement = caution_only.judge(QUESTION, [STRONG, WEAK])
    assert judgement.winner.id == "strong"  # weak says "always"
    assert judgement.disagreement == 0.0  # single critic cannot disagree
