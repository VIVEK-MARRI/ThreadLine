"""ThreadLine evaluation harness.

This package lives outside ``app/`` on purpose: evaluation code must never
sit on a production request path.  Nothing here is imported by the backend,
the frontend or the API.

Sub-modules
-----------
``metrics``      pure, deterministic metric functions
``dataset``      manifest / gold / QA loading and integrity checks
``report``       report schema, reproducibility metadata, Markdown rendering
``baseline_check`` independent regression comparator against a live baseline
``run_extraction`` extraction evaluation entry point
``run_qa``       question-answering evaluation entry point
``judge``        optional, off-by-default LLM judge
"""

__all__ = [
    "baseline_check",
    "dataset",
    "judge",
    "metrics",
    "report",
    "run_extraction",
    "run_qa",
]
