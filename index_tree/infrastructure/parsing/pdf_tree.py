import asyncio
import copy
import inspect
import json
import math
import os
import random
import re
import time
from io import BytesIO

from ...config import load_settings
from ...flash import page_index_flash
from ...domain.tree import (
    add_preface_if_needed,
    convert_page_to_int,
    convert_physical_index_to_int,
    create_clean_structure_for_description,
    format_structure,
    post_processing,
    remove_fields,
    remove_structure_text,
    write_node_id,
)
from ..llm import (
    SummaryGenerationError,
    count_tokens,
    extract_json,
    generate_doc_description,
    generate_summaries_for_structure,
    get_json_content,
    llm_acompletion,
    llm_completion,
)
from .mineru_tree import build_mineru_tree
from .parse_checkpoint import ParseCheckpoint
from .pdf_backend import get_pdf_name, parse_pdf_pages
from .pdf_tree_support import JsonLogger, add_node_text
from .visuals import (
    attach_visual_evidence,
    clear_attachment_modes,
    enrich_tree_with_visual_evidence,
)


PDF_STRUCTURE_FIELD_ORDER = [
    "title",
    "node_id",
    "start_index",
    "end_index",
    "summary",
    "visual_summary",
    "visual_refs",
    "visual_ref_count",
    "visual_types",
    "visual_pages",
    "text",
    "nodes",
]

_MINERU_FLASH_CHECKPOINT_SCHEMA_VERSION = 1
_MINERU_FLASH_CHECKPOINT_STATES = {
    "tree_ready",
    "incomplete",
    "summaries_complete",
}


def _validate_mineru_flash_checkpoint(result):
    if result.get("schema_version") != _MINERU_FLASH_CHECKPOINT_SCHEMA_VERSION:
        raise ValueError("unsupported MinerU Flash checkpoint schema")
    status = result.get("enrichment_status")
    if result.get("status") != status:
        raise ValueError("inconsistent MinerU Flash checkpoint state")
    if status not in _MINERU_FLASH_CHECKPOINT_STATES:
        raise ValueError("invalid MinerU Flash checkpoint state")

    required_types = {
        "structure": list,
        "page_list": list,
        "pages": list,
        "parser_info": dict,
        "visual_index": list,
        "parsed_blocks": list,
        "parsed_assets": list,
        "failed_summary_node_ids": list,
    }
    for field, expected_type in required_types.items():
        if not isinstance(result.get(field), expected_type):
            raise ValueError(f"invalid MinerU Flash checkpoint field: {field}")
    if any(
        not isinstance(page, list)
        or len(page) != 2
        or not isinstance(page[0], str)
        or isinstance(page[1], bool)
        or not isinstance(page[1], int)
        or page[1] < 0
        for page in result["page_list"]
    ):
        raise ValueError("invalid MinerU Flash checkpoint page projection")
    if any(not isinstance(page, dict) for page in result["pages"]):
        raise ValueError("invalid MinerU Flash checkpoint pages")
    page_count = len(result["page_list"])
    if page_count < 1 or len(result["pages"]) != page_count:
        raise ValueError("checkpoint page projections have inconsistent counts")
    for expected_page, (page, page_projection) in enumerate(
        zip(result["pages"], result["page_list"]),
        start=1,
    ):
        if (
            page.get("page") != expected_page
            or not isinstance(page.get("content"), str)
            or page["content"] != page_projection[0]
        ):
            raise ValueError("checkpoint contains an invalid public page projection")
    for field in ("visual_index", "parsed_blocks", "parsed_assets"):
        if any(not isinstance(item, dict) for item in result[field]):
            raise ValueError(f"invalid MinerU Flash checkpoint field: {field}")

    node_ids = set()
    summarized_node_ids = set()

    def validate_nodes(nodes):
        for node in nodes:
            if not isinstance(node, dict):
                raise ValueError("checkpoint tree nodes must be objects")
            node_id = node.get("node_id")
            if (
                not isinstance(node_id, str)
                or len(node_id) != 4
                or not node_id.isdigit()
                or node_id in node_ids
            ):
                raise ValueError("checkpoint tree contains an invalid node_id")
            node_ids.add(node_id)
            if not isinstance(node.get("title"), str) or not node["title"].strip():
                raise ValueError("checkpoint tree contains an invalid title")
            if not isinstance(node.get("text"), str):
                raise ValueError("checkpoint tree contains invalid direct text")
            for page_field in ("start_index", "end_index"):
                page_value = node.get(page_field)
                if (
                    isinstance(page_value, bool)
                    or not isinstance(page_value, int)
                    or page_value < 1
                    or page_value > page_count
                ):
                    raise ValueError(
                        f"checkpoint tree contains an invalid {page_field}"
                    )
            if node["start_index"] > node["end_index"]:
                raise ValueError("checkpoint tree contains an inverted page range")
            summary = node.get("summary")
            if summary is not None and (
                not isinstance(summary, str) or not summary.strip()
            ):
                raise ValueError("checkpoint tree contains an invalid summary")
            if summary is not None:
                summarized_node_ids.add(node_id)
            children = node.get("nodes", [])
            if not isinstance(children, list):
                raise ValueError("checkpoint tree children must be a list")
            validate_nodes(children)

    validate_nodes(result["structure"])
    if not node_ids:
        raise ValueError("checkpoint tree must contain at least one node")

    parser_info = result["parser_info"]
    if parser_info.get("parser") != "mineru":
        raise ValueError("checkpoint parser must be MinerU")
    if parser_info.get("tree_builder") != "mineru_flash_hierarchy":
        raise ValueError("checkpoint tree builder must be MinerU Flash")
    if not isinstance(parser_info.get("node_direct_blocks"), dict):
        raise ValueError("checkpoint node_direct_blocks must be an object")
    if not isinstance(parser_info.get("visual_owner_node_ids"), dict):
        raise ValueError("checkpoint visual_owner_node_ids must be an object")
    node_direct_blocks = parser_info["node_direct_blocks"]
    if set(node_direct_blocks) != node_ids or any(
        not isinstance(block_ids, list)
        or any(not isinstance(block_id, str) for block_id in block_ids)
        for block_ids in node_direct_blocks.values()
    ):
        raise ValueError("checkpoint node_direct_blocks does not match the tree")
    visual_owner_node_ids = parser_info["visual_owner_node_ids"]
    if any(
        not isinstance(visual_id, str)
        or not isinstance(node_id, str)
        or node_id not in node_ids
        for visual_id, node_id in visual_owner_node_ids.items()
    ):
        raise ValueError("checkpoint visual ownership does not match the tree")
    if any(
        not isinstance(node_id, str) or node_id not in node_ids
        for node_id in result["failed_summary_node_ids"]
    ):
        raise ValueError("checkpoint failed summary IDs do not match the tree")
    failed_summary_node_ids = set(result["failed_summary_node_ids"])
    if len(failed_summary_node_ids) != len(result["failed_summary_node_ids"]):
        raise ValueError("checkpoint failed summary IDs must be unique")
    if (
        parser_info.get("enrichment_status") != status
        or parser_info.get("failed_summary_node_ids")
        != result["failed_summary_node_ids"]
    ):
        raise ValueError("checkpoint parser enrichment state is inconsistent")

    doc_description = result.get("doc_description")
    if doc_description is not None and (
        not isinstance(doc_description, str) or not doc_description.strip()
    ):
        raise ValueError("checkpoint doc_description must be text or null")
    if status == "tree_ready" and (
        summarized_node_ids or failed_summary_node_ids or doc_description is not None
    ):
        raise ValueError("tree-ready checkpoint contains enrichment output")
    if status == "incomplete" and (
        not failed_summary_node_ids
        or summarized_node_ids != node_ids - failed_summary_node_ids
        or doc_description is not None
    ):
        raise ValueError("incomplete checkpoint has inconsistent enrichment output")
    if status == "summaries_complete" and (
        failed_summary_node_ids or summarized_node_ids != node_ids
    ):
        raise ValueError("summary-complete checkpoint is missing summaries")


