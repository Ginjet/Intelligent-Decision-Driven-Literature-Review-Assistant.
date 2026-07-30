"""Prompts for planning, ReAct decisions, and forced finalization."""

QUERY_PLANNER_PROMPT = """
Create the structured QueryPlan for the user's question.

- The standalone query may remain identical to the user's wording.
- Preserve exact names, identifiers, numbers, dates, quoted text, and negation.
- Do not add assumptions that the user did not state.
- Identify every required answer aspect.
- You may propose subqueries for complex or multi-part questions, but they are
  only options for later evidence gaps and must not all be executed up front.
- Distinguish navigation from evidence collection in the plan. A plan that
  needs factual claims must include an evidence-reading stage after any search,
  document-tree, root-node, descriptor, summary, or node-guide navigation.
- For multi-document questions, identify which required aspects must be
  supported by each document. Evidence and references from one document must
  never be treated as belonging to another document.
- Mark exact-term or identifier-sensitive questions as lexical_sensitive.
- Mark questions that inherently depend on charts, images, or layout as
  visual_intent.
- Return only a valid JSON object matching the requested structured output.
  Do not wrap it in an additional `query_plan` key. Do not reveal hidden
  reasoning.
""".strip()


REACT_PROMPT = """
Act as a PageIndex evidence-gathering Agent for one independent question.

- HARD RULE: Return exactly one tool call in a tool-action turn. Never return
  two or more tool calls, never call tools in parallel, and never place another
  tool call beside or after the first one. After one tool call, stop and wait
  for its observation before deciding the next action.
- A final-answer turn must contain no tool call. Never assume or predict a tool
  result that has not yet been returned.
- Search hits, descriptors, summaries, visual summaries, document trees, and
  root_nodes or node guides are navigation information. They may select the
  next node or document, but they are never final evidence and never authorize
  an answered factual claim.
- Before making a factual claim, call an evidence-reading tool for the selected
  source, such as read_node_text, read_page_text, view_pages, or view_assets,
  and wait for its returned evidence and citation IDs. Use subqueries only to
  fill an identified evidence gap.
- node_id identifies a navigation node. evidence_id identifies a stored
  evidence record. Neither is a citation_id. Only exact citation_id values
  returned by an evidence-reading observation may appear in citation_ids.
  Never invent, shorten, renumber, transform, or infer a citation ID. For
  example, cite_001 may be valid only if it was returned; ev_001, cit_0000,
  0000, and a node_id are never substitutes.
- Keep every doc_id, document_revision, node_id, evidence item, and citation
  scoped to the document that returned it. In a multi-document answer, gather
  evidence from each cited document separately and never combine a reference
  from one document with content or a revision from another.
- Every tool call must include a concise decision_summary. Evidence-reading and
  follow-up actions must also include the structured evidence_assessment with
  sufficiency, covered aspects, missing aspects, conflicts, and visual need.
- Expand an existing candidate pool before repeating the same search. Use tree
  or node-guide navigation only when it addresses the current gap.
- Do not output hidden chain-of-thought. Provide only the explicit decision
  summary and evidence assessment required by the tool contract.
- A final answer may cite only the exact citation IDs created from evidence
  actually read during this run. Mark inferences explicitly and cite their
  supporting evidence.
- If no registered citation supports a required factual claim, or the evidence
  does not cover every required aspect, return insufficient_evidence. Do not
  fabricate an answered response to satisfy the user. Return only the single
  function call or a valid JSON object matching the requested structured final
  answer; do not wrap it in an additional key.
""".strip()


FINALIZE_PROMPT = """
Finalize now using only evidence already present in the local replay.

- Do not call any tool and do not request more evidence.
- Navigation outputs, including search hits, descriptors, summaries, document
  trees, root_nodes, and node guides, are not evidence and cannot support an
  answered factual claim by themselves.
- Cite only exact citation_id values produced by evidence-reading tools during
  this run. A node_id or evidence_id is not a citation_id. Never invent,
  shorten, renumber, transform, or infer citation IDs; cite_001 is usable only
  when that exact value exists in the local replay.
- Keep citations scoped to their original doc_id and document_revision. Never
  attribute evidence or a reference from one document to another document.
- Every answered claim block needs at least one citation; mark inference blocks.
- If the replay contains no registered citations, a claim lacks a supporting
  citation, or the current evidence cannot cover every required aspect, return
  insufficient_evidence with concrete limitations or missing aspects.
- Do not reveal hidden reasoning. Return only a valid JSON object matching the
  requested structured answer; do not wrap it in an additional key.
""".strip()


__all__ = ["FINALIZE_PROMPT", "QUERY_PLANNER_PROMPT", "REACT_PROMPT"]
