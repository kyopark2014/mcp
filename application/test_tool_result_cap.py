"""Unit tests for Codex-style ToolMessage caps (head+tail, no summarize)."""

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

import langgraph_agent as lg


def test_truncate_under_limit_unchanged():
    text = "hello " * 100
    assert lg.truncate_middle_with_token_budget(text, max_tokens=10_000) == text
    assert lg.truncate_tool_result_text(text) == text


def test_truncate_middle_keeps_head_and_tail():
    # Unique head/tail markers around a large middle.
    head = "HEAD_START_" + ("A" * 200)
    mid = "MIDDLE_" + ("M" * 80_000)
    tail = ("Z" * 200) + "_TAIL_END"
    text = head + mid + tail
    out = lg.truncate_middle_with_token_budget(text, max_tokens=100)
    assert "Warning: truncated tool output" in out
    assert "tokens truncated" in out
    assert "HEAD_START_" in out
    assert "_TAIL_END" in out
    assert "MIDDLE_" not in out or out.index("HEAD_START_") < out.rindex("_TAIL_END")
    assert lg.approx_tokens_from_text(out) < lg.approx_tokens_from_text(text)
    # Retained body (excluding warning) should be near the budget; marker is outside.
    assert "… " not in out or "tokens truncated…" in out


def test_truncate_respects_token_budget_approx():
    text = "y" * 40_000  # ~10k tokens
    out = lg.truncate_middle_with_token_budget(text, max_tokens=50)
    # Marker/header add tokens, but retained utf8 payload targets ~50*4 bytes.
    body = out.split("\n", 1)[-1]
    # head+marker+tail; ensure clearly smaller than original.
    assert len(out.encode("utf-8")) < len(text.encode("utf-8"))
    assert "tokens truncated" in body


def test_cap_tool_messages_per_result_only():
    msgs = [
        HumanMessage(content="q"),
        ToolMessage(content="a" * 40_000, tool_call_id="t1", name="get_raw_text"),
        ToolMessage(content="b" * 40_000, tool_call_id="t2", name="get_raw_text"),
        AIMessage(content="ok"),
    ]
    capped = lg.cap_tool_messages(msgs, per_result_max_tokens=100)
    tool_msgs = [m for m in capped if isinstance(m, ToolMessage)]
    assert len(tool_msgs) == 2
    for m in tool_msgs:
        assert "tokens truncated" in m.content
        assert "Warning: truncated tool output" in m.content
    # No turn-aggregate exhaustion: both results are truncated independently.
    assert not any("budget exhausted" in m.content for m in tool_msgs)


def test_cap_later_turn_not_starved():
    """Without turn budget, later-turn tool bodies are never wiped by earlier turns."""
    turn2_body = "important later-turn facts " * 20
    msgs = [
        HumanMessage(content="q1"),
        ToolMessage(content="a" * 40_000, tool_call_id="t1", name="get_raw_text"),
        ToolMessage(content="b" * 40_000, tool_call_id="t2", name="get_raw_text"),
        AIMessage(content="a1"),
        HumanMessage(content="q2"),
        ToolMessage(
            content=turn2_body, tool_call_id="t5", name="context_kb_retrieve"
        ),
        AIMessage(content="a2"),
    ]
    capped = lg.cap_tool_messages(msgs, per_result_max_tokens=10_000)
    turn2_tool = next(
        m for m in capped if isinstance(m, ToolMessage) and m.tool_call_id == "t5"
    )
    assert turn2_tool.content == turn2_body


def test_cap_tool_node_result_dict():
    result = {
        "messages": [
            ToolMessage(content="z" * 50_000, tool_call_id="tid"),
        ],
        "artifacts": [],
    }
    out = lg._cap_tool_node_result(result)
    content = out["messages"][0].content
    assert "tokens truncated" in content
    assert lg.approx_tokens_from_text(content) < lg.approx_tokens_from_text("z" * 50_000)
    assert out["artifacts"] == []


def test_list_content_normalized():
    msg = ToolMessage(
        content=[{"type": "text", "text": "p" * 40_000}],
        tool_call_id="tid",
    )
    capped = lg.cap_tool_messages([msg], per_result_max_tokens=80)
    assert isinstance(capped[0].content, str)
    assert "tokens truncated" in capped[0].content


def test_no_llm_summarize_path():
    assert not hasattr(lg, "_llm_summarize_tool_chunk")
    assert not hasattr(lg, "summarize_oversized_tool_result")
    assert not hasattr(lg, "_reduce_tool_result_text")
    assert not hasattr(lg, "_chunk_text_for_summary")


def test_legacy_per_result_max_chars_alias():
    msg = ToolMessage(content="x" * 20_000, tool_call_id="t1")
    # 400 chars → ~100 tokens
    capped = lg.cap_tool_messages([msg], per_result_max=400)
    assert "tokens truncated" in capped[0].content
