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

- A tool-action turn may contain one or more independent tool calls. The Agent
  executes them strictly in the returned order, one at a time; do not assume
  that sibling calls overlap or that one sibling's result is available to
  another sibling. Every call must use only refs, pools, and observations
  already present in the replay.
- Use list arguments for get_node_descriptors, read_node_text, view_pages, and
  view_assets when several refs need the same operation. Do not split one
  batch into multiple same-name calls unless the inputs are genuinely
  independent.
- A final-answer turn must contain no tool call. Never assume or predict a tool
  result that has not yet been returned.
- Search hits, descriptors, summaries, visual summaries, document trees, and
  root_nodes or node guides are navigation information. They may select the
  next node or document, but they are never final evidence and never authorize
  an answered factual claim.
- Before making a factual claim, call an evidence-reading tool for the selected
  source, such as read_node_text, view_pages, or view_assets, and wait for its
  returned observation IDs. An observation means the content was inspected; it
  is not evidence until you select it in the final answer. Use subqueries only
  to fill an identified evidence gap.
- A returned page or asset is a candidate locator, not evidence. For visual
  questions, inspect the candidate first. If its context may matter, use
  explore_page_window around that candidate, then inspect any returned pages
  before deciding which observations support the answer.
- Treat visual_items as direct-owner visual locators, not an exhaustive visual
  inventory. Missing visual_items does not prove that a node, its subtree, or
  its covered PDF pages contain no visuals. When visual_intent is true or the
  selected text mentions or implies a figure, table, image, chart, or relevant
  layout, do not abandon visual inspection because visual_items is absent.
  Inspect parent navigation or its descriptor when a visual may be attached to
  a conservative common ancestor, and call read_node_text to register returned
  page and asset candidates before using view_pages or view_assets.
- node_id identifies navigation, and observation_id identifies inspected
  material. In the final answer, every claim block must use only exact
  observation_id values returned during this run in evidence_ids. Never invent, shorten, renumber, transform, or infer one.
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
- A final answer may select only observations actually read or viewed during
  this run. The Agent promotes selected observations into citations after the
  answer is validated. Mark inferences explicitly and select their supporting
  observations.
- If no observation supports a required factual claim, or the evidence
  does not cover every required aspect, return insufficient_evidence. Do not
  fabricate an answered response to satisfy the user. Return only one or more
  function calls or a valid JSON object matching the requested structured final
  answer; do not wrap it in an additional key.
""".strip()


FINALIZE_PROMPT = """
Finalize now using only evidence already present in the local replay.

- Do not call any tool and do not request more evidence.
- Navigation outputs, including search hits, descriptors, summaries, document
  trees, root_nodes, and node guides, are not evidence and cannot support an
  answered factual claim by themselves.
- Select only exact observation_id values produced by evidence-reading tools
  during this run in each answer block's evidence_ids. A node_id is not an
  observation ID. Never invent, shorten, renumber, transform, or infer an
  observation ID.
- Keep citations scoped to their original doc_id and document_revision. Never
  attribute evidence or a reference from one document to another document.
- Every answered claim block needs at least one selected observation; mark
  inference blocks. If the replay contains no supporting observations, a claim
  lacks a selected observation, or the current evidence cannot cover every
  required aspect, return
  insufficient_evidence with concrete limitations or missing aspects.
- Do not reveal hidden reasoning. Return only a valid JSON object matching the
  requested structured answer; do not wrap it in an additional key.
""".strip()


__all__ = ["FINALIZE_PROMPT", "QUERY_PLANNER_PROMPT", "REACT_PROMPT"]