def _load_mineru_flash_checkpoint(checkpoint, assets_target):
    result = checkpoint.load()
    if result is None:
        return None
    try:
        _validate_mineru_flash_checkpoint(result)
    except (TypeError, ValueError) as exc:
        checkpoint.quarantine(f"{type(exc).__name__}: {exc}")
        return None

    if assets_target is not None:
        result = checkpoint.load(assets_target)
        if result is None:
            return None
        try:
            _validate_mineru_flash_checkpoint(result)
        except (TypeError, ValueError) as exc:
            checkpoint.quarantine(f"{type(exc).__name__}: {exc}")
            return None
    return result


def _save_mineru_flash_checkpoint(
    checkpoint,
    *,
    enrichment_status,
    failed_summary_node_ids,
    structure,
    page_list,
    pages,
    parser_info,
    visual_index,
    parsed_blocks,
    parsed_assets,
    doc_description,
    assets_source,
):
    if checkpoint is None:
        return
    parser_info["enrichment_status"] = enrichment_status
    parser_info["failed_summary_node_ids"] = list(failed_summary_node_ids)
    checkpoint.save(
        {
            "schema_version": _MINERU_FLASH_CHECKPOINT_SCHEMA_VERSION,
            "status": enrichment_status,
            "enrichment_status": enrichment_status,
            "failed_summary_node_ids": list(failed_summary_node_ids),
            "structure": structure,
            "page_list": page_list,
            "pages": pages,
            "parser_info": parser_info,
            "visual_index": visual_index,
            "parsed_blocks": parsed_blocks,
            "parsed_assets": parsed_assets,
            "doc_description": doc_description,
        },
        assets_source,
    )


################### check title in page #########################################################
async def check_title_appearance(item, page_list, start_index=1, model=None):
    title=item['title']
    if 'physical_index' not in item or item['physical_index'] is None:
        return {'list_index': item.get('list_index'), 'answer': 'no', 'title':title, 'page_number': None}


    page_number = item['physical_index']
    page_text = page_list[page_number-start_index][0]


    prompt = f"""
    Your job is to check if the given section appears or starts in the given page_text.

    Note: do fuzzy matching, ignore any space inconsistency in the page_text.

    The given section title is {title}.
    The given page_text is {page_text}.

    Reply format:
    {{

        "thinking": <why do you think the section appears or starts in the page_text>
        "answer": "yes or no" (yes if the section appears or starts in the page_text, no otherwise)
    }}
    Directly return the final JSON structure. Do not output anything else."""

    response = await llm_acompletion(model=model, prompt=prompt)
    response = extract_json(response)
    if 'answer' in response:
        answer = response['answer']
    else:
        answer = 'no'
    return {'list_index': item['list_index'], 'answer': answer, 'title': title, 'page_number': page_number}


async def check_title_appearance_in_start(title, page_text, model=None, logger=None):
    prompt = f"""
    You will be given the current section title and the current page_text.
    Your job is to check if the current section starts in the beginning of the given page_text.
    If there are other contents before the current section title, then the current section does not start in the beginning of the given page_text.
    If the current section title is the first content in the given page_text, then the current section starts in the beginning of the given page_text.

    Note: do fuzzy matching, ignore any space inconsistency in the page_text.

    The given section title is {title}.
    The given page_text is {page_text}.

    reply format:
    {{
        "thinking": <why do you think the section appears or starts in the page_text>
        "start_begin": "yes or no" (yes if the section starts in the beginning of the page_text, no otherwise)
    }}
    Directly return the final JSON structure. Do not output anything else."""

    response = await llm_acompletion(model=model, prompt=prompt)
    response = extract_json(response)
    if logger:
        logger.info(f"Response: {response}")
    return response.get("start_begin", "no")


async def check_title_appearance_in_start_concurrent(structure, page_list, model=None, logger=None):
    if logger:
        logger.info("Checking title appearance in start concurrently")

    # skip items without physical_index
    for item in structure:
        if item.get('physical_index') is None:
            item['appear_start'] = 'no'

    # only for items with valid physical_index
    tasks = []
    valid_items = []
    for item in structure:
        if item.get('physical_index') is not None:
            page_text = page_list[item['physical_index'] - 1][0]
            tasks.append(check_title_appearance_in_start(item['title'], page_text, model=model, logger=logger))
            valid_items.append(item)

    results = await asyncio.gather(*tasks, return_exceptions=True)
    for item, result in zip(valid_items, results):
        if isinstance(result, Exception):
            if logger:
                logger.error(f"Error checking start for {item['title']}: {result}")
            item['appear_start'] = 'no'
        else:
            item['appear_start'] = result

    return structure


def toc_detector_single_page(content, model=None):
    prompt = f"""
    Your job is to detect if there is a table of content provided in the given text.

    Given text: {content}

    return the following JSON format:
    {{
        "thinking": <why do you think there is a table of content in the given text>
        "toc_detected": "<yes or no>",
    }}

    Directly return the final JSON structure. Do not output anything else.
    Please note: abstract,summary, notation list, figure list, table list, etc. are not table of contents."""

    response = llm_completion(model=model, prompt=prompt)
    json_content = extract_json(response)
    return json_content.get('toc_detected', 'no')


def check_if_toc_extraction_is_complete(content, toc, model=None):
    prompt = """
    You are given a partial document  and a  table of contents.
    Your job is to check if the  table of contents is complete, which it contains all the main sections in the partial document.

    Reply format:
    {
        "thinking": <why do you think the table of contents is complete or not>
        "completed": "yes" or "no"
    }
    Directly return the final JSON structure. Do not output anything else."""

    prompt = prompt + '\n Document:\n' + content + '\n Table of contents:\n' + toc
    response = llm_completion(model=model, prompt=prompt)
    json_content = extract_json(response)
    return json_content.get('completed', 'no')


def check_if_toc_transformation_is_complete(content, toc, model=None):
    prompt = """
    You are given a raw table of contents and a  table of contents.
    Your job is to check if the  table of contents is complete.

    Reply format:
    {
        "thinking": <why do you think the cleaned table of contents is complete or not>
        "completed": "yes" or "no"
    }
    Directly return the final JSON structure. Do not output anything else."""

    prompt = prompt + '\n Raw Table of contents:\n' + content + '\n Cleaned Table of contents:\n' + toc
    response = llm_completion(model=model, prompt=prompt)
    json_content = extract_json(response)
    return json_content.get('completed', 'no')

def extract_toc_content(content, model=None):
    prompt = f"""
    Your job is to extract the full table of contents from the given text, replace ... with :

    Given text: {content}

    Directly return the full table of contents content. Do not output anything else."""

    response, finish_reason = llm_completion(model=model, prompt=prompt, return_finish_reason=True)

    if_complete = check_if_toc_transformation_is_complete(content, response, model)
    if if_complete == "yes" and finish_reason == "finished":
        return response

    chat_history = [
        {"role": "user", "content": prompt},
        {"role": "assistant", "content": response},
    ]
    continue_prompt = "please continue the generation of table of contents, directly output the remaining part of the structure"

    max_attempts = 5
    for attempt in range(max_attempts):
        new_response, finish_reason = llm_completion(model=model, prompt=continue_prompt, chat_history=chat_history, return_finish_reason=True)
        response = response + new_response
        chat_history.append({"role": "user", "content": continue_prompt})
        chat_history.append({"role": "assistant", "content": new_response})
        if_complete = check_if_toc_transformation_is_complete(content, response, model)
        if if_complete == "yes" and finish_reason == "finished":
            break
    else:
        raise Exception('Failed to complete table of contents extraction after maximum retries')

    return response

