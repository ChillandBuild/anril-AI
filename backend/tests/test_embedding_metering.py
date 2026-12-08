"""Embedding calls are metered into tenant_token_usage under "embed_" purposes,
from the provider's own token count (shapes live-probed 2026-12-08):
- Gemini batchEmbedContents: {"embeddings": [...], "usageMetadata": {"promptTokenCount": 18, ...}}
- Jina /v1/embeddings: {"data": [...], "usage": {"total_tokens": 17}}
One HTTP request = one call. A failed request records nothing."""
import asyncio
import sys
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.companion import memory_embed
from app.services import embeddings

# conftest swaps memory_embed.embed for a fake in every test; these tests are about the real one.
_REAL_EMBED = memory_embed.embed


def _jina_resp(n: int, dim: int, usage: dict | None = None, status: int = 200) -> MagicMock:
    body = {"data": [{"index": i, "embedding": [0.1] * dim, "object": "embedding"} for i in range(n)]}
    if usage is not None:
        body["usage"] = usage
    resp = MagicMock()
    resp.status_code = status
    resp.json.return_value = body
    resp.text = "err"
    return resp


class KnowledgeJinaMeteringTests(unittest.TestCase):
    def setUp(self):
        embeddings.clear_query_cache()
        self.key = patch.object(embeddings, "require_tenant_setting", return_value="k")
        self.key.start()

    def tearDown(self):
        self.key.stop()
        embeddings.clear_query_cache()

    def test_knowledge_jina_records_total_tokens(self):
        resp = _jina_resp(2, embeddings.EMBED_DIM, {"total_tokens": 17, "prompt_tokens": 17})
        with patch.object(embeddings, "_post_with_retry", AsyncMock(return_value=resp)), \
                patch.object(embeddings, "record_embedding_tokens") as rec:
            asyncio.run(embeddings.embed_texts(["a", "b"], tenant_id="t1"))
        rec.assert_called_once_with("t1", "embed_knowledge", "jina", "jina-embeddings-v3", 17)

    def test_http_error_records_nothing(self):
        resp = _jina_resp(0, embeddings.EMBED_DIM, status=500)
        with patch.object(embeddings, "_post_with_retry", AsyncMock(return_value=resp)), \
                patch.object(embeddings, "record_embedding_tokens") as rec:
            with self.assertRaises(embeddings.EmbeddingError):
                asyncio.run(embeddings.embed_texts(["a"], tenant_id="t1"))
        rec.assert_not_called()

    def test_missing_usage_records_call_with_zero_tokens(self):
        resp = _jina_resp(1, embeddings.EMBED_DIM, usage=None)
        with patch.object(embeddings, "_post_with_retry", AsyncMock(return_value=resp)), \
                patch.object(embeddings, "record_embedding_tokens") as rec:
            asyncio.run(embeddings.embed_texts(["a"], tenant_id="t1"))
        rec.assert_called_once_with("t1", "embed_knowledge", "jina", "jina-embeddings-v3", None)

    def test_query_cache_hit_records_nothing(self):
        resp = _jina_resp(1, embeddings.EMBED_DIM, {"total_tokens": 4})
        with patch.object(embeddings, "_post_with_retry", AsyncMock(return_value=resp)), \
                patch.object(embeddings, "record_embedding_tokens") as rec:
            asyncio.run(embeddings.embed_query("hello", tenant_id="t1"))
            asyncio.run(embeddings.embed_query("hello", tenant_id="t1"))
        self.assertEqual(rec.call_count, 1)


class CompanionMemoryMeteringTests(unittest.TestCase):
    def setUp(self):
        self.key = patch.object(memory_embed, "require_tenant_setting", return_value="k")
        self.key.start()

    def tearDown(self):
        self.key.stop()

    def test_companion_gemini_records_prompt_token_count(self):
        body = {"embeddings": [{"values": [0.1] * memory_embed.DIM}, {"values": [0.2] * memory_embed.DIM}],
                "usageMetadata": {"promptTokenCount": 18,
                                  "promptTokenDetails": [{"modality": "TEXT", "tokenCount": 18}]}}
        with patch.object(memory_embed, "_post", AsyncMock(return_value=body)), \
                patch.object(memory_embed, "record_embedding_tokens") as rec:
            out = asyncio.run(_REAL_EMBED(["a", "b"], "document", "t1", model="gemini"))
        self.assertEqual(len(out), 2)
        rec.assert_called_once_with("t1", "embed_companion", "gemini", "gemini-embedding-2", 18)

    def test_companion_jina_records_total_tokens(self):
        body = {"data": [{"index": 0, "embedding": [0.1] * memory_embed.DIM}], "usage": {"total_tokens": 9}}
        with patch.object(memory_embed, "_post", AsyncMock(return_value=body)), \
                patch.object(memory_embed, "record_embedding_tokens") as rec:
            asyncio.run(_REAL_EMBED(["a"], "query", "t1", model="jina"))
        rec.assert_called_once_with("t1", "embed_companion", "jina", "jina-embeddings-v5-text-small", 9)

    def test_companion_http_error_records_nothing(self):
        with patch.object(memory_embed, "_post", AsyncMock(side_effect=memory_embed.MemoryEmbedError("HTTP 500"))), \
                patch.object(memory_embed, "record_embedding_tokens") as rec:
            out = asyncio.run(_REAL_EMBED(["a"], "query", "t1", model="gemini"))
        self.assertEqual(out, [None])
        rec.assert_not_called()

    def test_companion_wrong_shape_still_records_billed_call(self):
        """A 200 is billed even when we then reject the vectors' shape."""
        body = {"embeddings": [{"values": [0.1] * 3}], "usageMetadata": {"promptTokenCount": 5}}
        with patch.object(memory_embed, "_post", AsyncMock(return_value=body)), \
                patch.object(memory_embed, "record_embedding_tokens") as rec:
            out = asyncio.run(_REAL_EMBED(["a"], "query", "t1", model="gemini"))
        self.assertEqual(out, [None])
        rec.assert_called_once_with("t1", "embed_companion", "gemini", "gemini-embedding-2", 5)

    def test_batches_record_once_per_request(self):
        n = memory_embed._BATCH + 1
        bodies = [
            {"embeddings": [{"values": [0.1] * memory_embed.DIM}] * memory_embed._BATCH, "usageMetadata": {"promptTokenCount": 100}},
            {"embeddings": [{"values": [0.1] * memory_embed.DIM}], "usageMetadata": {"promptTokenCount": 2}},
        ]
        with patch.object(memory_embed, "_post", AsyncMock(side_effect=bodies)), \
                patch.object(memory_embed, "record_embedding_tokens") as rec:
            asyncio.run(_REAL_EMBED(["x"] * n, "document", "t1", model="gemini"))
        self.assertEqual([c.args[4] for c in rec.call_args_list], [100, 2])


if __name__ == "__main__":
    unittest.main()
