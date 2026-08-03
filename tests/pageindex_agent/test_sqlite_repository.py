from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

from pageindex_agent.infrastructure.sqlite_repository import SQLiteConversationRepository


def test_repository_supports_streamlit_rerun_threads(tmp_path):
    repository = SQLiteConversationRepository(tmp_path / "agent.db")
    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            futures = [
                executor.submit(repository.create_conversation, f"Research {index}")
                for index in range(4)
            ]
            conversations = [future.result() for future in futures]

        assert {item.title for item in conversations} == {
            "Research 0",
            "Research 1",
            "Research 2",
            "Research 3",
        }
        assert len(repository.list_conversations()) == 4
    finally:
        repository.close()