def detect_page_index(toc_content, model=None):
    print('start detect_page_index')
    prompt = f"""
    You will be given a table of contents.

    Your job is to detect if there are page numbers/indices given within the table of contents.

    Given text: {toc_content}

    Reply format:
    {{
        "thinking": <why do you think there are page numbers/indices given within the table of contents>
        "page_index_given_in_toc": "<yes or no>"
    }}
    Directly return the final JSON structure. Do not output anything else."""

    response = llm_completion(model=model, prompt=prompt)
    json_content = extract_json(response)
    return json_content.get('page_index_given_in_toc', 'no')

def toc_extractor(page_list, toc_page_list, model):
    def transform_dots_to_colon(text):
        text = re.sub(r'\.{5,}', ': ', text)
        # Handle dots separated by spaces
        text = re.sub(r'(?:\. ){5,}\.?', ': ', text)
        return text

    toc_content = ""
    for page_index in toc_page_list:
        toc_content += page_list[page_index][0]
    toc_content = transform_dots_to_colon(toc_content)
    has_page_index = detect_page_index(toc_content, model=model)

    return {
        "toc_content": toc_content,
        "page_index_given_in_toc": has_page_index
    }




def toc_index_extractor(toc, content, model=None):
    print('start toc_index_extractor')
    toc_extractor_prompt = """
    You are given a table of contents in a json format and several pages of a document, your job is to add the physical_index to the table of contents in the json format.

    The provided pages contains tags like <physical_index_X> and <physical_index_X> to indicate the physical location of the page X.

    The structure variable is the numeric system which represents the index of the hierarchy section in the table of contents. For example, the first section has structure index 1, the first subsection has structure index 1.1, the second subsection has structure index 1.2, etc.

    The response should be in the following JSON format:
    [
        {
            "structure": <structure index, "x.x.x" or None> (string),
            "title": <title of the section>,
            "physical_index": "<physical_index_X>" (keep the format)
        },
        ...
    ]

    Only add the physical_index to the sections that are in the provided pages.
    If the section is not in the provided pages, do not add the physical_index to it.
    Directly return the final JSON structure. Do not output anything else."""

    prompt = toc_extractor_prompt + '\nTable of contents:\n' + str(toc) + '\nDocument pages:\n' + content
    response = llm_completion(model=model, prompt=prompt)
    json_content = extract_json(response)
    return json_content



def toc_transformer(toc_content, model=None):
    print('start toc_transformer')
    init_prompt = """
    You are given a table of contents, You job is to transform the whole table of content into a JSON format included table_of_contents.

    structure is the numeric system which represents the index of the hierarchy section in the table of contents. For example, the first section has structure index 1, the first subsection has structure index 1.1, the second subsection has structure index 1.2, etc.

    The response should be in the following JSON format:
    {
    table_of_contents: [
        {
            "structure": <structure index, "x.x.x" or None> (string),
            "title": <title of the section>,
            "page": <page number or None>,
        },
        ...
        ],
    }
    You should transform the full table of contents in one go.
    Directly return the final JSON structure, do not output anything else. """

    prompt = init_prompt + '\n Given table of contents\n:' + toc_content
    last_complete, finish_reason = llm_completion(model=model, prompt=prompt, return_finish_reason=True)
    if_complete = check_if_toc_transformation_is_complete(toc_content, last_complete, model)
    if if_complete == "yes" and finish_reason == "finished":
        last_complete = extract_json(last_complete)
        cleaned_response = convert_page_to_int(last_complete.get('table_of_contents', []))
        return cleaned_response

    last_complete = get_json_content(last_complete)
    chat_history = [
        {"role": "user", "content": prompt},
        {"role": "assistant", "content": last_complete},
    ]
    continue_prompt = "Please continue the table of contents JSON structure from where you left off. Directly output only the remaining part."

    position = last_complete.rfind('}')
    if position != -1:
        last_complete = last_complete[:position+2]

    max_attempts = 5
    for attempt in range(max_attempts):

        new_complete, finish_reason = llm_completion(model=model, prompt=continue_prompt, chat_history=chat_history, return_finish_reason=True)

        if new_complete.startswith('```json'):
            new_complete = get_json_content(new_complete)
        last_complete = last_complete + new_complete

        chat_history.append({"role": "user", "content": continue_prompt})
        chat_history.append({"role": "assistant", "content": new_complete})

        if_complete = check_if_toc_transformation_is_complete(toc_content, last_complete, model)
        if if_complete == "yes" and finish_reason == "finished":
            break
    else:
        raise Exception('Failed to complete TOC transformation after maximum retries')

    last_complete = extract_json(last_complete)

    cleaned_response = convert_page_to_int(last_complete.get('table_of_contents', []))
    return cleaned_response




def find_toc_pages(start_page_index, page_list, opt, logger=None):
    print('start find_toc_pages')
    last_page_is_yes = False
    toc_page_list = []
    i = start_page_index

    while i < len(page_list):
        # Only check beyond max_pages if we're still finding TOC pages
        if i >= opt.toc_check_page_num and not last_page_is_yes:
            break
        detected_result = toc_detector_single_page(page_list[i][0],model=opt.model)
        if detected_result == 'yes':
            if logger:
                logger.info(f'Page {i} has toc')
            toc_page_list.append(i)
            last_page_is_yes = True
        elif detected_result == 'no' and last_page_is_yes:
            if logger:
                logger.info(f'Found the last page with toc: {i-1}')
            break
        i += 1

    if not toc_page_list and logger:
        logger.info('No toc found')

    return toc_page_list

def remove_page_number(data):
    if isinstance(data, dict):
        data.pop('page_number', None)
        for key in list(data.keys()):
            if 'nodes' in key:
                remove_page_number(data[key])
    elif isinstance(data, list):
        for item in data:
            remove_page_number(item)
    return data

def extract_matching_page_pairs(toc_page, toc_physical_index, start_page_index):
    pairs = []
    for phy_item in toc_physical_index:
        for page_item in toc_page:
            if phy_item.get('title') == page_item.get('title'):
                physical_index = phy_item.get('physical_index')
                if physical_index is not None and int(physical_index) >= start_page_index:
                    pairs.append({
                        'title': phy_item.get('title'),
                        'page': page_item.get('page'),
                        'physical_index': physical_index
                    })
    return pairs


def calculate_page_offset(pairs):
    differences = []
    for pair in pairs:
        try:
            physical_index = pair['physical_index']
            page_number = pair['page']
            difference = physical_index - page_number
            differences.append(difference)
        except (KeyError, TypeError):
            continue

    if not differences:
        return None

    difference_counts = {}
    for diff in differences:
        difference_counts[diff] = difference_counts.get(diff, 0) + 1

    most_common = max(difference_counts.items(), key=lambda x: x[1])[0]

    return most_common

def add_page_offset_to_toc_json(data, offset):
    for i in range(len(data)):
        if data[i].get('page') is not None and isinstance(data[i]['page'], int):
            data[i]['physical_index'] = data[i]['page'] + offset
            del data[i]['page']

    return data



