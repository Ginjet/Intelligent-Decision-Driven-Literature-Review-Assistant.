"""Offline Ragas evaluation for the PageIndex Agent.

The ``evaluation`` package is an on-demand CLI that drives the existing Agent
Gateway over HTTP, reads completed Attempt checkpoints for real Observations,
and scores them with Ragas 0.4.3. It is intentionally NOT part of the
production ``pageindex_agent`` / ``index_tree`` import graph; production
modules never import it, and Ragas is only imported lazily by
``evaluation.scorer`` and ``evaluation.evaluator_provider``.
"""

from __future__ import annotations

__all__ = []
