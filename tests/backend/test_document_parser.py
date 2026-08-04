from index_tree.domain.models import UploadedDocument
from index_tree.infrastructure import document_parser


def test_flash_stats_reexports_info_weight() -> None:
    from index_tree.flash.model import info_weight as model_info_weight
    from index_tree.flash.stats import info_weight as stats_info_weight

    assert stats_info_weight is model_info_weight


def test_empty_enrichment_model_disables_markdown_llm_steps(monkeypatch, tmp_path):
    captured = {}

    async def fake_md_to_tree(**kwargs):
        captured.update(kwargs)
        return {
            "doc_description": "",
            "line_count": 3,
            "structure": [
                {
                    "title": "Reporting deadlines",
                    "node_id": "0000",
                    "line_num": 1,
                    "text": "The annual report must be filed by 30 June.",
                    "nodes": [],
                }
            ],
        }

    monkeypatch.setattr(document_parser.markdown_tree, "md_to_tree", fake_md_to_tree)

    parser = document_parser.BackendDocumentParser(
        {"model": ""},
        environment={},
        checkpoint_root=tmp_path,
    )
    parsed = parser.parse(
        UploadedDocument(
            "reporting-deadlines.md",
            b"# Reporting deadlines\n\nThe annual report must be filed by 30 June.\n",
        ),
        doc_id="smoke-doc",
    )

    assert captured["if_add_node_summary"] == "no"
    assert captured["if_add_doc_description"] == "no"
    assert parsed.document["doc_description"] == ""
