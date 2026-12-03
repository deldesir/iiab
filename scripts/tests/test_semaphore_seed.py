"""The task console's seed: the box questions are lists built from the inventory, so a box is
told apart by its id, its alias or its business, and each task offers what its script takes."""
import importlib.util
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "fleet-install" / "semaphore-seed.py"
spec = importlib.util.spec_from_file_location("semaphore_seed", SCRIPT)
seed = importlib.util.module_from_spec(spec)
spec.loader.exec_module(seed)                           # importing it touches no console: the work is in main()

INV = {"boxes": [{"id": "box-002", "alias": "shop", "business": "Shop SA", "role": "till"},
                 {"id": "box-000", "alias": "desk", "business": "Fleet hub (home)", "role": "hub", "local": True},
                 {"id": "box-001", "alias": "quiet", "business": "Quiet Ltd", "status": "paused"}]}


def questions(inv):
    return {name: {v["name"]: v for v in vars_} for name, _, _, vars_ in seed.templates(inv)}


def test_a_box_is_listed_by_id_alias_and_business_in_id_order_and_a_paused_one_says_so():
    assert seed.box_choices(INV) == [{"name": "box-000 · desk (Fleet hub (home))", "value": "box-000"},
                                     {"name": "box-001 · quiet (Quiet Ltd) — paused", "value": "box-001"},
                                     {"name": "box-002 · shop (Shop SA)", "value": "box-002"}]
    assert seed.box_choices({"boxes": [{"id": "box-009"}]}) == [{"name": "box-009 · box-009 (no business recorded)", "value": "box-009"}]


def test_every_box_question_is_a_list_and_each_task_offers_what_its_script_takes():
    q = questions(INV)
    boxes = {n: q[n]["BOX"] for n in q if "BOX" in q[n]}
    assert sorted(boxes) == ["Fleet · app on a box", "Fleet · check", "Fleet · manifest capture", "Fleet · preflight", "Fleet · reboot", "Fleet · resume", "Fleet · suspend", "Fleet · upgrade", "IIAB · run role"]
    assert all(v["type"] == "enum" and v["target"] == "env" and v["title"] in ("Box", "From box") for v in boxes.values())
    ids = ["box-000", "box-001", "box-002"]
    for name in ("Fleet · check", "Fleet · preflight", "Fleet · upgrade"):            # empty = every box, as the wrapper reads it
        assert boxes[name]["values"][0] == {"name": "every box, in canary order", "value": ""} and not boxes[name]["required"]
        assert [c["value"] for c in boxes[name]["values"][1:]] == ids
    assert boxes["Fleet · reboot"]["values"][0]["value"] == "all" and boxes["Fleet · reboot"]["required"]       # the word reboot.sh takes
    for name in ("Fleet · suspend", "Fleet · resume", "Fleet · app on a box"):          # one box, nothing else
        assert [c["value"] for c in boxes[name]["values"]] == ids and boxes[name]["required"]
    for name in ("IIAB · run role", "Fleet · manifest capture"):                       # the hub by default, by its own entry
        assert boxes[name]["default_value"] == "box-000" and [c["value"] for c in boxes[name]["values"]] == ids and boxes[name]["required"]
    assert all(v["target"] == "env" for t in q.values() for v in t.values())
    assert q["Fleet · reboot"]["NOW"]["default_value"] == "no" and q["Fleet · digest"]["SEND"]["type"] == ""   # the other questions as they were


def test_before_the_first_box_the_lists_still_name_the_hub_and_the_whole_fleet():
    q = questions({"boxes": []})
    assert q["IIAB · run role"]["BOX"]["values"] == [{"name": "hub (this machine)", "value": "hub"}] and q["IIAB · run role"]["BOX"]["default_value"] == "hub"
    assert q["Fleet · check"]["BOX"]["values"] == [{"name": "every box, in canary order", "value": ""}]
    assert q["Fleet · suspend"]["BOX"]["values"] == []


CAT = {"services": {"erp": {"title": "ERP core", "kind": "box", "maturity": "ready"},
                    "notes": {"title": "Second brain", "kind": "box", "maturity": "on-request", "switches": {"siyuan_install": True, "siyuan_enabled": True}, "role": "siyuan"},
                    "admin-console": {"title": "The console", "kind": "box", "maturity": "on-request", "switches": {"admin_console_install": True}}}}


def test_the_service_question_lists_the_catalog_rows_the_apps_command_can_switch():
    q = {name: {v["name"]: v for v in vars_} for name, _, _, vars_ in seed.templates(INV, CAT)}["Fleet · app on a box"]
    assert q["SERVICE"]["type"] == "enum" and q["SERVICE"]["required"]
    assert q["SERVICE"]["values"] == [{"name": "admin-console · The console (on-request)", "value": "admin-console"},
                                      {"name": "notes · Second brain (on-request)", "value": "notes"}]       # rows with switches only, in id order
    assert [c["value"] for c in q["ACTION"]["values"]] == ["enable", "disable"] and q["ACTION"]["default_value"] == "enable"
    assert q["ANYWAY"]["default_value"] == "no" and q["ANYWAY"]["type"] == ""
    assert seed.service_choices({"services": {}}) == [] and seed.read_catalog(Path("/nonexistent/catalog.yml")) == {"services": {}}
    without = {name: {v["name"]: v for v in vars_} for name, _, _, vars_ in seed.templates(INV)}["Fleet · app on a box"]
    assert without["SERVICE"]["values"] == []                                                # no catalog yet: the list is empty, not absent


def test_the_inventory_is_read_as_written_and_may_be_absent(tmp_path):
    assert seed.read_inventory(tmp_path / "none.yml") == {"boxes": []}
    (tmp_path / "fleet.yml").write_text("defaults: {lease_days: 90}\nboxes:\n- id: box-003\n  alias: three\n  business: Three SA\n")
    assert seed.read_inventory(tmp_path / "fleet.yml")["boxes"][0]["alias"] == "three"
