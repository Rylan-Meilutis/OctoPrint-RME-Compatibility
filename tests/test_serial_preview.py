"""Serial G-code compatibility and bucket gate, without a real printer."""
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call
from urllib.parse import unquote

import pytest

import test_tool_review
from octoprint_rme_compatibility import serial_preview
from octoprint_rme_compatibility.protocol import parse_line


GCODE = """; filament_type = ASA;PLA;ABS
; filament used [mm] = 12,0,19
; total toolchanges = 275
N6 M115 U9.3.0*42
M862.3 P"COREONELINDX" ; machine
M862.4 P9.2.0
M862.6 P"INDX lock"
M862.1 T2 P0.4 A1 F1
G28
T0
G1 E20
"""


def make(tmp_path, count=3, code=GCODE, wastebin=False):
    p = test_tool_review.ToolReview().plugin()
    p._toolmap_hold_active = False
    p._preflight_gate_started = True
    p._state.update(prompt=None)
    p._state["machine"]["logical_tools"] = count
    p._state["session"].update(preflight=1, serial_prepare=1, tool_review=1, printer_state="IDLE")
    p._state["session"]["wastebin"] = int(wastebin)
    p._settings.values["prompt_toolmap_on_print"] = True
    p._settings.values["toolmap_timeout_seconds"] = 0
    p._startup_exchange = Mock(return_value=True)
    f = tmp_path / "part.gcode"
    f.write_text(code)
    p._file_manager = SimpleNamespace(path_on_disk=lambda origin, path: str(f))
    p._preflight_file_info = {"origin": "local", "path": "part.gcode"}
    p._printer.get_current_data = lambda: {"job": {"file": p._preflight_file_info}}
    p._prepare_toolmap_prompt(record_preflight=True)
    return p


def receive(p, job, fields):
    p._handle_record(parse_line("RME_PREFLIGHT id=%d %s" % (job, fields)))


def test_only_preview_declarations_are_sent_in_order(tmp_path):
    p = make(tmp_path)
    job = p._serial_preview["id"]
    assert p._printer.holds == [True]
    assert p._printer.command_batches == [
        ["@RME PREFLIGHT BEGIN id=%d count=5 used=5 mapping=1 changes=275" % job]]
    receive(p, job, "state=loading next=0")
    batch = p._printer.command_batches[-1]
    assert batch[-1] == "@RME PREFLIGHT SHOW id=%d" % job
    assert [unquote(c.split("data=")[1]) for c in batch[:-1]] == [
        "M115 U9.3.0", 'M862.3 P"COREONELINDX"', "M862.4 P9.2.0",
        'M862.6 P"INDX lock"', "M862.1 T2 P0.4 A1 F1"]
    assert all(";" not in c and "*" not in c for c in batch)
    receive(p, job, "state=loading next=0")
    assert len(p._printer.command_batches) == 2


def test_lcd_and_web_decisions_share_hold_and_reject_stale_answers(tmp_path):
    p = make(tmp_path)
    job = p._serial_preview["id"]
    receive(p, job, 'state=warning reason="Wrong printer model; Old firmware"')
    old = dict(id=job, stage="warning", action="print")
    assert "Wrong printer model" in p._state["prompt"]["message"]
    p._handle_record(parse_line("RME_PROMPT none"))
    assert p._state["prompt"]["kind"] == "preflight"
    p._respond_preflight(old)
    assert p._printer.forced_commands[-1][0].endswith("stage=warning action=print")
    receive(p, job, "state=bucket fill=450.5 capacity=500 projected=90 threshold=480")
    assert "450.5" in p._state["prompt"]["message"]
    with pytest.raises(ValueError):
        p._respond_preflight(old)
    with pytest.raises(ValueError):
        p._apply_toolmap({}, False, release_hold=True)
    receive(p, job + 1, "state=ready")
    assert p._state["prompt"]["stage"] == "bucket"
    receive(p, job, "state=parking")
    with pytest.raises(ValueError):
        p._respond_preflight(dict(id=job, stage="parking", action="done"))
    receive(p, job, "state=empty")
    p._respond_preflight(dict(id=job, stage="empty", action="done"))
    assert p._printer.holds == [True]
    receive(p, job, "state=ready")
    assert p._state["prompt"]["kind"] == "toolmap"
    assert p._state["prompt"]["review_id"] == job
    assert p._printer.command_batches[-1][0].endswith("checked=1")
    assert p._printer.holds == [True]
    assert not p._startup_exchange.called


