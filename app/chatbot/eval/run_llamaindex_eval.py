"""Head-to-head retrieval comparison: LlamaIndex's own `VectorStoreIndex`/
retriever abstractions (`app.chatbot.eval.llamaindex_retriever`) against
this project's existing hand-rolled pgvector/HNSW retrieval
(`app.chatbot.retrieval.retrieve_chunks`), on the same golden questions.

Deliberately bypasses `app.chatbot.graph`'s LangGraph agent for BOTH sides
-- going through `run_chat_turn`/`run_retrieval_turn` would confound the
comparison, since many golden questions already score a perfect 1.0/1.0
via the `lookup_structured_data` exact-id-lookup tool rather than via chunk
search at all (see `run_chatbot_eval.py`'s own module docstring). Calling
each retriever directly, per question, with no tool-decision step, measures
*retrieval quality*, not *agent tool-routing quality*. One real consequence:
the `retrieval_mode` values this script writes
(`"llamaindex"`/`"pgvector_direct"`) are NOT directly comparable to the
existing `"agent"`/`"agent+graph"` rows in the same `ChatEvalResult` table
-- see docs/architecture/application-services/rag-chatbot.md's "LlamaIndex
retrieval comparison" section for the full methodology and results.

Only the four chunk-answerable golden-question categories
(`candidate_profile`/`job_description`/`skill`/`course`) are in scope --
`candidate_graph`/`job_graph` are graph-only and have no chunk-level ground
truth for either retriever to be scored against.

Does not touch `app.chatbot.graph`/`app.chatbot.tools`/`app.chatbot.retrieval`/
the live chat page at all -- this is a new, standalone comparison, not a
change to production chatbot behavior.

Run with: python -m app.chatbot.eval.run_llamaindex_eval [--top-k N]
  [--n-candidates N] [--n-jobs N] [--n-skills N] [--n-courses N]
  [--embedding-model MODEL] [--no-persist]
"""
import argparse
import logging
import os
from collections import defaultdict
from datetime import datetime, timezone

import mlflow

from app.chatbot.eval import llamaindex_retriever
from app.chatbot.eval.golden_questions import build_golden_questions
from app.chatbot.models import DEFAULT_CHUNK_EMBEDDING_MODEL, ChatEvalResult
from app.chatbot.retrieval import retrieve_chunks
from app.common.config import settings
from app.db import SessionLocal
from app.evaluation.metrics import precision_at_k, recall_at_k

logger = logging.getLogger(__name__)

MLFLOW_EXPERIMENT_NAME = "jme-chatbot-llamaindex-retrieval"
MLFLOW_TRACKING_URI = settings.mlflow_tracking_uri

RETRIEVAL_MODE_LLAMAINDEX = "llamaindex"
# A new, distinct string, not a reuse of the pre-existing but now-stale
# "vector" value (ChatEvalResult's own docstring describes that one as
# meaning something slightly different, from before the agent-routing
# refactor) -- avoids conflating two methodologies under one label.
RETRIEVAL_MODE_PGVECTOR_DIRECT = "pgvector_direct"

# The only categories with chunk-level ground truth
# (expected_source_type/expected_source_entity_id pointing at a real
# DocumentChunk) -- candidate_graph/job_graph are graph-only and excluded.
_CHUNK_CATEGORIES = ("candidate_profile", "job_description", "skill", "course")

_METRIC_NAMES = ("precision_at_k", "recall_at_k")


def _avg(values: list[float]) -> float:
    return round(sum(values) / len(values), 4) if values else 0.0


def _score(ranked_ids: list[int], relevant_ids: set[int], top_k: int) -> tuple[float, float]:
    if not relevant_ids:
        return 0.0, 0.0
    return precision_at_k(ranked_ids, relevant_ids, top_k), recall_at_k(ranked_ids, relevant_ids, top_k)


