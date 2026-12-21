"""Hybrid memory retrieval: BM25 + TF-IDF cosine, fused by rank.

``orchestrator.memory`` search is a plain substring/tag match. This
module adds ranked retrieval over the same kind of entries without any
dependency or network call: two classic lexical scorers run over an
in-memory index and their rankings are combined with weighted
reciprocal rank fusion (RRF).

- BM25 rewards exact term matches, saturates term frequency, and
  normalises for document length (``k1``/``b`` are the usual knobs).
- TF-IDF cosine compares sublinear-TF, smoothed-IDF vectors, so it
  favours documents whose overall term mix resembles the query.
- RRF fuses *ranks*, not raw scores, so the two scorers never need
  their incomparable scales calibrated against each other.

This is lexical retrieval only: it matches words, not meaning. A query
about "cars" will not find a document that only says "automobile".
Scores are deterministic — the same index and query always produce the
same hits in the same order (ties break by BM25 score, then TF-IDF
score, then document id).
"""
import json
import math
import re
from collections import Counter
from dataclasses import dataclass, field

_TOKEN = re.compile(r"[a-z0-9]+")


def tokenize(text):
    """Lowercase alphanumeric tokens; punctuation is a separator."""
    return _TOKEN.findall(str(text).lower())


@dataclass
class Document:
    """One indexed entry. ``id`` is the memory key it came from."""

    id: str
    text: str
    metadata: dict = field(default_factory=dict)
    tags: tuple = ()


@dataclass
class RetrievalHit:
    """One search result with the full score breakdown.

    ``score`` is the fused RRF score (higher is better; its absolute
    value depends on ``rrf_k`` and the weights, so compare it only
    within one search). ``bm25_rank``/``tfidf_rank`` are 1-based ranks
    in each scorer's own ranking, or ``None`` when that scorer gave
    the document no positive score.
    """

    id: str
    text: str
    score: float
    bm25_score: float
    tfidf_score: float
    bm25_rank: int | None
    tfidf_rank: int | None
    matched_terms: tuple = ()
    metadata: dict = field(default_factory=dict)
    tags: tuple = ()

    def to_dict(self):
        return {
            "id": self.id,
            "text": self.text,
            "score": round(self.score, 6),
            "bm25_score": round(self.bm25_score, 6),
            "tfidf_score": round(self.tfidf_score, 6),
            "bm25_rank": self.bm25_rank,
            "tfidf_rank": self.tfidf_rank,
            "matched_terms": list(self.matched_terms),
            "metadata": dict(self.metadata),
            "tags": list(self.tags),
        }


def reciprocal_rank_fusion(rankings, weights=None, k=60):
    """Fuse ranked id lists into one ``[(id, score), ...]`` ranking.

    Each ranking contributes ``weight / (k + rank)`` per id (rank is
    1-based). Ids missing from a ranking get nothing from it. Larger
    ``k`` flattens the advantage of top ranks. Ties break by id so the
    output is fully deterministic.
    """
    if k < 0:
        raise ValueError("k must be >= 0")
    rankings = [list(r) for r in rankings]
    if weights is None:
        weights = [1.0] * len(rankings)
    weights = list(weights)
    if len(weights) != len(rankings):
        raise ValueError("weights must match the number of rankings")
    if any(w < 0 for w in weights):
        raise ValueError("weights must be >= 0")
    scores = {}
    for ranking, weight in zip(rankings, weights):
        if weight == 0:
            continue
        seen = set()
        for rank, doc_id in enumerate(ranking, start=1):
            if doc_id in seen:  # only the best rank in a list counts
                continue
            seen.add(doc_id)
            scores[doc_id] = scores.get(doc_id, 0.0) + weight / (k + rank)
    return sorted(scores.items(), key=lambda item: (-item[1], item[0]))


