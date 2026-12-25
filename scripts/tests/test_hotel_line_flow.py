"""The hotel line's flow only carries messages: its words and rules are the hotel app's."""
import json
from pathlib import Path

FLOW = json.loads((Path(__file__).parents[2] / "roles/rapidpro/files/hotel_line_flow.json").read_text())["flows"][0]
NODES = {node["uuid"]: node for node in FLOW["nodes"]}
ACTIONS = [action for node in FLOW["nodes"] for action in node["actions"]]


def test_every_exit_leads_somewhere_and_every_node_is_reached():
    ends = [exit_["destination_uuid"] for node in FLOW["nodes"] for exit_ in node["exits"] if exit_["destination_uuid"]]
    assert set(ends) <= set(NODES)
    assert set(NODES) == set(ends) | {FLOW["nodes"][0]["uuid"]}


def test_no_wait_is_without_an_end_and_none_outlives_the_conversation():
    waits = [node["router"]["wait"]["timeout"]["seconds"] for node in FLOW["nodes"] if "wait" in node.get("router", {})]
    assert sorted(waits) == [60, 300, 1800]
    assert max(waits) < FLOW["expire_after_minutes"] * 60


def test_the_address_and_the_key_come_from_the_workspace():
    (call,) = [action for action in ACTIONS if action["type"] == "call_webhook"]
    assert call["url"] == "@globals.hotel_line_url"
    assert call["headers"]["X-Booking-Key"] == "@globals.hotel_line_key"


def test_its_only_own_words_are_for_an_app_out_of_reach():
    texts = [action["text"] for action in ACTIONS if action["type"] == "send_msg"]
    assert len([text for text in texts if not text.startswith("@(")]) == 1