def _eval_one_question(item: dict, index, session, top_k: int) -> dict:
    """Scores both retrievers against the same question, independently.
    Neither call goes through the LangGraph agent -- see module docstring.
    """
    llamaindex_hits = llamaindex_retriever.retrieve(index, item["question"], top_k=top_k)
    pgvector_hits = retrieve_chunks(session, item["question"], role="admin", top_k=top_k)

    def _relevant_ids(hits) -> set[int]:
        return {
            hit_chunk_id for hit_chunk_id, hit_source_type, hit_source_entity_id in hits
            if hit_source_type == item["expected_source_type"]
            and hit_source_entity_id == item["expected_source_entity_id"]
        }

    llamaindex_relevant = _relevant_ids(
        (h.chunk_id, h.source_type, h.source_entity_id) for h in llamaindex_hits
    )
    pgvector_relevant = _relevant_ids(
        (c.chunk_id, c.source_type, c.source_entity_id) for c in pgvector_hits
    )

    llamaindex_ids = [h.chunk_id for h in llamaindex_hits]
    pgvector_ids = [c.chunk_id for c in pgvector_hits]

    llamaindex_precision, llamaindex_recall = _score(llamaindex_ids, llamaindex_relevant, top_k)
    pgvector_precision, pgvector_recall = _score(pgvector_ids, pgvector_relevant, top_k)

    return {
        "category": item["expected_source_type"], "question": item["question"],
        "expected_answer": item["expected_answer"],
        "llamaindex_ids": llamaindex_ids, "llamaindex_precision": llamaindex_precision,
        "llamaindex_recall": llamaindex_recall,
        "pgvector_ids": pgvector_ids, "pgvector_precision": pgvector_precision,
        "pgvector_recall": pgvector_recall,
    }


def _persist_results(session, run_at: datetime, config_label: str, per_question: list[dict]) -> None:
    """Writes one `ChatEvalResult` row per question per retrieval mode.
    `generated_answer=""` and all four LLM-judge score columns are set to
    `0.0` -- this is a retrieval-only run, no answer is generated and no
    judge is called, so these are structural placeholders, not real judged
    zeros. A future reader of this table should not mistake them for a
    model that failed every judge call.
    """
    for row in per_question:
        session.add(ChatEvalResult(
            run_at=run_at, question=row["question"], expected_answer=row["expected_answer"],
            retrieval_mode=RETRIEVAL_MODE_LLAMAINDEX, retrieved_chunk_ids=row["llamaindex_ids"],
            generated_answer="", relevance_score=0.0, coherence_score=0.0,
            faithfulness_score=0.0, groundedness_score=0.0,
            precision_at_k=round(row["llamaindex_precision"], 4),
            recall_at_k=round(row["llamaindex_recall"], 4), config_label=config_label,
        ))
        session.add(ChatEvalResult(
            run_at=run_at, question=row["question"], expected_answer=row["expected_answer"],
            retrieval_mode=RETRIEVAL_MODE_PGVECTOR_DIRECT, retrieved_chunk_ids=row["pgvector_ids"],
            generated_answer="", relevance_score=0.0, coherence_score=0.0,
            faithfulness_score=0.0, groundedness_score=0.0,
            precision_at_k=round(row["pgvector_precision"], 4),
            recall_at_k=round(row["pgvector_recall"], 4), config_label=config_label,
        ))
    session.commit()


def _log_to_mlflow(run_at: datetime, config_label: str, n: int, summary: dict) -> None:
    os.environ.setdefault("MLFLOW_SUPPRESS_PRINTING_URL_TO_STDOUT", "true")
    try:
        mlflow.set_tracking_uri(MLFLOW_TRACKING_URI)
        mlflow.set_experiment(MLFLOW_EXPERIMENT_NAME)
        with mlflow.start_run(run_name=f"llamaindex-eval-{run_at.isoformat()}"):
            mlflow.log_params({"config_label": config_label, "n_questions": n})
            for mode, (averages, by_category) in summary.items():
                mlflow.log_metrics({f"{name}_{mode}": value for name, value in averages.items()})
                for category, cat_averages in by_category.items():
                    mlflow.log_metrics(
                        {f"{name}_{mode}_{category}": value for name, value in cat_averages.items()}
                    )
    except Exception:
        logger.warning("MLflow logging failed (tracking server unreachable?).", exc_info=True)


