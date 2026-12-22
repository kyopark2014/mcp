"""Unit tests for Codex-local conversation compaction (model-input only)."""

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

import langgraph_agent as lg


def _turn(q: str, tool_body: str, tool_id: str, answer: str) -> list:
    return [
        HumanMessage(content=q),
        AIMessage(
            content="",
            tool_calls=[
                {
                    "name": "get_raw_text",
                    "args": {},
                    "id": tool_id,
                    "type": "tool_call",
                }
            ],
        ),
        ToolMessage(content=tool_body, tool_call_id=tool_id, name="get_raw_text"),
        AIMessage(content=answer),
    ]


def test_approx_tokens_uses_utf8_bytes():
    # 4 ASCII bytes → 1 token; Korean is multi-byte.
    assert lg.approx_tokens_from_text("abcd") == 1
    assert lg.approx_tokens_from_text("한글") >= 1


def test_compact_under_trigger_returns_full_history():
    msgs = _turn("q1", "small", "t1", "a1") + _turn("q2", "small2", "t2", "a2")
    out, summary, through = lg.compact_messages_for_model(
        msgs,
        context_window=100_000,
        trigger_fraction=0.90,
        summarize=False,
    )
    assert out == msgs
    assert summary == ""
    assert through == 0


def test_compact_keeps_current_turn_tool_pairs_and_summary(monkeypatch):
    turns = []
    for i in range(5):
        turns.extend(
            _turn(
                f"user-question-{i}",
                ("BODY" + str(i)) * 4_000,
                f"t{i}",
                f"a{i}",
            )
        )

    monkeypatch.setattr(
        lg,
        "summarize_conversation_segment",
        lambda messages, *, prior_summary="", target_chars=8_000: (
            f"checkpoint covering {len(messages)} msgs; prior={bool(prior_summary)}"
        ),
    )

    # Tiny window so estimate exceeds 90%.
    out, summary, through = lg.compact_messages_for_model(
        turns,
        context_window=2_000,
        trigger_fraction=0.90,
        retain_user_tokens=500,
        summarize=True,
    )

    assert summary.startswith("checkpoint covering")
    assert through > 0
    assert out[0].content.startswith(lg._CONVERSATION_SUMMARY_MARKER)

    # Current turn (last Human → end) kept verbatim with tool pair.
    assert any(
        isinstance(m, ToolMessage) and m.tool_call_id == "t4" for m in out
    )
    assert any(
        isinstance(m, AIMessage)
        and m.tool_calls
        and m.tool_calls[0]["id"] == "t4"
        for m in out
    )
    # Older tool results are not kept verbatim (absorbed into summary / dropped).
    assert not any(
        isinstance(m, ToolMessage) and m.tool_call_id == "t0" for m in out
    )

    humans = [
        m.content
        for m in out
        if isinstance(m, HumanMessage) and not lg._is_conversation_summary_message(m)
    ]
    assert humans[-1] == "user-question-4"
    # Retained older users may appear before current turn.
    assert "user-question-4" in humans


def test_compact_incremental_folds_only_new_span(monkeypatch):
    calls = []

    def fake_summarize(messages, *, prior_summary="", target_chars=8_000):
        calls.append((len(messages), prior_summary))
        return f"extended:{prior_summary or 'none'}:{len(messages)}"

    monkeypatch.setattr(lg, "summarize_conversation_segment", fake_summarize)

    base = []
    for i in range(3):
        base.extend(_turn(f"q{i}", "X" * 3_000, f"t{i}", f"a{i}"))

    out1, summary1, through1 = lg.compact_messages_for_model(
        base,
        context_window=1_500,
        trigger_fraction=0.90,
        retain_user_tokens=200,
        summarize=True,
    )
    assert through1 > 0
    assert calls

    grown = list(base)
    grown.extend(_turn("q3", "Y" * 3_000, "t3", "a3"))
    calls.clear()
    out2, summary2, through2 = lg.compact_messages_for_model(
        grown,
        prior_summary=summary1,
        prior_through=through1,
        context_window=1_500,
        trigger_fraction=0.90,
        retain_user_tokens=200,
        summarize=True,
    )
    assert through2 >= through1
    assert summary2.startswith("extended:")
    assert out2[0].content.startswith(lg._CONVERSATION_SUMMARY_MARKER)
    humans = [
        m.content
        for m in out2
        if isinstance(m, HumanMessage) and not lg._is_conversation_summary_message(m)
    ]
    assert humans[-1] == "q3"


def test_compact_fallback_without_summary_keeps_users_and_tail(monkeypatch):
    monkeypatch.setattr(
        lg, "summarize_conversation_segment", lambda *a, **k: None
    )
    msgs = []
    for i in range(4):
        msgs.extend(_turn(f"q{i}", "Z" * 2_500, f"t{i}", f"a{i}"))

    out, summary, through = lg.compact_messages_for_model(
        msgs,
        context_window=1_200,
        trigger_fraction=0.90,
        retain_user_tokens=300,
        summarize=True,
    )
    assert summary == ""
    assert through > 0
    # Current turn tools preserved.
    assert any(
        isinstance(m, ToolMessage) and m.tool_call_id == "t3" for m in out
    )
    humans = [
        m.content
        for m in out
        if isinstance(m, HumanMessage) and not lg._is_conversation_summary_message(m)
    ]
    assert humans[-1] == "q3"


def test_retain_recent_user_messages_newest_first_budget():
    msgs = [
        HumanMessage(content="old-" + ("a" * 400)),
        AIMessage(content="x"),
        HumanMessage(content="mid-" + ("b" * 400)),
        AIMessage(content="y"),
        HumanMessage(content="new-" + ("c" * 400)),
    ]
    retained = lg._retain_recent_user_messages(
        msgs, before_index=5, max_tokens=50
    )
    assert retained
    assert all(isinstance(m, HumanMessage) for m in retained)
    # Newest eligible user should be present; oldest may be dropped by budget.
    assert retained[-1].content.startswith("new-")


def test_get_model_context_window_defaults():
    assert lg.get_model_context_window("us.anthropic.claude-sonnet-4-5") == 200_000
    assert lg.get_model_context_window("us.anthropic.claude-sonnet-5") == 1_000_000
    assert lg.get_model_context_window("us.anthropic.claude-sonnet-5-6") == 1_000_000
    assert lg.get_model_context_window("us.anthropic.claude-opus-5-6") == 1_000_000
    assert lg.get_model_context_window("us.openai.gpt-5.6", "openai") == 272_000