def page_list_to_group_text(page_contents, token_lengths, max_tokens=20000, overlap_page=1):
    num_tokens = sum(token_lengths)

    if num_tokens <= max_tokens:
        # merge all pages into one text
        page_text = "".join(page_contents)
        return [page_text]

    subsets = []
    current_subset = []
    current_token_count = 0

    expected_parts_num = math.ceil(num_tokens / max_tokens)
    average_tokens_per_part = math.ceil(((num_tokens / expected_parts_num) + max_tokens) / 2)

    for i, (page_content, page_tokens) in enumerate(zip(page_contents, token_lengths)):
        if current_token_count + page_tokens > average_tokens_per_part:

            subsets.append(''.join(current_subset))
            # Start new subset from overlap if specified
            overlap_start = max(i - overlap_page, 0)
            current_subset = page_contents[overlap_start:i]
            current_token_count = sum(token_lengths[overlap_start:i])

        # Add current page to the subset
        current_subset.append(page_content)
        current_token_count += page_tokens

    # Add the last subset if it contains any pages
    if current_subset:
        subsets.append(''.join(current_subset))

    print('divide page_list to groups', len(subsets))
    return subsets

def add_page_number_to_toc(part, structure, model=None):
    fill_prompt_seq = """
    You are given an JSON structure of a document and a partial part of the document. Your task is to check if the title that is described in the structure is started in the partial given document.

    The provided text contains tags like <physical_index_X> and <physical_index_X> to indicate the physical location of the page X.

    If the full target section starts in the partial given document, insert the given JSON structure with the "start": "yes", and "start_index": "<physical_index_X>".

    If the full target section does not start in the partial given document, insert "start": "no",  "start_index": None.

    The response should be in the following format.
        [
            {
                "structure": <structure index, "x.x.x" or None> (string),
                "title": <title of the section>,
                "start": "<yes or no>",
                "physical_index": "<physical_index_X> (keep the format)" or None
            },
            ...
        ]
    The given structure contains the result of the previous part, you need to fill the result of the current part, do not change the previous result.
    Directly return the final JSON structure. Do not output anything else."""

    prompt = fill_prompt_seq + f"\n\nCurrent Partial Document:\n{part}\n\nGiven Structure\n{json.dumps(structure, indent=2)}\n"
    current_json_raw = llm_completion(model=model, prompt=prompt)
    json_result = extract_json(current_json_raw)

    for item in json_result:
        if 'start' in item:
            del item['start']
    return json_result


def remove_first_physical_index_section(text):
    """
    Removes the first section between <physical_index_X> and <physical_index_X> tags,
    and returns the remaining text.
    """
    pattern = r'<physical_index_\d+>.*?<physical_index_\d+>'
    match = re.search(pattern, text, re.DOTALL)
    if match:
        # Remove the first matched section
        return text.replace(match.group(0), '', 1)
    return text

### add verify completeness
def generate_toc_continue(toc_content, part, model=None):
    print('start generate_toc_continue')
    prompt = """
    You are an expert in extracting hierarchical tree structure.
    You are given a tree structure of the previous part and the text of the current part.
    Your task is to continue the tree structure from the previous part to include the current part.

    The structure variable is the numeric system which represents the index of the hierarchy section in the table of contents. For example, the first section has structure index 1, the first subsection has structure index 1.1, the second subsection has structure index 1.2, etc.

    For the title, you need to extract the original title from the text, only fix the space inconsistency.

    The provided text contains tags like <physical_index_X> and <physical_index_X> to indicate the start and end of page X. \

    For the physical_index, you need to extract the physical index of the start of the section from the text. Keep the <physical_index_X> format.

    The response should be in the following format.
        [
            {
                "structure": <structure index, "x.x.x"> (string),
                "title": <title of the section, keep the original title>,
                "physical_index": "<physical_index_X> (keep the format)"
            },
            ...
        ]

    Directly return the additional part of the final JSON structure. Do not output anything else."""

    prompt = prompt + '\nGiven text\n:' + part + '\nPrevious tree structure\n:' + json.dumps(toc_content, indent=2)
    response, finish_reason = llm_completion(model=model, prompt=prompt, return_finish_reason=True)
    if finish_reason == 'finished':
        return extract_json(response)
    else:
        raise Exception(f'finish reason: {finish_reason}')

### add verify completeness
def generate_toc_init(part, model=None):
    print('start generate_toc_init')
    prompt = """
    You are an expert in extracting hierarchical tree structure, your task is to generate the tree structure of the document.

    The structure variable is the numeric system which represents the index of the hierarchy section in the table of contents. For example, the first section has structure index 1, the first subsection has structure index 1.1, the second subsection has structure index 1.2, etc.

    For the title, you need to extract the original title from the text, only fix the space inconsistency.

    The provided text contains tags like <physical_index_X> and <physical_index_X> to indicate the start and end of page X.

    For the physical_index, you need to extract the physical index of the start of the section from the text. Keep the <physical_index_X> format.

    The response should be in the following format.
        [
            {{
                "structure": <structure index, "x.x.x"> (string),
                "title": <title of the section, keep the original title>,
                "physical_index": "<physical_index_X> (keep the format)"
            }},

        ],


    Directly return the final JSON structure. Do not output anything else."""

    prompt = prompt + '\nGiven text\n:' + part
    response, finish_reason = llm_completion(model=model, prompt=prompt, return_finish_reason=True)

    if finish_reason == 'finished':
         return extract_json(response)
    else:
        raise Exception(f'finish reason: {finish_reason}')

def process_no_toc(page_list, start_index=1, model=None, logger=None):
    page_contents=[]
    token_lengths=[]
    for page_index in range(start_index, start_index+len(page_list)):
        page_text = f"<physical_index_{page_index}>\n{page_list[page_index-start_index][0]}\n<physical_index_{page_index}>\n\n"
        page_contents.append(page_text)
        token_lengths.append(count_tokens(page_text, model))
    group_texts = page_list_to_group_text(page_contents, token_lengths)
    logger.info(f'len(group_texts): {len(group_texts)}')

    toc_with_page_number= generate_toc_init(group_texts[0], model)
    for group_text in group_texts[1:]:
        toc_with_page_number_additional = generate_toc_continue(toc_with_page_number, group_text, model)
        toc_with_page_number.extend(toc_with_page_number_additional)
    logger.info(f'generate_toc: {toc_with_page_number}')

    toc_with_page_number = convert_physical_index_to_int(toc_with_page_number)
    logger.info(f'convert_physical_index_to_int: {toc_with_page_number}')

    return toc_with_page_number

def process_toc_no_page_numbers(toc_content, toc_page_list, page_list,  start_index=1, model=None, logger=None):
    page_contents=[]
    token_lengths=[]
    toc_content = toc_transformer(toc_content, model)
    logger.info(f'toc_transformer: {toc_content}')
    for page_index in range(start_index, start_index+len(page_list)):
        page_text = f"<physical_index_{page_index}>\n{page_list[page_index-start_index][0]}\n<physical_index_{page_index}>\n\n"
        page_contents.append(page_text)
        token_lengths.append(count_tokens(page_text, model))

    group_texts = page_list_to_group_text(page_contents, token_lengths)
    logger.info(f'len(group_texts): {len(group_texts)}')

    toc_with_page_number=copy.deepcopy(toc_content)
    for group_text in group_texts:
        toc_with_page_number = add_page_number_to_toc(group_text, toc_with_page_number, model)
    logger.info(f'add_page_number_to_toc: {toc_with_page_number}')

    toc_with_page_number = convert_physical_index_to_int(toc_with_page_number)
    logger.info(f'convert_physical_index_to_int: {toc_with_page_number}')

    return toc_with_page_number