@pytest.mark.parametrize("count,code", [(1, "G28\n"), (3, "; skip-rme-toolmapping\n" + GCODE)])
def test_no_mapper_still_checks_and_prepares_once(tmp_path, count, code):
    p = make(tmp_path, count, code)
    job = p._serial_preview["id"]
    assert "mapping=0" in p._printer.command_batches[0][0]
    receive(p, job, "state=update version=9.3.0")
    assert p._state["prompt"]["actions"] == ["continue"]
    receive(p, job, "state=ready")
    receive(p, job, "state=ready")
    assert p._startup_exchange.call_args_list == [call("PREPARE", job), call("RELEASE", job)]
    assert p._printer.holds == [True, False]
    assert p._printer.command_batches[-1] == ["M75"]


def test_fatal_and_cancel_cannot_release_job(tmp_path):
    p = make(tmp_path)
    job = p._serial_preview["id"]
    receive(p, job, 'state=fatal reason="Firmware too old"')
    assert p._state["prompt"]["actions"] == ["abort"]
    with pytest.raises(ValueError):
        p._respond_preflight(dict(id=job, stage="fatal", action="print"))
    receive(p, job, "state=cancelled")
    assert p._printer.cancel_calls == [None]
    assert p._printer.holds == [True]
    p._release_toolmap_hold()
    receive(p, job, "state=ready")
    assert not p._startup_exchange.called
    assert p._state["prompt"] is None
    assert p._printer.forced_commands[-1][0] == "@RME PREFLIGHT CANCEL id=%d" % job


def test_scan_bounds_and_tail(tmp_path):
    f = tmp_path / "part.gcode"
    f.write_text("M486 S0\n" * 240 + "M862.4 P9.2.0\n" + "G1 Y0\n" * 200000
                 + "M115 U10.0.0\n; total tool changes: 38\n; filament used [g] = 0,7,0\n")
    meta = serial_preview.read_preview(f, 3)
    assert meta == dict(used=2, changes=38, declarations=["M862.4%20P9.2.0"])


def test_long_thumbnail_and_cold_tool_index(tmp_path):
    code = "\ufeff; thumbnail begin\n" + ("; " + "a" * 64 + "\n") * 18000
    code += 'M862.3 P "COREONEINDX"\nT0\nT0\nP0\nT2\nT0\n'
    p = make(tmp_path, code=code, wastebin=True)
    assert p._printer.command_batches[0][0].endswith("count=1 used=5 mapping=0 changes=2")
    assert unquote(p._serial_preview["preview"]["declarations"][0]) == 'M862.3 P "COREONEINDX"'


def test_index_includes_tools_first_used_after_the_preview_window(tmp_path):
    code = "T0\n" + "G1 X10\n" * 240 + "T2\nT2\nT0\n"
    p = make(tmp_path, code=code, wastebin=True)
    assert p._printer.command_batches[0][0].endswith("count=0 used=5 mapping=0 changes=2")


def test_late_ready_during_cancel_cannot_start_file(tmp_path):
    p = make(tmp_path, count=1, code="G28\n")
    job = p._serial_preview["id"]
    receive(p, job, "state=cancelled")
    receive(p, job, "state=ready")
    assert p._printer.cancel_calls == [None]
    assert not p._startup_exchange.called
    assert p._printer.holds == [True]


def test_mapped_warning_is_not_another_bucket_approval(tmp_path):
    p = make(tmp_path)
    job = p._serial_preview["id"]
    receive(p, job, "state=ready")
    p._handle_tool_review(dict(id=job, state="editing"))
    receive(p, job, 'state=mapped_warning reason="Nozzle diameter mismatch"')
    with pytest.raises(ValueError):
        p._respond_preflight(dict(id=job, stage="warning", action="print"))
    assert "Nozzle diameter mismatch" in p._state["prompt"]["message"]
    p._respond_preflight(dict(id=job, stage="mapped_warning", action="print"))
    receive(p, job, "state=ready")
    assert p._state["prompt"]["review_id"] == job
    assert p._printer.holds == [True]
    assert not p._startup_exchange.called


def test_no_response_vs_operator_wait(tmp_path):
    p = make(tmp_path)
    job = p._serial_preview["id"]
    for _ in range(10):
        receive(p, job, 'state=warning reason="Missing required feature"')
        p._poll_preflight(p._serial_preview)
    assert not p._printer.cancel_calls
    for _ in range(10):
        p._poll_preflight(p._serial_preview)
    assert p._printer.cancel_calls == [None]
    assert p._printer.holds == [True]
