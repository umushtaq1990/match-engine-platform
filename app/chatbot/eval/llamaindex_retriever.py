"""A second, independent retrieval implementation over the same
`DocumentChunk` rows `app.chatbot.retrieval.retrieve_chunks` already serves
-- built with LlamaIndex's own `Document`/`VectorStoreIndex`/retriever
abstractions, purely so `run_llamaindex_eval.py` can measure it head-to-head
against the existing hand-rolled pgvector/HNSW retrieval on the same golden
questions. See docs/architecture/application-services/rag-chatbot.md's
"LlamaIndex retrieval comparison" section for the full methodology and why
this exists.

Deliberately NOT imported by `app.chatbot.graph`/`app.chatbot.tools`/the
live chat page -- this module has no effect on production chatbot behavior,
and its dependency's real memory cost (~84MB RSS at import time, measured
directly -- see `app/requirements-golden-drilldown.txt`'s comment on this
line) is paid only when this comparison actually runs, never by the live
page's process. It also deliberately does NOT add
`llama-index-embeddings-ollama` as a second, parallel HTTP client:
`OllamaEmbedding` below wraps this project's own
`app.extraction.ollama_client.embed`/`embed_batch`, so there's still
exactly one Ollama client, one timeout policy, one MLflow tracing path.

Builds nodes directly (`TextNode`, not `Document` run through
`VectorStoreIndex.from_documents`'s default text-splitting pipeline) --
confirmed live (scratch test, 2026-11-30) that `from_documents` would
risk re-splitting an already-chunked, longer-than-default-chunk-size
`DocumentChunk.text` into multiple nodes, breaking the 1:1 chunk_id ->
node mapping this comparison depends on. Passing pre-built nodes straight
into `VectorStoreIndex(nodes=...)` skips that pipeline entirely -- verified
directly: a single long node stays a single node, metadata intact.
"""
from dataclasses import dataclass
from typing import List

from llama_index.core import VectorStoreIndex
from llama_index.core.base.embeddings.base import BaseEmbedding
from llama_index.core.schema import TextNode
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.chatbot.models import DEFAULT_CHUNK_EMBEDDING_MODEL, DocumentChunk
from app.extraction.ollama_client import embed, embed_batch


class OllamaEmbedding(BaseEmbedding):
    """Wires this project's own Ollama client into LlamaIndex's embedding
    abstraction, instead of the `llama-index-embeddings-ollama` package --
    see this module's docstring for why. `model_name` is a pydantic field
    (required by `BaseEmbedding`, itself a pydantic model), not a plain
    `__init__` argument.
    """

    model_name: str = DEFAULT_CHUNK_EMBEDDING_MODEL

    def _get_query_embedding(self, query: str) -> List[float]:
        return embed(self.model_name, query)

    def _get_text_embedding(self, text: str) -> List[float]:
        return embed(self.model_name, text)

    def _get_text_embeddings(self, texts: List[str]) -> List[List[float]]:
        # Overrides BaseEmbedding's default (a Python loop calling
        # _get_text_embedding once per text) -- one batched call to Ollama's
        # /api/embed instead of N round trips while indexing. Confirmed this
        # override path is actually exercised (not the default loop) via a
        # scratch test against a real VectorStoreIndex build (2026-11-30).
        return embed_batch(self.model_name, texts)

    async def _aget_query_embedding(self, query: str) -> List[float]:
        # ollama_client has no async variant and nothing else in
        # app/chatbot/ uses asyncio -- a thin sync wrapper, not a real
        # async implementation. BaseEmbedding requires this method to
        # exist (it's one of three abstract methods), so this can't be
        # left unimplemented even though nothing in this module awaits it.
        return self._get_query_embedding(query)

    async def _aget_text_embedding(self, text: str) -> List[float]:
        return self._get_text_embedding(text)


@dataclass
class LlamaIndexHit:
    """One retrieved node, trimmed to just what the eval script scores
    against -- same three identifying fields as
    `app.chatbot.retrieval.RetrievedChunk`, but this module deliberately
    does not import that dataclass (keeps this module fully standalone,
    not dependent on the implementation it's being compared against).
    """

    chunk_id: int
    source_type: str
    source_entity_id: int


def build_index(
    session: Session, source_types: list[str] | None = None,
    embedding_model: str = DEFAULT_CHUNK_EMBEDDING_MODEL,
) -> VectorStoreIndex:
    """Builds a fresh, in-memory LlamaIndex `VectorStoreIndex` over the
    current `DocumentChunk` rows (LlamaIndex's default `SimpleVectorStore`
    -- no pgvector, no persistence, rebuilt from scratch on every call).

    Args:
        session: an active SQLAlchemy session.
        source_types: if given, only chunks whose `source_type` is in this
            list are indexed (e.g. the eval script's chunk-answerable
            categories) -- same filtering shape as `retrieve_chunks`'s
            `tags_filter`, applied once up front instead of per query.
        embedding_model: which Ollama model embeds both the indexed chunks
            and (via the retriever built from this index) later queries --
            must match for the vectors to be comparable, same constraint
            `retrieve_chunks` has today.

    Returns:
        VectorStoreIndex: ready for `.as_retriever(similarity_top_k=...)`.
    """
    stmt = select(DocumentChunk)
    if source_types:
        stmt = stmt.where(DocumentChunk.source_type.in_(source_types))
    chunks = session.execute(stmt).scalars().all()

    nodes = [
        TextNode(
            text=chunk.text, id_=str(chunk.id),
            metadata={
                "chunk_id": chunk.id, "source_type": chunk.source_type,
                "source_entity_id": chunk.source_entity_id,
            },
            # Without this, `embed_nodes` embeds `get_content(metadata_mode=EMBED)`,
            # not raw `text` -- by default that's the metadata dict rendered as
            # "chunk_id: 49\nsource_type: skill\n...\n\n<text>" prepended ahead of
            # the actual chunk text. Confirmed live (2026-11-30): this silently
            # degraded retrieval badly (a "skill" query returned zero skill chunks
            # in the top 5) by polluting every indexed vector with raw id numbers
            # while queries embed cleanly with no such prefix -- a systematic
            # train/query mismatch, not a fair comparison. These three fields are
            # still on `metadata` (read back after retrieval, never used for
            # ranking) -- only excluded from what gets embedded.
            excluded_embed_metadata_keys=["chunk_id", "source_type", "source_entity_id"],
        )
        for chunk in chunks
    ]
    return VectorStoreIndex(nodes=nodes, embed_model=OllamaEmbedding(model_name=embedding_model))


def retrieve(index: VectorStoreIndex, query_text: str, top_k: int = 5) -> list[LlamaIndexHit]:
    """Nearest-first chunks for `query_text`, via the index's own retriever.

    Args:
        index: an index built by `build_index`.
        query_text: the question to retrieve for.
        top_k: how many hits to return.

    Returns:
        list[LlamaIndexHit]: nearest first.
    """
    nodes = index.as_retriever(similarity_top_k=top_k).retrieve(query_text)
    return [
        LlamaIndexHit(
            chunk_id=node.metadata["chunk_id"], source_type=node.metadata["source_type"],
            source_entity_id=node.metadata["source_entity_id"],
        )
        for node in nodes
    ]