def process_toc_with_page_numbers(toc_content, toc_page_list, page_list, toc_check_page_num=None, model=None, logger=None):
    toc_with_page_number = toc_transformer(toc_content, model)
    logger.info(f'toc_with_page_number: {toc_with_page_number}')

    toc_no_page_number = remove_page_number(copy.deepcopy(toc_with_page_number))

    start_page_index = toc_page_list[-1] + 1
    main_content = ""
    for page_index in range(start_page_index, min(start_page_index + toc_check_page_num, len(page_list))):
        main_content += f"<physical_index_{page_index+1}>\n{page_list[page_index][0]}\n<physical_index_{page_index+1}>\n\n"

    toc_with_physical_index = toc_index_extractor(toc_no_page_number, main_content, model)
    logger.info(f'toc_with_physical_index: {toc_with_physical_index}')

    toc_with_physical_index = convert_physical_index_to_int(toc_with_physical_index)
    logger.info(f'toc_with_physical_index: {toc_with_physical_index}')

    matching_pairs = extract_matching_page_pairs(toc_with_page_number, toc_with_physical_index, start_page_index)
    logger.info(f'matching_pairs: {matching_pairs}')

    offset = calculate_page_offset(matching_pairs)
    logger.info(f'offset: {offset}')

    toc_with_page_number = add_page_offset_to_toc_json(toc_with_page_number, offset)
    logger.info(f'toc_with_page_number: {toc_with_page_number}')

    toc_with_page_number = process_none_page_numbers(toc_with_page_number, page_list, model=model)
    logger.info(f'toc_with_page_number: {toc_with_page_number}')

    return toc_with_page_number



##check if needed to process none page numbers
def process_none_page_numbers(toc_items, page_list, start_index=1, model=None):
    for i, item in enumerate(toc_items):
        if "physical_index" not in item:
            # logger.info(f"fix item: {item}")
            # Find previous physical_index
            prev_physical_index = 0  # Default if no previous item exists
            for j in range(i - 1, -1, -1):
                if toc_items[j].get('physical_index') is not None:
                    prev_physical_index = toc_items[j]['physical_index']
                    break

            # Find next physical_index
            next_physical_index = -1  # Default if no next item exists
            for j in range(i + 1, len(toc_items)):
                if toc_items[j].get('physical_index') is not None:
                    next_physical_index = toc_items[j]['physical_index']
                    break

            page_contents = []
            for page_index in range(prev_physical_index, next_physical_index+1):
                # Add bounds checking to prevent IndexError
                list_index = page_index - start_index
                if list_index >= 0 and list_index < len(page_list):
                    page_text = f"<physical_index_{page_index}>\n{page_list[list_index][0]}\n<physical_index_{page_index}>\n\n"
                    page_contents.append(page_text)
                else:
                    continue

            item_copy = copy.deepcopy(item)
            del item_copy['page']
            result = add_page_number_to_toc(page_contents, item_copy, model)
            if isinstance(result[0]['physical_index'], str) and result[0]['physical_index'].startswith('<physical_index'):
                item['physical_index'] = int(result[0]['physical_index'].split('_')[-1].rstrip('>').strip())
                del item['page']

    return toc_items




def check_toc(page_list, opt=None):
    toc_page_list = find_toc_pages(start_page_index=0, page_list=page_list, opt=opt)
    if len(toc_page_list) == 0:
        print('no toc found')
        return {'toc_content': None, 'toc_page_list': [], 'page_index_given_in_toc': 'no'}
    else:
        print('toc found')
        toc_json = toc_extractor(page_list, toc_page_list, opt.model)

        if toc_json['page_index_given_in_toc'] == 'yes':
            print('index found')
            return {'toc_content': toc_json['toc_content'], 'toc_page_list': toc_page_list, 'page_index_given_in_toc': 'yes'}
        else:
            current_start_index = toc_page_list[-1] + 1

            while (toc_json['page_index_given_in_toc'] == 'no' and
                   current_start_index < len(page_list) and
                   current_start_index < opt.toc_check_page_num):

                additional_toc_pages = find_toc_pages(
                    start_page_index=current_start_index,
                    page_list=page_list,
                    opt=opt
                )

                if len(additional_toc_pages) == 0:
                    break

                additional_toc_json = toc_extractor(page_list, additional_toc_pages, opt.model)
                if additional_toc_json['page_index_given_in_toc'] == 'yes':
                    print('index found')
                    return {'toc_content': additional_toc_json['toc_content'], 'toc_page_list': additional_toc_pages, 'page_index_given_in_toc': 'yes'}

                else:
                    current_start_index = additional_toc_pages[-1] + 1
            print('index not found')
            return {'toc_content': toc_json['toc_content'], 'toc_page_list': toc_page_list, 'page_index_given_in_toc': 'no'}






################### fix incorrect toc #########################################################
async def single_toc_item_index_fixer(section_title, content, model=None):
    toc_extractor_prompt = """
    You are given a section title and several pages of a document, your job is to find the physical index of the start page of the section in the partial document.

    The provided pages contains tags like <physical_index_X> and <physical_index_X> to indicate the physical location of the page X.

    Reply in a JSON format:
    {
        "thinking": <explain which page, started and closed by <physical_index_X>, contains the start of this section>,
        "physical_index": "<physical_index_X>" (keep the format)
    }
    Directly return the final JSON structure. Do not output anything else."""

    prompt = toc_extractor_prompt + '\nSection Title:\n' + str(section_title) + '\nDocument pages:\n' + content
    response = await llm_acompletion(model=model, prompt=prompt)
    json_content = extract_json(response)
    physical_index = json_content.get('physical_index')
    if physical_index is None:
        return None
    return convert_physical_index_to_int(physical_index)



