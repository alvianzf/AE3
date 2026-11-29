import unittest
from unittest.mock import MagicMock, patch

from app.ingestion import pipeline


class IngestPgvectorMirrorTests(unittest.TestCase):
    """Found live, 2026-11-30: app/ingestion/pipeline.py's ingest() (the
    only caller is app/cli.py's cmd_ingest) wrote to Neo4j but never
    mirrored into chunk_embeddings the way app/main.py's _run_ingest()
    (the web-upload path) does — a document ingested via the CLI landed
    in the knowledge graph (visible to Deep Research) but stayed
    permanently invisible to General Lookup, which only ever queries
    chunk_embeddings, with no error or indication anything was missing."""

    def _common_mocks(self):
        patches = {
            "store.content_hash": patch("app.ingestion.pipeline.store.content_hash", return_value="hash1"),
            "store.find_by_hash": patch("app.ingestion.pipeline.store.find_by_hash", return_value=None),
            "store.facets": patch("app.ingestion.pipeline.store.facets",
                                  return_value={"topics": [], "folders": []}),
            "store.chunk_pages": patch("app.ingestion.pipeline.store.chunk_pages",
                                       return_value=[{"text": "chunk one text", "page_start": 1, "page_end": 1}]),
            "get_client": patch("app.ingestion.pipeline.get_client"),
            "ingest_document": patch("app.ingestion.pipeline.store.ingest_document", return_value={
                "id": "doc1", "title": "Test Doc", "grade": 6, "folder_path": "", "topics": [],
            }),
            "save_chunk_embeddings": patch("app.ingestion.pipeline.pgvector_store.save_chunk_embeddings"),
        }
        started = {name: p.start() for name, p in patches.items()}
        for p in patches.values():
            self.addCleanup(p.stop)
        return started

    def test_ingest_mirrors_into_pgvector_after_neo4j_write(self):
        mocks = self._common_mocks()
        fake_client = MagicMock()
        fake_client.embed.return_value = [[0.1, 0.2, 0.3]]
        fake_client.chat_json.return_value = (
            {"title": "Test Doc", "summary": "s", "topics": [], "suggested_grade": 6,
             "author": "", "published": "", "reference": "", "suggested_folder": "",
             "entities": [], "relationships": []},
            {"input_tokens": 1, "output_tokens": 1},
        )
        mocks["get_client"].return_value = fake_client

        result = pipeline.ingest(text="Some clinical text.", filename="doc.pdf", kind="pdf", origin="cli")

        self.assertEqual(result["id"], "doc1")
        mocks["save_chunk_embeddings"].assert_called_once()
        call_kwargs = mocks["save_chunk_embeddings"].call_args.kwargs
        self.assertEqual(call_kwargs["document_id"], "doc1")
        self.assertEqual(call_kwargs["document_title"], "Test Doc")
        self.assertEqual(len(call_kwargs["chunks"]), 1)
        self.assertEqual(call_kwargs["chunks"][0]["id"], "doc1:0")
        self.assertEqual(call_kwargs["chunks"][0]["embedding"], [0.1, 0.2, 0.3])

    def test_pgvector_mirror_failure_does_not_fail_the_ingest(self):
        mocks = self._common_mocks()
        fake_client = MagicMock()
        fake_client.embed.return_value = [[0.1, 0.2, 0.3]]
        fake_client.chat_json.return_value = (
            {"title": "Test Doc", "summary": "s", "topics": [], "suggested_grade": 6,
             "author": "", "published": "", "reference": "", "suggested_folder": "",
             "entities": [], "relationships": []},
            {"input_tokens": 1, "output_tokens": 1},
        )
        mocks["get_client"].return_value = fake_client
        mocks["save_chunk_embeddings"].side_effect = RuntimeError("pgvector down")

        result = pipeline.ingest(text="Some clinical text.", filename="doc.pdf", kind="pdf", origin="cli")

        # The Neo4j write already succeeded — a pgvector mirror failure
        # must not raise back into the caller.
        self.assertEqual(result["id"], "doc1")


if __name__ == "__main__":
    unittest.main()
