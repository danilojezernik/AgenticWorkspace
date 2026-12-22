"""Chat model: items, JSON storage and restore after a restart."""
from agenticworkspace.chat.model import OUTPUT_MAX, Conversation, Item


def test_json_round_trip_keeps_all_items():
    c = Conversation(
        [
            Item("u1", "user", text="Živjo", at="10:15"),
            Item("t1", "text", text="**Zdravo**"),
            Item("th1", "thinking", text="razmislek"),
            Item("a1", "action", tool="Read", input={"file_path": "C:/p/x.py"}, state="ok", output="vsebina",
                 started=10.0, duration_s=2.5),
            Item("p1", "permission", tool="Bash", input={"command": "ls"}, state="allowed", text="Zaženi ls"),
            Item("q1", "question", tool="AskUserQuestion", input={"questions": []}, state="answered"),
            Item("n1", "note", text="Ustavljeno.", state="info"),
        ]
    )
    assert Conversation.from_json(c.to_json()).items == c.items


def test_invalid_json_gives_empty_chat():
    assert Conversation.from_json("{nič").items == []
    assert Conversation.from_json('{"a": 1}').items == []


def test_unknown_keys_are_ignored():
    c = Conversation.from_json('[{"id": "t1", "kind": "text", "text": "x", "novo": 5}]')
    assert c.items == [Item("t1", "text", text="x")]


def test_restore_interrupts_running_action():
    c = Conversation.from_json(Conversation([Item("a1", "action", tool="Bash", state="running")]).to_json())
    assert (c.items[0].state, c.items[0].output) == ("error", "Prekinjeno ob zaprtju aplikacije.")


def test_restore_stops_background_task():
    """A background command died with the Claude Code process when the app closed; finished stays finished."""
    c = Conversation.from_json(Conversation([Item("a1", "action", tool="Bash", state="ok", bg="running"),
                                             Item("a2", "action", tool="Bash", state="ok", bg="ok")]).to_json())
    assert [(i.state, i.bg) for i in c.items] == [("ok", "stopped"), ("ok", "ok")]


def test_restore_denies_pending_permission_and_question():
    c = Conversation.from_json(
        Conversation(
            [
                Item("p1", "permission", tool="Bash", state="pending"),
                Item("q1", "question", tool="AskUserQuestion", state="pending"),
                Item("p2", "permission", tool="Bash", state="allowed"),
            ]
        ).to_json()
    )
    assert [i.state for i in c.items] == ["denied", "denied", "allowed"]


def test_get_finds_by_id():
    c = Conversation()
    a = c.add(Item("a1", "action", tool="Read"))
    assert c.get("a1") is a
    assert c.get("x") is None


def test_output_max():
    assert OUTPUT_MAX == 20_000


def test_new_id_does_not_collide_after_restore_with_skipped_item():
    # an invalid item drops out → the list is shorter than the id numbers; "p" + len would give the existing "p2"
    c = Conversation.from_json('[{"id": "u0", "kind": "user"}, {"neveljaven": 1}, '
                               '{"id": "p2", "kind": "permission", "state": "allowed"}]')
    nid = c.new_id("p")
    assert nid.startswith("p") and nid not in {i.id for i in c.items}