async def fix_incorrect_toc(toc_with_page_number, page_list, incorrect_results, start_index=1, model=None, logger=None):
    print(f'start fix_incorrect_toc with {len(incorrect_results)} incorrect results')
    incorrect_indices = {result['list_index'] for result in incorrect_results}

    end_index = len(page_list) + start_index - 1

    incorrect_results_and_range_logs = []
    # Helper function to process and check a single incorrect item
    async def process_and_check_item(incorrect_item):
        list_index = incorrect_item['list_index']

        # Check if list_index is valid
        if list_index < 0 or list_index >= len(toc_with_page_number):
            # Return an invalid result for out-of-bounds indices
            return {
                'list_index': list_index,
                'title': incorrect_item['title'],
                'physical_index': incorrect_item.get('physical_index'),
                'is_valid': False
            }

        # Find the previous correct item
        prev_correct = None
        for i in range(list_index-1, -1, -1):
            if i not in incorrect_indices and i >= 0 and i < len(toc_with_page_number):
                physical_index = toc_with_page_number[i].get('physical_index')
                if physical_index is not None:
                    prev_correct = physical_index
                    break
        # If no previous correct item found, use start_index
        if prev_correct is None:
            prev_correct = start_index - 1

        # Find the next correct item
        next_correct = None
        for i in range(list_index+1, len(toc_with_page_number)):
            if i not in incorrect_indices and i >= 0 and i < len(toc_with_page_number):
                physical_index = toc_with_page_number[i].get('physical_index')
                if physical_index is not None:
                    next_correct = physical_index
                    break
        # If no next correct item found, use end_index
        if next_correct is None:
            next_correct = end_index

        incorrect_results_and_range_logs.append({
            'list_index': list_index,
            'title': incorrect_item['title'],
            'prev_correct': prev_correct,
            'next_correct': next_correct
        })

        page_contents=[]
        for page_index in range(prev_correct, next_correct+1):
            # Add bounds checking to prevent IndexError
            page_list_idx = page_index - start_index
            if page_list_idx >= 0 and page_list_idx < len(page_list):
                page_text = f"<physical_index_{page_index}>\n{page_list[page_list_idx][0]}\n<physical_index_{page_index}>\n\n"
                page_contents.append(page_text)
            else:
                continue
        content_range = ''.join(page_contents)

        physical_index_int = await single_toc_item_index_fixer(incorrect_item['title'], content_range, model)

        # Check if the result is correct
        check_item = incorrect_item.copy()
        check_item['physical_index'] = physical_index_int
        check_result = await check_title_appearance(check_item, page_list, start_index, model)

        return {
            'list_index': list_index,
            'title': incorrect_item['title'],
            'physical_index': physical_index_int,
            'is_valid': check_result['answer'] == 'yes'
        }

    # Process incorrect items concurrently
    tasks = [
        process_and_check_item(item)
        for item in incorrect_results
    ]
    results = await asyncio.gather(*tasks, return_exceptions=True)
    for item, result in zip(incorrect_results, results):
        if isinstance(result, Exception):
            print(f"Processing item {item} generated an exception: {result}")
            continue
    results = [result for result in results if not isinstance(result, Exception)]

    # Update the toc_with_page_number with the fixed indices and check for any invalid results
    invalid_results = []
    for result in results:
        if result['is_valid']:
            # Add bounds checking to prevent IndexError
            list_idx = result['list_index']
            if 0 <= list_idx < len(toc_with_page_number):
                toc_with_page_number[list_idx]['physical_index'] = result['physical_index']
            else:
                # Index is out of bounds, treat as invalid
                invalid_results.append({
                    'list_index': result['list_index'],
                    'title': result['title'],
                    'physical_index': result['physical_index'],
                })
        else:
            invalid_results.append({
                'list_index': result['list_index'],
                'title': result['title'],
                'physical_index': result['physical_index'],
            })

    logger.info(f'incorrect_results_and_range_logs: {incorrect_results_and_range_logs}')
    logger.info(f'invalid_results: {invalid_results}')

    return toc_with_page_number, invalid_results



async def fix_incorrect_toc_with_retries(toc_with_page_number, page_list, incorrect_results, start_index=1, max_attempts=3, model=None, logger=None):
    print('start fix_incorrect_toc')
    fix_attempt = 0
    current_toc = toc_with_page_number
    current_incorrect = incorrect_results

    while current_incorrect:
        print(f"Fixing {len(current_incorrect)} incorrect results")

        current_toc, current_incorrect = await fix_incorrect_toc(current_toc, page_list, current_incorrect, start_index, model, logger)

        fix_attempt += 1
        if fix_attempt >= max_attempts:
            logger.info("Maximum fix attempts reached")
            break

    return current_toc, current_incorrect




################### verify toc #########################################################
async def verify_toc(page_list, list_result, start_index=1, N=None, model=None):
    print('start verify_toc')
    # Find the last non-None physical_index
    last_physical_index = None
    for item in reversed(list_result):
        if item.get('physical_index') is not None:
            last_physical_index = item['physical_index']
            break

    # Early return if we don't have valid physical indices
    if last_physical_index is None or last_physical_index < len(page_list)/2:
        return 0, []

    # Determine which items to check
    if N is None:
        print('check all items')
        sample_indices = range(0, len(list_result))
    else:
        N = min(N, len(list_result))
        print(f'check {N} items')
        sample_indices = random.sample(range(0, len(list_result)), N)

    # Prepare items with their list indices
    indexed_sample_list = []
    for idx in sample_indices:
        item = list_result[idx]
        # Skip items with None physical_index (these were invalidated by validate_and_truncate_physical_indices)
        if item.get('physical_index') is not None:
            item_with_index = item.copy()
            item_with_index['list_index'] = idx  # Add the original index in list_result
            indexed_sample_list.append(item_with_index)

    # Run checks concurrently
    tasks = [
        check_title_appearance(item, page_list, start_index, model)
        for item in indexed_sample_list
    ]
    results = await asyncio.gather(*tasks)

    # Process results
    correct_count = 0
    incorrect_results = []
    for result in results:
        if result['answer'] == 'yes':
            correct_count += 1
        else:
            incorrect_results.append(result)

    # Calculate accuracy
    checked_count = len(results)
    accuracy = correct_count / checked_count if checked_count > 0 else 0
    print(f"accuracy: {accuracy*100:.2f}%")
    return accuracy, incorrect_results





################### main process #########################################################
async def meta_processor(page_list, mode=None, toc_content=None, toc_page_list=None, start_index=1, opt=None, logger=None):
    print(mode)
    print(f'start_index: {start_index}')

    if mode == 'process_toc_with_page_numbers':
        toc_with_page_number = process_toc_with_page_numbers(toc_content, toc_page_list, page_list, toc_check_page_num=opt.toc_check_page_num, model=opt.model, logger=logger)
    elif mode == 'process_toc_no_page_numbers':
        toc_with_page_number = process_toc_no_page_numbers(toc_content, toc_page_list, page_list, model=opt.model, logger=logger)
    else:
        toc_with_page_number = process_no_toc(page_list, start_index=start_index, model=opt.model, logger=logger)

    toc_with_page_number = [item for item in toc_with_page_number if item.get('physical_index') is not None]

    toc_with_page_number = validate_and_truncate_physical_indices(
        toc_with_page_number,
        len(page_list),
        start_index=start_index,
        logger=logger
    )

    accuracy, incorrect_results = await verify_toc(page_list, toc_with_page_number, start_index=start_index, model=opt.model)

    logger.info({
        'mode': 'process_toc_with_page_numbers',
        'accuracy': accuracy,
        'incorrect_results': incorrect_results
    })
    if accuracy == 1.0 and len(incorrect_results) == 0:
        return toc_with_page_number
    if accuracy > 0.6 and len(incorrect_results) > 0:
        toc_with_page_number, incorrect_results = await fix_incorrect_toc_with_retries(toc_with_page_number, page_list, incorrect_results,start_index=start_index, max_attempts=3, model=opt.model, logger=logger)
        return toc_with_page_number
    else:
        if mode == 'process_toc_with_page_numbers':
            return await meta_processor(page_list, mode='process_toc_no_page_numbers', toc_content=toc_content, toc_page_list=toc_page_list, start_index=start_index, opt=opt, logger=logger)
        elif mode == 'process_toc_no_page_numbers':
            return await meta_processor(page_list, mode='process_no_toc', start_index=start_index, opt=opt, logger=logger)
        else:
            raise Exception('Processing failed')


async def process_large_node_recursively(node, page_list, opt=None, logger=None):
    node_page_list = page_list[node['start_index']-1:node['end_index']]
    token_num = sum([page[1] for page in node_page_list])

    if node['end_index'] - node['start_index'] > opt.max_page_num_each_node and token_num >= opt.max_token_num_each_node:
        print('large node:', node['title'], 'start_index:', node['start_index'], 'end_index:', node['end_index'], 'token_num:', token_num)

        node_toc_tree = await meta_processor(node_page_list, mode='process_no_toc', start_index=node['start_index'], opt=opt, logger=logger)
        node_toc_tree = await check_title_appearance_in_start_concurrent(node_toc_tree, page_list, model=opt.model, logger=logger)

        # Filter out items with None physical_index before post_processing
        valid_node_toc_items = [item for item in node_toc_tree if item.get('physical_index') is not None]

        if valid_node_toc_items and node['title'].strip() == valid_node_toc_items[0]['title'].strip():
            node['nodes'] = post_processing(valid_node_toc_items[1:], node['end_index'])
            node['end_index'] = valid_node_toc_items[1]['start_index'] if len(valid_node_toc_items) > 1 else node['end_index']
        else:
            node['nodes'] = post_processing(valid_node_toc_items, node['end_index'])
            node['end_index'] = valid_node_toc_items[0]['start_index'] if valid_node_toc_items else node['end_index']

    if 'nodes' in node and node['nodes']:
        tasks = [
            process_large_node_recursively(child_node, page_list, opt, logger=logger)
            for child_node in node['nodes']
        ]
        await asyncio.gather(*tasks)

    return node

