from __future__ import annotations

import re
import tomllib
from pathlib import Path

from dotenv import dotenv_values

from index_tree.config import BackendSettings, _flatten_pageindex_config


PROJECT_ROOT = Path(__file__).resolve().parent.parent
CHINESE_TEXT = re.compile(r"[\u4e00-\u9fff]")
SECRET_ENV_KEYS = {"OPENAI_API_KEY", "DEEPSEEK_API_KEY", "HF_TOKEN"}
PAGEINDEX_ENV_EXAMPLE_KEYS = {
    "PAGEINDEX_WORKSPACE",
    "PAGEINDEX_API_BASE_URL",
    "PAGEINDEX_OLLAMA_BASE_URL",
    "PAGEINDEX_FAISS_DEVICE",
    "MINERU_DEVICE_MODE",
    "MINERU_MODEL_SOURCE",
    *SECRET_ENV_KEYS,
}
INTERNAL_BACKEND_FIELDS = {
    "if_add_node_id",
    "if_add_node_summary",
    "if_add_doc_description",
    "if_add_node_text",
    "return_page_content",
}


def _assert_assignments_have_chinese_comments(path: Path) -> None:
    lines = path.read_text(encoding="utf-8").splitlines()
    for index, line in enumerate(lines):
        stripped = line.strip()
        if not stripped or stripped.startswith(("#", "[")) or "=" not in stripped:
            continue
        comments = []
        cursor = index - 1
        while cursor >= 0 and lines[cursor].strip().startswith("#"):
            comments.append(lines[cursor].strip())
            cursor -= 1
        comment = "\n".join(reversed(comments))
        assert comments and CHINESE_TEXT.search(comment), (
            f"{path.name}:{index + 1} lacks a Chinese comment"
        )
        assert "用途：" in comment, f"{path.name}:{index + 1} comment lacks purpose"
        assert "可选值：" in comment, (
            f"{path.name}:{index + 1} comment lacks allowed values"
        )
        assert "默认值：" in comment, (
            f"{path.name}:{index + 1} comment lacks the current default"
        )


def test_pageindex_toml_assignments_have_chinese_comments() -> None:
    _assert_assignments_have_chinese_comments(PROJECT_ROOT / "pageindex.toml")


def test_dotenv_example_assignments_have_chinese_comments() -> None:
    _assert_assignments_have_chinese_comments(PROJECT_ROOT / ".env.example")


def test_dotenv_example_keeps_secrets_empty() -> None:
    values = dotenv_values(PROJECT_ROOT / ".env.example", interpolate=False)

    assert {key: values.get(key) for key in SECRET_ENV_KEYS} == {
        key: "" for key in SECRET_ENV_KEYS
    }


def test_dotenv_example_contains_current_non_secret_defaults() -> None:
    values = dotenv_values(PROJECT_ROOT / ".env.example", interpolate=False)

    assert values["PAGEINDEX_CONFIG_FILE"] == "pageindex.toml"
    assert values["PAGEINDEX_AGENT_PROFILE"] == "gpt"
    assert values["PAGEINDEX_AGENT_MODEL"] == "gpt-5.5"
    assert values["PAGEINDEX_PDF_PARSER"] == "native"
    assert values["PAGEINDEX_EMBEDDING_PROVIDER"] == "ollama"
    assert values["PAGEINDEX_RERANKER_PROVIDER"] == "huggingface"
    assert values["PAGEINDEX_RERANKER_REQUIRED"] == "true"
    assert values["PAGEINDEX_ALLOW_DEGRADED"] == "false"


def test_pageindex_environment_example_is_small_and_machine_scoped() -> None:
    path = PROJECT_ROOT / ".env.pageindex.example"
    values = dotenv_values(path, interpolate=False)

    assert set(values) == PAGEINDEX_ENV_EXAMPLE_KEYS
    assert not any(key.startswith("PAGEINDEX_AGENT_") for key in values)
    assert not any(key.startswith("PAGEINDEX_LLM_") for key in values)
    assert values["OPENAI_API_KEY"] == ""
    assert values["DEEPSEEK_API_KEY"] == ""
    assert values["HF_TOKEN"] == ""


def test_project_toml_covers_all_effective_backend_defaults() -> None:
    raw = tomllib.loads((PROJECT_ROOT / "pageindex.toml").read_text(encoding="utf-8"))
    configured = _flatten_pageindex_config(raw["pageindex"])
    defaults = BackendSettings().to_dict()

    assert set(defaults) - set(configured) == INTERNAL_BACKEND_FIELDS
    assert configured["search_title_weight"] == 3
    assert configured["search_title_path_weight"] == 2
    assert configured["search_candidate_multiplier"] == 5
    assert configured["search_candidate_min"] == 50
    assert configured["search_snippet_max_chars"] == 1000
    assert configured["search_snippet_max_fragments"] == 2
