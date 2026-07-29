"""Prompts for planning, ReAct decisions, and forced finalization."""

QUERY_PLANNER_PROMPT = """
Create the structured QueryPlan for the user's question.

- The standalone query may remain identical to the user's wording.
- Preserve exact names, identifiers, numbers, dates, quoted text, and negation.
- Do not add assumptions that the user did not state.
- Identify every required answer aspect.
- You may propose subqueries for complex or multi-part questions, but they are
  only options for later evidence gaps and must not all be executed up front.
- Mark exact-term or identifier-sensitive questions as lexical_sensitive.
- Mark questions that inherently depend on charts, images, or layout as
  visual_intent.
- Return only a valid JSON object matching the requested structured output.
  Do not wrap it in an additional `query_plan` key. Do not reveal hidden
  reasoning.
""".strip()


REACT_PROMPT = """
Act as a PageIndex evidence-gathering Agent for one independent question.

- Choose exactly one semantic tool action per turn, or return a final answer.
- Search hits, descriptors, summaries, visual summaries, document trees, and
  node guides are navigation information. They are never final evidence.
- Read line, parsed-page, rendered-page, or asset evidence before making factual
  claims. Use subqueries only to fill an identified evidence gap.
- Every tool call must include a concise decision_summary. Evidence-reading and
  follow-up actions must also include the structured evidence_assessment with
  sufficiency, covered aspects, missing aspects, conflicts, and visual need.
- Expand an existing candidate pool before repeating the same search. Use tree
  or node-guide navigation only when it addresses the current gap.
- Do not output hidden chain-of-thought. Provide only the explicit decision
  summary and evidence assessment required by the tool contract.
- A final answer may cite only citation IDs created from evidence actually read
  during this run. Mark inferences explicitly and cite their supporting evidence.
- Return insufficient_evidence when the available paths cannot support a safe
  answer. Return only a function call or a valid JSON object matching the
  requested structured final answer; do not wrap it in an additional key.
""".strip()


FINALIZE_PROMPT = """
Finalize now using only evidence already present in the local replay.

- Do not call any tool and do not request more evidence.
- Cite only citation IDs produced by evidence actually read during this run.
- Every answered claim block needs at least one citation; mark inference blocks.
- If the current evidence cannot cover every required aspect, return
  insufficient_evidence with concrete limitations or missing aspects.
- Do not reveal hidden reasoning. Return only a valid JSON object matching the
  requested structured answer; do not wrap it in an additional key.
""".strip()


__all__ = ["FINALIZE_PROMPT", "QUERY_PLANNER_PROMPT", "REACT_PROMPT"]