async def tree_parser(page_list, opt, doc=None, logger=None):
    check_toc_result = check_toc(page_list, opt)
    logger.info(check_toc_result)

    if check_toc_result.get("toc_content") and check_toc_result["toc_content"].strip() and check_toc_result["page_index_given_in_toc"] == "yes":
        toc_with_page_number = await meta_processor(
            page_list,
            mode='process_toc_with_page_numbers',
            start_index=1,
            toc_content=check_toc_result['toc_content'],
            toc_page_list=check_toc_result['toc_page_list'],
            opt=opt,
            logger=logger)
    else:
        toc_with_page_number = await meta_processor(
            page_list,
            mode='process_no_toc',
            start_index=1,
            opt=opt,
            logger=logger)

    toc_with_page_number = add_preface_if_needed(toc_with_page_number)
    toc_with_page_number = await check_title_appearance_in_start_concurrent(toc_with_page_number, page_list, model=opt.model, logger=logger)

    # Filter out items with None physical_index before post_processings
    valid_toc_items = [item for item in toc_with_page_number if item.get('physical_index') is not None]

    toc_tree = post_processing(valid_toc_items, len(page_list))
    tasks = [
        process_large_node_recursively(node, page_list, opt, logger=logger)
        for node in toc_tree
    ]
    await asyncio.gather(*tasks)

    return toc_tree


def page_index_main(
    doc,
    opt=None,
    parsed_asset_staging=None,
    source_hash=None,
    checkpoint_root=None,
    upload_write_ms=None,
):
    logger = JsonLogger(doc)

    is_valid_pdf = (
        (isinstance(doc, str) and os.path.isfile(doc) and doc.lower().endswith(".pdf")) or
        isinstance(doc, BytesIO)
    )
    if not is_valid_pdf:
        raise ValueError("Unsupported input type. Expected a PDF file path or BytesIO object.")

    checkpoint_mode = (
        opt.pdf_parser == "mineru" and opt.mineru_tree_builder == "flash"
    )
    if checkpoint_mode and checkpoint_root is not None and source_hash is None:
        raise ValueError("source_hash is required when checkpoint_root is provided")
    checkpoint = None
    if (
        source_hash is not None
        and checkpoint_root is not None
        and checkpoint_mode
    ):
        checkpoint = ParseCheckpoint(checkpoint_root, source_hash)
    checkpoint_result = (
        _load_mineru_flash_checkpoint(checkpoint, parsed_asset_staging)
        if checkpoint is not None
        else None
    )

    checkpoint_structure = None
    checkpoint_doc_description = None
    if checkpoint_result is None:
        print('Parsing PDF...')
        parse_started = time.perf_counter()
        parse_result = parse_pdf_pages(
            doc,
            model=opt.model,
            pdf_parser=opt.pdf_parser,
            mineru_backend=opt.mineru_backend,
            mineru_fallback_backend=opt.mineru_fallback_backend,
            fallback_parser=opt.fallback_parser,
            mineru_hybrid_batch_ratio=opt.mineru_hybrid_batch_ratio,
            parsed_asset_staging=parsed_asset_staging,
            logger=logger,
            upload_write_ms=upload_write_ms,
            source_hash=source_hash,
            mineru_batch_root=opt.mineru_batch_root,
        )
        page_list = parse_result.page_list
        pages = parse_result.pages
        parser_info = parse_result.parser_info
        mineru_timings_ms = dict(
            parser_info.get("timings_ms")
            or parser_info.get("mineru_timings_ms")
            or {}
        )
        mineru_timings_ms["parse_pdf_pages_ms"] = round(
            (time.perf_counter() - parse_started) * 1000,
            3,
        )
        if mineru_timings_ms:
            if parser_info.get("parser") == "mineru":
                parser_info["timings_ms"] = mineru_timings_ms
            else:
                parser_info["mineru_timings_ms"] = mineru_timings_ms
            logger.info({"mineru_timings_ms": mineru_timings_ms})
        visual_index = getattr(parse_result, "visual_index", [])
        parsed_blocks = getattr(parse_result, "parsed_blocks", [])
        parsed_assets = getattr(parse_result, "parsed_assets", [])
        mineru_blocks = getattr(parse_result, "mineru_blocks", None)
    else:
        page_list = [
            (page_text, token_count)
            for page_text, token_count in checkpoint_result["page_list"]
        ]
        pages = checkpoint_result["pages"]
        parser_info = checkpoint_result["parser_info"]
        visual_index = checkpoint_result["visual_index"]
        parsed_blocks = checkpoint_result["parsed_blocks"]
        parsed_assets = checkpoint_result["parsed_assets"]
        mineru_blocks = None
        checkpoint_structure = checkpoint_result["structure"]
        checkpoint_doc_description = checkpoint_result.get("doc_description")

    logger.info({'total_page_number': len(page_list)})
    logger.info({'total_token': sum([page[1] for page in page_list])})

    def _run_flash(doc_handle):
        try:
            supports_diagnostics = "_include_diagnostics" in inspect.signature(
                page_index_flash
            ).parameters
        except (TypeError, ValueError):
            supports_diagnostics = False
        if supports_diagnostics:
            return page_index_flash(doc_handle, _include_diagnostics=True)
        return page_index_flash(doc_handle)

    async def page_index_builder():
        parser_is_mineru = parser_info.get("parser") == "mineru"
        using_mineru_flash = checkpoint_structure is not None or (
            parser_is_mineru
            and opt.mineru_tree_builder == "flash"
            and mineru_blocks is not None
        )
        using_pageindex_flash = not parser_is_mineru
        active_checkpoint = checkpoint if using_mineru_flash else None
        visual_owner_node_ids = dict(
            parser_info.get("visual_owner_node_ids", {})
        )
        if checkpoint_structure is not None:
            structure = checkpoint_structure
        elif using_mineru_flash:
            built = build_mineru_tree(
                mineru_blocks,
                page_count=len(page_list),
                fallback_title=get_pdf_name(doc),
            )
            structure = built.structure
            parser_info.update(built.diagnostics)
            parser_info["doc_title"] = built.doc_title
            parser_info["document_block_ids"] = list(
                built.document_block_ids
            )
            parser_info["node_direct_blocks"] = {
                node_id: list(block_ids)
                for node_id, block_ids in built.direct_block_ids.items()
            }
            visual_owner_node_ids = built.visual_owner_node_ids
            parser_info["visual_owner_node_ids"] = dict(
                visual_owner_node_ids
            )
            _save_mineru_flash_checkpoint(
                active_checkpoint,
                enrichment_status="tree_ready",
                failed_summary_node_ids=[],
                structure=structure,
                page_list=page_list,
                pages=pages,
                parser_info=parser_info,
                visual_index=visual_index,
                parsed_blocks=parsed_blocks,
                parsed_assets=parsed_assets,
                doc_description=None,
                assets_source=parsed_asset_staging,
            )
        elif using_pageindex_flash:
            flash_result = _run_flash(doc)
            if not isinstance(flash_result, dict) or not isinstance(
                flash_result.get("structure"), list
            ):
                raise ValueError("PageIndex Flash returned an invalid structure")
            flash_doc_title = flash_result.get("doc_title")
            if flash_doc_title is not None and not isinstance(flash_doc_title, str):
                raise ValueError("PageIndex Flash returned an invalid document title")
            structure = flash_result["structure"]
            range_diagnostics = flash_result.pop("_range_diagnostics", {})
            if isinstance(range_diagnostics, dict):
                parser_info.update(
                    {
                        key: value
                        for key, value in range_diagnostics.items()
                        if isinstance(value, int) and not isinstance(value, bool)
                    }
                )
            parser_info["tree_builder"] = "pageindex_flash"
            parser_info["doc_title"] = flash_doc_title or ""
        else:
            structure = await tree_parser(page_list, opt, doc=doc, logger=logger)
        if (
            opt.if_add_node_id == 'yes'
            and not using_mineru_flash
            and not using_pageindex_flash
        ):
            write_node_id(structure)
        elif using_pageindex_flash and opt.if_add_node_id != 'yes':
            structure = remove_fields(structure, fields=("node_id",))
        if opt.if_add_node_text == 'yes' and not using_mineru_flash:
            add_node_text(structure, page_list)
        if opt.if_add_node_summary == 'yes':
            if opt.if_add_node_text == 'no' and not using_mineru_flash:
                add_node_text(structure, page_list)
            try:
                await generate_summaries_for_structure(structure, model=opt.model)
            except SummaryGenerationError as exc:
                _save_mineru_flash_checkpoint(
                    active_checkpoint,
                    enrichment_status="incomplete",
                    failed_summary_node_ids=exc.failed_node_ids,
                    structure=structure,
                    page_list=page_list,
                    pages=pages,
                    parser_info=parser_info,
                    visual_index=visual_index,
                    parsed_blocks=parsed_blocks,
                    parsed_assets=parsed_assets,
                    doc_description=checkpoint_doc_description,
                    assets_source=parsed_asset_staging,
                )
                raise
            _save_mineru_flash_checkpoint(
                active_checkpoint,
                enrichment_status="summaries_complete",
                failed_summary_node_ids=[],
                structure=structure,
                page_list=page_list,
                pages=pages,
                parser_info=parser_info,
                visual_index=visual_index,
                parsed_blocks=parsed_blocks,
                parsed_assets=parsed_assets,
                doc_description=checkpoint_doc_description,
                assets_source=parsed_asset_staging,
            )
            if opt.if_add_node_text == 'no' and not using_mineru_flash:
                remove_structure_text(structure)
        doc_description = checkpoint_doc_description
        if opt.if_add_doc_description == 'yes' and opt.if_add_node_summary == 'yes':
            if not isinstance(doc_description, str) or not doc_description.strip():
                clean_structure = create_clean_structure_for_description(structure)
                doc_description = generate_doc_description(
                    clean_structure,
                    model=opt.model,
                )
            if not isinstance(doc_description, str) or not doc_description.strip():
                raise ValueError("document description generation returned empty content")
            _save_mineru_flash_checkpoint(
                active_checkpoint,
                enrichment_status="summaries_complete",
                failed_summary_node_ids=[],
                structure=structure,
                page_list=page_list,
                pages=pages,
                parser_info=parser_info,
                visual_index=visual_index,
                parsed_blocks=parsed_blocks,
                parsed_assets=parsed_assets,
                doc_description=doc_description,
                assets_source=parsed_asset_staging,
            )
        if using_mineru_flash:
            visual_result = attach_visual_evidence(
                structure,
                visual_index,
                page_count=len(page_list),
                owner_node_ids=visual_owner_node_ids,
                include_extended_diagnostics=True,
            )
            structure = visual_result.structure
            for key, value in visual_result.diagnostics.items():
                if key in {"invalid_range_count", "range_containment_correction_count"} and key in parser_info:
                    continue
                parser_info[key] = value
            clear_attachment_modes(structure)
        elif using_pageindex_flash:
            visual_result = attach_visual_evidence(
                structure,
                visual_index,
                page_count=len(page_list),
                include_extended_diagnostics=True,
            )
            structure = visual_result.structure
            for key, value in visual_result.diagnostics.items():
                if key in {"invalid_range_count", "range_containment_correction_count"} and key in parser_info:
                    continue
                parser_info[key] = value
            clear_attachment_modes(structure)
        else:
            structure = enrich_tree_with_visual_evidence(
                structure,
                visual_index,
                page_count=len(page_list),
            )
        structure = format_structure(structure, order=PDF_STRUCTURE_FIELD_ORDER)
        result = {
            'doc_name': get_pdf_name(doc),
            'structure': structure,
            'parser_info': parser_info,
            'visual_index': visual_index,
            'parsed_blocks': parsed_blocks,
            'parsed_assets': parsed_assets,
        }
        if doc_description is not None:
            result['doc_description'] = doc_description
        if opt.return_page_content:
            result['pages'] = pages
        if using_mineru_flash:
            parser_info["enrichment_status"] = "ready"
            parser_info["failed_summary_node_ids"] = []
        return result

    return asyncio.run(page_index_builder())