def run_llamaindex_eval(
    session, top_k: int = 5, n_candidates: int = 10, n_jobs: int = 10,
    n_skills: int = 10, n_courses: int = 10, embedding_model: str = DEFAULT_CHUNK_EMBEDDING_MODEL,
    persist_results: bool = True,
) -> dict[str, tuple[dict, dict]]:
    """Runs the comparison and returns `{"llamaindex": (averages, by_category),
    "pgvector_direct": (averages, by_category)}`.
    """
    questions = [
        item for item in build_golden_questions(
            session, n_candidates=n_candidates, n_jobs=n_jobs, n_skills=n_skills, n_courses=n_courses,
            n_candidate_graph=0, n_job_graph=0,
        )
        if item["expected_source_type"] in _CHUNK_CATEGORIES
    ]
    config_label = f"embedding_model={embedding_model},top_k={top_k},n_questions={len(questions)}"
    run_at = datetime.now(timezone.utc)

    index = llamaindex_retriever.build_index(
        session, source_types=list(_CHUNK_CATEGORIES), embedding_model=embedding_model,
    )
    per_question = [_eval_one_question(item, index, session, top_k) for item in questions]

    if persist_results:
        _persist_results(session, run_at, config_label, per_question)

    summary: dict[str, tuple[dict, dict]] = {}
    for mode, precision_key, recall_key in (
        ("llamaindex", "llamaindex_precision", "llamaindex_recall"),
        ("pgvector_direct", "pgvector_precision", "pgvector_recall"),
    ):
        metric_totals: dict[str, list[float]] = {name: [] for name in _METRIC_NAMES}
        by_category_totals: dict[str, dict[str, list[float]]] = defaultdict(
            lambda: {name: [] for name in _METRIC_NAMES}
        )
        for row in per_question:
            metric_totals["precision_at_k"].append(row[precision_key])
            metric_totals["recall_at_k"].append(row[recall_key])
            by_category_totals[row["category"]]["precision_at_k"].append(row[precision_key])
            by_category_totals[row["category"]]["recall_at_k"].append(row[recall_key])
        averages = {name: _avg(values) for name, values in metric_totals.items()}
        by_category = {
            category: {name: _avg(values) for name, values in totals.items()}
            for category, totals in by_category_totals.items()
        }
        summary[mode] = (averages, by_category)

    _log_to_mlflow(run_at, config_label, len(questions), summary)
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--top-k", type=int, default=5)
    parser.add_argument("--n-candidates", type=int, default=10)
    parser.add_argument("--n-jobs", type=int, default=10)
    parser.add_argument("--n-skills", type=int, default=10)
    parser.add_argument("--n-courses", type=int, default=10)
    parser.add_argument("--embedding-model", default=DEFAULT_CHUNK_EMBEDDING_MODEL)
    parser.add_argument("--no-persist", action="store_true")
    args = parser.parse_args()

    db_session = SessionLocal()
    result_summary = run_llamaindex_eval(
        db_session, top_k=args.top_k, n_candidates=args.n_candidates, n_jobs=args.n_jobs,
        n_skills=args.n_skills, n_courses=args.n_courses, embedding_model=args.embedding_model,
        persist_results=not args.no_persist,
    )
    for mode, (avgs, by_cat) in result_summary.items():
        print(f"[{mode}] overall: {avgs}")
        for category, cat_avgs in by_cat.items():
            print(f"  [{mode}][{category}] {cat_avgs}")
    db_session.close()
