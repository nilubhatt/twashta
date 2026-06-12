"""Pinecone setup — index bootstrap for kb init.

Embedding upserts arrive with Phase 1's compilation; Phase 0's contract is
that the index exists and the configuration is validated. Pinecone stores
embeddings + ID-only metadata, never document text.
"""

from __future__ import annotations

import os

VOYAGE_3_LARGE_DIM = 1024


class VectorStoreError(Exception):
    pass


def namespaces_for(project: str) -> dict[str, str]:
    """The per-project namespace triad from the design's vector contract.
    Pinecone serverless creates namespaces implicitly on first upsert, so
    'provisioning' them is Phase 1's embed pipeline using these names — index
    bootstrap below does NOT cover the namespace contract by itself."""
    return {
        "wiki": f"wiki-{project}",
        "summaries": f"summaries-{project}",
        "raw": f"raw-{project}",
    }


def ensure_index() -> str:
    """Create the serverless index if missing; return its name. Idempotent."""
    api_key = os.environ.get("PINECONE_API_KEY", "")
    if not api_key:
        raise VectorStoreError("PINECONE_API_KEY is not set")
    try:
        from pinecone import Pinecone, ServerlessSpec
    except ImportError:
        raise VectorStoreError(
            "pinecone client not installed — `pip install 'twashta[retrieval]'`"
        ) from None

    from .environ import pinecone_index
    name = pinecone_index()
    pc = Pinecone(api_key=api_key)
    existing = {idx["name"] for idx in pc.list_indexes()}
    if name not in existing:
        pc.create_index(
            name=name,
            dimension=VOYAGE_3_LARGE_DIM,
            metric="dotproduct",  # required for sparse-dense hybrid queries
            spec=ServerlessSpec(
                cloud="aws",
                region=os.environ.get("AWS_REGION", "us-east-1"),
            ),
        )
    return name