def page_index(doc, model=None, toc_check_page_num=None, max_page_num_each_node=None, max_token_num_each_node=None,
               if_add_node_id=None, if_add_node_summary=None, if_add_doc_description=None, if_add_node_text=None,
               pdf_parser=None, mineru_backend=None, mineru_fallback_backend=None,
               fallback_parser=None, mineru_hybrid_batch_ratio=None, mineru_tree_builder=None, return_page_content=None,
               parsed_asset_staging=None, source_hash=None, checkpoint_root=None,
               upload_write_ms=None):

    user_opt = {
        arg: value for arg, value in locals().items()
        if arg not in {
            "doc",
            "parsed_asset_staging",
            "source_hash",
            "checkpoint_root",
            "upload_write_ms",
        }
        and value is not None
    }
    opt = load_settings(user_opt)
    return page_index_main(
        doc,
        opt,
        parsed_asset_staging=parsed_asset_staging,
        source_hash=source_hash,
        checkpoint_root=checkpoint_root,
        upload_write_ms=upload_write_ms,
    )


def validate_and_truncate_physical_indices(toc_with_page_number, page_list_length, start_index=1, logger=None):
    """
    Validates and truncates physical indices that exceed the actual document length.
    This prevents errors when TOC references pages that don't exist in the document (e.g. the file is broken or incomplete).
    """
    if not toc_with_page_number:
        return toc_with_page_number

    max_allowed_page = page_list_length + start_index - 1
    truncated_items = []

    for i, item in enumerate(toc_with_page_number):
        if item.get('physical_index') is not None:
            original_index = item['physical_index']
            if original_index > max_allowed_page:
                item['physical_index'] = None
                truncated_items.append({
                    'title': item.get('title', 'Unknown'),
                    'original_index': original_index
                })
                if logger:
                    logger.info(f"Removed physical_index for '{item.get('title', 'Unknown')}' (was {original_index}, too far beyond document)")

    if truncated_items and logger:
        logger.info(f"Total removed items: {len(truncated_items)}")

    print(f"Document validation: {page_list_length} pages, max allowed index: {max_allowed_page}")
    if truncated_items:
        print(f"Truncated {len(truncated_items)} TOC items that exceeded document length")

    return toc_with_page_number
