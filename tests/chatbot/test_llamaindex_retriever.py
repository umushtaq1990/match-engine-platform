"""Unit tests for app.chatbot.eval.llamaindex_retriever's OllamaEmbedding --
mocks app.extraction.ollama_client.embed/embed_batch so these run with no
live Postgres/Ollama needed, consistent with this module's purpose: it's
an eval-only, decoupled comparison tool, not production code that needs a
real-DB fixture (see tests/chatbot/conftest.py's chatbot_db_session, used
elsewhere in this directory, which build_index/retrieve would need -- those
two functions are integration-shaped and are instead exercised by a live
container run, not here; see docs/architecture/application-services/
rag-chatbot.md's "LlamaIndex retrieval comparison" section).
"""
import asyncio

from app.chatbot.eval.llamaindex_retriever import OllamaEmbedding


def test_get_query_embedding_calls_embed_with_the_model_name(monkeypatch):
    calls = []

    def fake_embed(model, text):
        calls.append((model, text))
        return [0.1, 0.2, 0.3]

    monkeypatch.setattr("app.chatbot.eval.llamaindex_retriever.embed", fake_embed)
    embedding = OllamaEmbedding(model_name="all-minilm")

    result = embedding._get_query_embedding("hello world")

    assert result == [0.1, 0.2, 0.3]
    assert calls == [("all-minilm", "hello world")]


def test_get_text_embedding_calls_embed(monkeypatch):
    monkeypatch.setattr(
        "app.chatbot.eval.llamaindex_retriever.embed", lambda model, text: [float(len(text))],
    )
    embedding = OllamaEmbedding(model_name="all-minilm")

    assert embedding._get_text_embedding("abcde") == [5.0]


def test_get_text_embeddings_calls_embed_batch_once_not_a_loop(monkeypatch):
    calls = []

    def fake_embed_batch(model, texts):
        calls.append((model, list(texts)))
        return [[float(len(t))] for t in texts]

    def fake_embed(model, text):
        raise AssertionError("embed() should not be called when a batch method exists")

    monkeypatch.setattr("app.chatbot.eval.llamaindex_retriever.embed_batch", fake_embed_batch)
    monkeypatch.setattr("app.chatbot.eval.llamaindex_retriever.embed", fake_embed)
    embedding = OllamaEmbedding(model_name="all-minilm")

    result = embedding._get_text_embeddings(["a", "bb", "ccc"])

    assert result == [[1.0], [2.0], [3.0]]
    assert calls == [("all-minilm", ["a", "bb", "ccc"])]


def test_async_query_embedding_matches_the_sync_result(monkeypatch):
    monkeypatch.setattr(
        "app.chatbot.eval.llamaindex_retriever.embed", lambda model, text: [9.0],
    )
    embedding = OllamaEmbedding(model_name="all-minilm")

    result = asyncio.run(embedding._aget_query_embedding("anything"))

    assert result == [9.0]


def test_async_text_embedding_matches_the_sync_result(monkeypatch):
    monkeypatch.setattr(
        "app.chatbot.eval.llamaindex_retriever.embed", lambda model, text: [7.0],
    )
    embedding = OllamaEmbedding(model_name="all-minilm")

    result = asyncio.run(embedding._aget_text_embedding("anything"))

    assert result == [7.0]