class HybridRetriever:
    """BM25 + TF-IDF index over text documents, searched by RRF.

    ``bm25_weight``/``tfidf_weight`` are relative (they are normalised
    internally); set one to 0 to use a single scorer. Adding a
    document whose id already exists replaces it.
    """

    def __init__(self, k1=1.5, b=0.75, rrf_k=60,
                 bm25_weight=0.5, tfidf_weight=0.5):
        if k1 < 0:
            raise ValueError("k1 must be >= 0")
        if not 0.0 <= b <= 1.0:
            raise ValueError("b must be between 0 and 1")
        if rrf_k < 0:
            raise ValueError("rrf_k must be >= 0")
        if bm25_weight < 0 or tfidf_weight < 0:
            raise ValueError("weights must be >= 0")
        if bm25_weight == 0 and tfidf_weight == 0:
            raise ValueError("at least one scorer weight must be > 0")
        total = bm25_weight + tfidf_weight
        self.k1, self.b, self.rrf_k = k1, b, rrf_k
        self.bm25_weight = bm25_weight / total
        self.tfidf_weight = tfidf_weight / total
        self._docs = {}          # id -> Document
        self._term_freqs = {}    # id -> Counter of tokens
        self._doc_freq = Counter()  # term -> number of documents
        self._total_len = 0

    # -- indexing ----------------------------------------------------

    def add(self, doc_id, text, metadata=None, tags=()):
        """Index ``text`` under ``doc_id``, replacing any previous entry."""
        if doc_id in self._docs:
            self.remove(doc_id)
        document = Document(str(doc_id), str(text),
                            dict(metadata or {}), tuple(tags))
        freqs = Counter(tokenize(document.text))
        self._docs[document.id] = document
        self._term_freqs[document.id] = freqs
        for term in freqs:
            self._doc_freq[term] += 1
        self._total_len += sum(freqs.values())
        return document

    def add_many(self, documents):
        """Add ``(id, text)`` pairs, dicts, or ``Document`` objects."""
        added = []
        for item in documents:
            if isinstance(item, Document):
                added.append(self.add(item.id, item.text,
                                      item.metadata, item.tags))
            elif isinstance(item, dict):
                added.append(self.add(item["id"], item["text"],
                                      item.get("metadata"),
                                      item.get("tags", ())))
            else:
                doc_id, text = item
                added.append(self.add(doc_id, text))
        return added

    def remove(self, doc_id):
        """Drop a document; returns True when one was present."""
        freqs = self._term_freqs.pop(str(doc_id), None)
        if freqs is None:
            return False
        del self._docs[str(doc_id)]
        for term in freqs:
            self._doc_freq[term] -= 1
            if self._doc_freq[term] == 0:
                del self._doc_freq[term]
        self._total_len -= sum(freqs.values())
        return True

    def clear(self):
        self._docs.clear()
        self._term_freqs.clear()
        self._doc_freq.clear()
        self._total_len = 0

    def __len__(self):
        return len(self._docs)

    def __contains__(self, doc_id):
        return str(doc_id) in self._docs

    def documents(self):
        """All indexed documents, sorted by id."""
        return [self._docs[doc_id] for doc_id in sorted(self._docs)]

    def index_memory(self, memory):
        """Index every live entry of an ``orchestrator.memory`` backend.

        Works with any object exposing ``keys()`` and ``get(key)``.
        Non-string values are indexed as their JSON text. Returns the
        number of entries indexed. Existing documents are kept, so
        call ``clear()`` first for a fresh snapshot.
        """
        count = 0
        for key in memory.keys():
            value = memory.get(key)
            text = value if isinstance(value, str) else json.dumps(
                value, default=str, sort_keys=True)
            self.add(key, text)
            count += 1
        return count

    @classmethod
    def from_memory(cls, memory, **kwargs):
        """A new retriever pre-loaded from a memory backend."""
        retriever = cls(**kwargs)
        retriever.index_memory(memory)
        return retriever

    # -- scoring -----------------------------------------------------

    def _bm25_idf(self, term):
        n = len(self._docs)
        df = self._doc_freq.get(term, 0)
        # Robertson IDF, shifted so it stays positive for common terms.
        return math.log(1.0 + (n - df + 0.5) / (df + 0.5))

    def _tfidf_idf(self, term):
        n = len(self._docs)
        df = self._doc_freq.get(term, 0)
        return math.log((1.0 + n) / (1.0 + df)) + 1.0

    def _bm25_scores(self, query_terms):
        if not self._docs:
            return {}
        avg_len = self._total_len / len(self._docs) or 1.0
        scores = {}
        for term in dict.fromkeys(query_terms):  # unique, query order
            idf = self._bm25_idf(term)
            for doc_id, freqs in self._term_freqs.items():
                tf = freqs.get(term, 0)
                if not tf:
                    continue
                doc_len = sum(freqs.values())
                norm = 1.0 - self.b + self.b * doc_len / avg_len
                scores[doc_id] = scores.get(doc_id, 0.0) + idf * (
                    tf * (self.k1 + 1.0) / (tf + self.k1 * norm))
        return {d: s for d, s in scores.items() if s > 0}

    def _tfidf_scores(self, query_terms):
        if not self._docs:
            return {}
        query_vec = {
            term: (1.0 + math.log(count)) * self._tfidf_idf(term)
            for term, count in Counter(query_terms).items()
        }
        query_norm = math.sqrt(sum(v * v for v in query_vec.values()))
        if query_norm == 0:
            return {}
        scores = {}
        for doc_id, freqs in self._term_freqs.items():
            if not freqs:
                continue
            dot = 0.0
            doc_norm_sq = 0.0
            for term, tf in freqs.items():
                weight = (1.0 + math.log(tf)) * self._tfidf_idf(term)
                doc_norm_sq += weight * weight
                if term in query_vec:
                    dot += weight * query_vec[term]
            if dot > 0 and doc_norm_sq > 0:
                scores[doc_id] = dot / (query_norm * math.sqrt(doc_norm_sq))
        return scores

    @staticmethod
    def _ranking(scores):
        """Ids sorted best-first; ties break by id."""
        return sorted(scores, key=lambda d: (-scores[d], d))

    def search(self, query, top_k=5, tag=None):
        """Return up to ``top_k`` hits, best first.

        Only documents sharing at least one query term can appear, so
        an empty query or a query with no overlap returns ``[]``.
        ``tag`` restricts results to documents carrying that tag (the
        scorers still see the whole index, keeping IDF stable).
        """
        if top_k is None or top_k < 1:
            raise ValueError("top_k must be >= 1")
        query_terms = tokenize(query)
        if not query_terms or not self._docs:
            return []
        bm25 = self._bm25_scores(query_terms)
        tfidf = self._tfidf_scores(query_terms)
        if tag is not None:
            keep = {d for d, doc in self._docs.items() if tag in doc.tags}
            bm25 = {d: s for d, s in bm25.items() if d in keep}
            tfidf = {d: s for d, s in tfidf.items() if d in keep}
        bm25_ranking = self._ranking(bm25)
        tfidf_ranking = self._ranking(tfidf)
        fused = reciprocal_rank_fusion(
            [bm25_ranking, tfidf_ranking],
            weights=[self.bm25_weight, self.tfidf_weight],
            k=self.rrf_k,
        )
        bm25_ranks = {d: i for i, d in enumerate(bm25_ranking, start=1)}
        tfidf_ranks = {d: i for i, d in enumerate(tfidf_ranking, start=1)}
        unique_terms = list(dict.fromkeys(query_terms))
        hits = []
        for doc_id, fused_score in fused:
            document = self._docs[doc_id]
            hits.append(RetrievalHit(
                id=doc_id,
                text=document.text,
                score=fused_score,
                bm25_score=bm25.get(doc_id, 0.0),
                tfidf_score=tfidf.get(doc_id, 0.0),
                bm25_rank=bm25_ranks.get(doc_id),
                tfidf_rank=tfidf_ranks.get(doc_id),
                matched_terms=tuple(
                    t for t in unique_terms if t in self._term_freqs[doc_id]),
                metadata=dict(document.metadata),
                tags=document.tags,
            ))
        # RRF already ordered these; re-sort with score tie-breaks so
        # equal fused scores still prefer the stronger raw match.
        hits.sort(key=lambda h: (-h.score, -h.bm25_score,
                                 -h.tfidf_score, h.id))
        return hits[:top_k]
