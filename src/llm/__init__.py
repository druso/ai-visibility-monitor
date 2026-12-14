"""LLM analyses, pure: read and validate an analysis folder (analyses/<name>/: analysis.yaml, prompt.md,
schema.json), fill its templates per item, check a reply (schema, quotes), flatten it for storage, and build the SQL
conditions of its trigger and stopper. No database connection: tasks/analyse.py runs them on the queue
(docs/llm_analysis.md)."""
