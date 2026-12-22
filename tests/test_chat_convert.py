"""Converting Agent SDK messages into the chat model (the messages are real dataclasses from claude_agent_sdk)."""
from claude_agent_sdk import (
    AssistantMessage,
    ResultMessage,
    StreamEvent,
    SystemMessage,
    TaskNotificationMessage,
    TaskProgressMessage,
    TaskStartedMessage,
    TaskUpdatedMessage,
    TextBlock,
    ThinkingBlock,
    ToolResultBlock,
    ToolUseBlock,
    UserMessage,
)

from agenticworkspace.chat.convert import Converter
from agenticworkspace.chat.model import OUTPUT_MAX, Conversation


def _clock(*times: float):
    it = iter(times)
    return lambda: next(it)


def _delta(text: str, parent: str | None = None) -> StreamEvent:
    ev = {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": text}}
    return StreamEvent(uuid="u", session_id="s1", event=ev, parent_tool_use_id=parent)


def _asist(*blocks, parent: str | None = None, error=None) -> AssistantMessage:
    return AssistantMessage(content=list(blocks), model="claude-haiku-5-5", parent_tool_use_id=parent, error=error)


def _result(**kw) -> ResultMessage:
    d = {"subtype": "success", "duration_ms": 1, "duration_api_ms": 1, "is_error": False, "num_turns": 1,
         "session_id": "s1", "terminal_reason": "completed"}
    d.update(kw)
    return ResultMessage(**d)


def test_deltas_then_final_text_give_one_item():
    conv = Conversation()
    cv = Converter(conv)
    cv.feed(_delta("Zdra"))
    cv.feed(_delta("vo"))
    assert [(i.kind, i.text) for i in conv.items] == [("text", "Zdravo")]
    cv.feed(_asist(TextBlock("Zdravo")))
    assert [(i.kind, i.text) for i in conv.items] == [("text", "Zdravo")]


def test_text_after_tool_is_new_item():
    conv = Conversation()
    cv = Converter(conv, clock=_clock(1.0, 2.0))
    cv.feed(_delta("Najprej"))
    cv.feed(_asist(TextBlock("Najprej")))
    cv.feed(_asist(ToolUseBlock("tu1", "Read", {"file_path": "x"})))
    cv.feed(_delta("Potem"))
    assert [i.kind for i in conv.items] == ["text", "action", "text"]
    assert conv.items[-1].text == "Potem"


def test_tool_and_result_close_action():
    conv = Conversation()
    cv = Converter(conv, clock=_clock(10.0, 12.0))
    cv.feed(_asist(ToolUseBlock("tu1", "Read", {"file_path": "C:/p/x.py"})))
    a = conv.get("tu1")
    assert (a.kind, a.tool, a.state, a.started) == ("action", "Read", "running", 10.0)
    cv.feed(UserMessage(content=[ToolResultBlock("tu1", "x")]))
    assert (a.state, a.output, a.duration_s) == ("ok", "x", 2.0)


def test_tool_error():
    conv = Conversation()
    cv = Converter(conv, clock=_clock(1.0, 1.5))
    cv.feed(_asist(ToolUseBlock("tu1", "Bash", {"command": "false"})))
    cv.feed(UserMessage(content=[ToolResultBlock("tu1", [{"type": "text", "text": "a"}, {"type": "text", "text": "b"}],
                                                 is_error=True)]))
    a = conv.get("tu1")
    assert (a.state, a.output) == ("error", "a\nb")


def test_long_output_shortened():
    conv = Conversation()
    cv = Converter(conv, clock=_clock(1.0, 2.0))
    cv.feed(_asist(ToolUseBlock("tu1", "Bash", {"command": "x"})))
    cv.feed(UserMessage(content=[ToolResultBlock("tu1", "y" * (OUTPUT_MAX + 500))]))
    out = conv.get("tu1").output
    assert out.endswith(" … (skrajšano)")
    assert len(out) <= OUTPUT_MAX + len(" … (skrajšano)")


def test_init_da_session_id_in_model():
    ch = Converter(Conversation()).feed(
        SystemMessage(subtype="init", data={"session_id": "s9", "model": "claude-haiku-5-5"})
    )
    assert (ch.session_id, ch.model, ch.turn_done) == ("s9", "claude-haiku-5-5", False)


def test_result_ends_reply_and_interrupts_running():
    conv = Conversation()
    cv = Converter(conv, clock=_clock(1.0))
    cv.feed(_asist(ToolUseBlock("tu1", "Bash", {"command": "x"})))
    ch = cv.feed(_result())
    assert (ch.turn_done, ch.session_id) == (True, "s1")
    a = conv.get("tu1")
    assert (a.state, a.output) == ("error", "Prekinjeno.")
    assert "tu1" in ch.items


def test_interrupt_gives_stopped_note():
    conv = Conversation()
    Converter(conv).feed(_result(is_error=True, subtype="error_during_execution", terminal_reason="aborted_tools",
                                   errors=["[ede_diagnostic] result_type=user"]))
    assert [(i.kind, i.state, i.text) for i in conv.items] == [("note", "info", "Ustavljeno.")]


def test_result_error_gives_note():
    conv = Conversation()
    Converter(conv).feed(_result(is_error=True, errors=["Prekoračen čas"]))
    assert [(i.kind, i.state, i.text) for i in conv.items] == [("note", "error", "Napaka: Prekoračen čas")]


def test_logged_out_gives_readable_note():
    conv = Conversation()
    cv = Converter(conv)
    cv.feed(_asist(TextBlock("Not logged in"), error="authentication_failed"))
    cv.feed(_result(is_error=True, result="Not logged in"))
    notes = [i for i in conv.items if i.kind == "note"]
    assert [(n.state, n.text) for n in notes] == [
        ("error", "Claude Code ni prijavljen. V terminalu zaženite »claude« in se prijavite.")
    ]


def test_session_note_does_not_silence_next_reply_error():
    """A note about a missing Claude Code (session, no `ResultMessage`) must not silence the next reply's error."""
    conv = Conversation()
    cv = Converter(conv)
    cv.note("Claude Code ni najden.")
    cv.feed(_asist(TextBlock("Not logged in"), error="authentication_failed"))
    cv.feed(_result(is_error=True, result="Not logged in"))
    assert [n.text for n in conv.items if n.kind == "note"] == [
        "Claude Code ni najden.",
        "Claude Code ni prijavljen. V terminalu zaženite »claude« in se prijavite.",
    ]


def test_subagent_ignored():
    conv = Conversation()
    cv = Converter(conv, clock=_clock(1.0))
    cv.feed(_delta("pod", parent="x"))
    cv.feed(_asist(TextBlock("pod"), ToolUseBlock("tu9", "Read", {}), parent="x"))
    cv.feed(UserMessage(content=[ToolResultBlock("tu9", "z")], parent_tool_use_id="x"))
    assert conv.items == []


def test_subagent_result_closes_main_thread_action():
    conv = Conversation()
    cv = Converter(conv, clock=_clock(1.0, 4.0))
    cv.feed(_asist(ToolUseBlock("tu1", "Task", {"description": "razišči"})))
    cv.feed(UserMessage(content=[ToolResultBlock("tu1", "končano")], parent_tool_use_id="tu1"))
    assert (conv.get("tu1").state, conv.get("tu1").output) == ("ok", "končano")


def test_thinking_and_empty_thinking():
    conv = Conversation()
    cv = Converter(conv)
    cv.feed(_asist(ThinkingBlock("", "sig")))
    cv.feed(_asist(ThinkingBlock("Premislim.", "sig")))
    assert [(i.kind, i.text) for i in conv.items] == [("thinking", "Premislim.")]


def test_question_is_not_action():
    conv = Conversation()
    cv = Converter(conv, clock=_clock(1.0))
    cv.feed(_asist(ToolUseBlock("tu1", "AskUserQuestion", {"questions": []})))
    cv.feed(UserMessage(content=[ToolResultBlock("tu1", "odgovorjeno")]))
    assert conv.items == []


def test_changes_list_changed_ids():
    conv = Conversation()
    cv = Converter(conv, clock=_clock(1.0, 2.0))
    ch = cv.feed(_asist(TextBlock("a"), ToolUseBlock("tu1", "Read", {})))
    assert ch.items == [conv.items[0].id, "tu1"]
    assert cv.feed(_delta("b")).items == [conv.items[-1].id]


def test_note_returns_id():
    conv = Conversation()
    nid = Converter(conv).note("Claude Code ni nameščen.")
    assert (conv.get(nid).kind, conv.get(nid).state) == ("note", "error")


def test_ids_do_not_collide_with_restored():
    conv = Conversation()
    Converter(conv).feed(_delta("prvi"))
    conv2 = Conversation.from_json(conv.to_json())
    Converter(conv2).feed(_delta("drugi"))
    assert len({i.id for i in conv2.items}) == 2


def test_unknown_message_ignored():
    conv = Conversation()
    ch = Converter(conv).feed(SystemMessage(subtype="status", data={}))
    assert (conv.items, ch.items, ch.turn_done) == ([], [], False)


def test_abort_closes_running_and_adds_note():
    conv = Conversation()
    cv = Converter(conv, clock=_clock(1.0))
    cv.feed(_asist(ToolUseBlock("tu1", "Bash", {"command": "x"})))
    cv.feed(_delta("napol"))
    ch = cv.abort("Claude Code se je nepričakovano ustavil.")
    assert (conv.get("tu1").state, conv.get("tu1").output) == ("error", "Prekinjeno.")
    assert (conv.items[-1].kind, conv.items[-1].state, conv.items[-1].text) == \
        ("note", "error", "Claude Code se je nepričakovano ustavil.")
    assert "tu1" in ch.items and conv.items[-1].id in ch.items
    cv.feed(_delta("novo"))
    assert conv.items[-1].text == "novo"


def test_new_item_after_restore_does_not_collide_with_existing():
    conv = Conversation.from_json('[{"id": "u0", "kind": "user"}, {"neveljaven": 1}, '
                                  '{"id": "t2", "kind": "text", "text": "staro"}]')
    Converter(conv).feed(AssistantMessage(content=[TextBlock("novo")], model="m"))
    assert len({i.id for i in conv.items}) == 3
    assert conv.get("t2").text == "staro"


# --- background tasks (command, subagent, monitor) ----------------------------------------------------------------
def _system(cls, **kw):
    """A task system message as the SDK parses it (`data` = the raw record)."""
    data = {"type": "system", **kw.pop("data", {})}
    return cls(subtype=kw.pop("subtype"), data=data, **kw)


def _started(task_id="b1", tool_use_id="tu1", background=True, tip="local_bash", description="ping"):
    return _system(TaskStartedMessage, subtype="task_started", task_id=task_id, description=description, uuid="u",
                   session_id="s1", tool_use_id=tool_use_id, task_type=tip, data={"is_backgrounded": background})


def _notification(task_id="b1", status="completed", summary="Background command completed (exit code 0)"):
    return _system(TaskNotificationMessage, subtype="task_notification", task_id=task_id, status=status,
                   output_file="x.output", summary=summary, uuid="u", session_id="s1", tool_use_id="tu1")


def _bg_list(*tasks):
    return SystemMessage(subtype="background_tasks_changed", data={"tasks": list(tasks)})


def test_background_command_marks_action_until_end():
    conv = Conversation()
    cv = Converter(conv, clock=_clock(1.0, 2.0, 3.0, 9.0))
    cv.feed(_asist(ToolUseBlock("tu1", "Bash", {"command": "ping", "run_in_background": True})))
    ch = cv.feed(_started())
    assert (ch.tasks, ch.items, conv.get("tu1").bg) == (True, ["tu1"], "running")
    cv.feed(UserMessage(content=[ToolResultBlock("tu1", "Command running in background with ID: b1")]))
    assert (conv.get("tu1").state, conv.get("tu1").bg) == ("ok", "running")
    (t,) = cv.tasks.values()
    assert (t.kind, t.background, t.status, t.started) == ("local_bash", True, "running", 2.0)
    ch = cv.feed(_notification())
    assert (ch.tasks, ch.items, conv.get("tu1").bg) == (True, ["tu1"], "ok")
    assert (t.status, t.ended, t.summary) == ("ok", 9.0, "Background command completed (exit code 0)")


def test_final_task_updated_without_notification_and_unknown_status():
    conv = Conversation()
    cv = Converter(conv, clock=_clock(1.0, 2.0, 3.0))
    cv.feed(_asist(ToolUseBlock("tu1", "Bash", {"command": "ping"})))
    cv.feed(_started())
    ch = cv.feed(_system(TaskUpdatedMessage, subtype="task_updated", task_id="b1", patch={"status": "running"},
                         status="running"))
    assert (ch.tasks, conv.get("tu1").bg) == (False, "running")       # a non-final status changes nothing
    cv.feed(_system(TaskUpdatedMessage, subtype="task_updated", task_id="b1", patch={"status": "killed"},
                    status="killed"))
    assert conv.get("tu1").bg == "stopped"
    cv.feed(_notification(status="stopped", summary="ustavljen"))     # a late notice keeps the final status
    assert (cv.tasks["b1"].status, cv.tasks["b1"].summary) == ("stopped", "ustavljen")


def test_foreground_subagent_is_not_background_but_has_progress():
    conv = Conversation()
    cv = Converter(conv, clock=_clock(1.0, 2.0))
    cv.feed(_asist(ToolUseBlock("tu1", "Agent", {"description": "Preglej"})))
    cv.feed(_started(tip="local_agent", background=False, description="Preglej"))
    ch = cv.feed(_system(TaskProgressMessage, subtype="task_progress", task_id="b1", description="Preglej",
                         usage={"total_tokens": 10, "tool_uses": 3, "duration_ms": 5}, uuid="u", session_id="s1",
                         tool_use_id="tu1", last_tool_name="Grep"))
    t = cv.tasks["b1"]
    assert (ch.tasks, t.background, t.last_tool, t.tool_uses, conv.get("tu1").bg) == (True, False, "Grep", 3, "")


def test_bg_list_adds_unknown_and_ends_vanished():
    conv = Conversation()
    cv = Converter(conv, clock=_clock(6.0))
    ch = cv.feed(_bg_list({"task_id": "m1", "task_type": "monitor_mcp", "description": "Spremljam dnevnik",
                          "start_time": 1796734244000}))
    t = cv.tasks["m1"]
    assert (ch.tasks, t.background, t.status, t.started, t.description) == \
        (True, True, "running", 1796734244.0, "Spremljam dnevnik")
    cv.feed(_bg_list())                  # vanished from the list without a notification: no longer running
    assert (t.status, t.ended) == ("ok", 6.0)


def test_process_end_stops_running_tasks():
    conv = Conversation()
    cv = Converter(conv, clock=_clock(1.0, 2.0, 3.0))
    cv.feed(_asist(ToolUseBlock("tu1", "Bash", {"command": "npm run dev"})))
    cv.feed(_started())
    ch = cv.end_tasks()
    assert (ch.tasks, ch.items, conv.get("tu1").bg, cv.tasks["b1"].status) == (True, ["tu1"], "stopped",
                                                                                 "stopped")
    assert cv.end_tasks().tasks is False        # nothing runs any more


def test_late_final_message_corrects_inferred_outcome():
    """Vanished from the list → "ok" is only a guess; a "failed" reported later wins (the end time stays the first)."""
    conv = Conversation()
    cv = Converter(conv, clock=_clock(1.0, 2.0, 7.0))
    cv.feed(_asist(ToolUseBlock("tu1", "Bash", {"command": "npm test"})))
    cv.feed(_started())
    cv.feed(_bg_list())
    assert (conv.get("tu1").bg, cv.tasks["b1"].ended) == ("ok", 7.0)
    ch = cv.feed(_notification(status="failed", summary="exit code 1"))
    assert (ch.items, conv.get("tu1").bg, cv.tasks["b1"].ended) == (["tu1"], "error", 7.0)
    cv.feed(_notification(status="completed"))           # another final message changes nothing any more
    assert conv.get("tu1").bg == "error"


def test_start_in_seconds_or_milliseconds():
    cv = Converter(Conversation())
    cv.feed(_bg_list({"task_id": "a", "start_time": 1796734244895}, {"task_id": "b", "start_time": 1796734244}))
    assert (cv.tasks["a"].started, cv.tasks["b"].started) == (1796734244.895, 1796734244.0)
