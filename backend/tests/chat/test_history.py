from app.chat.orchestrator import query_with_history
from app.schemas.chat import TextPart, UIMessage


def _message(role: str, text: str) -> UIMessage:
    return UIMessage(role=role, parts=[TextPart(text=text)])


def test_first_question_is_unchanged() -> None:
    assert query_with_history("AWS revenue in 2024?", []) == "AWS revenue in 2024?"


def test_follow_up_includes_earlier_turns() -> None:
    query = query_with_history(
        "What about 2023?",
        [_message("user", "AWS revenue in 2024?"), _message("assistant", "It was X [1].")],
    )
    assert "Analyst: AWS revenue in 2024?" in query
    assert query.endswith("Current question: What about 2023?")
