from __future__ import annotations

import json
from pathlib import Path

from hardware_formal_mcp.formal_embedded import validate_asam_a2l_text
from hardware_formal_mcp.kicad_eda import compute_ipc2221_external_imax, compute_microstrip_rf_metrics
from hardware_formal_mcp.server import handle_rpc


def test_mcp_initialize_and_tools_list() -> None:
    init_resp = handle_rpc({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
    assert init_resp is not None
    assert init_resp["result"]["serverInfo"]["name"] == "hardware-formal-mcp"

    list_resp = handle_rpc({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
    assert list_resp is not None
    tool_names = {t["name"] for t in list_resp["result"]["tools"]}
    assert "kicad_rf_and_pdn_audit" in tool_names
    assert "cbmc_formal_model_check" in tool_names
    assert "uds_isotp_virtual_can_verifier" in tool_names
    assert len(tool_names) == 12


def test_microstrip_rf_50ohm_4layer_stackup() -> None:
    res = compute_microstrip_rf_metrics(
        trace_width_mm=0.34,
        dielectric_h_mm=0.2104,
        er=4.4,
        trace_len_mm=14.0,
        target_z0_ohm=50.0,
        freq_ghz=2.44,
    )
    assert 46.0 <= res["calculated_z0_ohm"] <= 54.0
    assert res["vswr"] < 1.35
    assert res["rf_pass"] is True


def test_ipc2221_ampacity_scaling() -> None:
    i_narrow = compute_ipc2221_external_imax(width_mm=0.25, copper_oz=1.0, delta_t_c=10.0)
    i_wide = compute_ipc2221_external_imax(width_mm=1.00, copper_oz=1.0, delta_t_c=10.0)
    assert 0.5 < i_narrow < 1.5
    assert i_wide > i_narrow * 2.0


def test_asam_a2l_validator_roundtrip(tmp_path: Path) -> None:
    sample_a2l = """ASAP2_VERSION 1 71
/begin PROJECT DEMO_ECU "Reference Powertrain Project"
  /begin MODULE ENGINE_CTRL "Main Module"
    /begin COMPU_METHOD CM_RPM "" RAT_FUNC "%6.1" "rpm" COEFFS 0 4 0 0 0 1 /end COMPU_METHOD
    /begin CHARACTERISTIC REV_LIMIT "Max Engine Speed" VALUE 0x010000 UWORD 0 CM_RPM 0 9000 /end CHARACTERISTIC
    /begin MEASUREMENT ENGINE_SPEED "Current RPM" UWORD CM_RPM 0 0 0 9000 /end MEASUREMENT
  /end MODULE
/end PROJECT
"""
    parsed = validate_asam_a2l_text(sample_a2l, "demo.a2l")
    assert parsed["pass"] is True
    assert parsed["characteristics"] == 1
    assert parsed["measurements"] == 1
    assert parsed["compu_methods"] == 1

    a2l_file = tmp_path / "demo.a2l"
    a2l_file.write_text(sample_a2l, encoding="utf-8")
    rpc = handle_rpc(
        {
            "jsonrpc": "2.0",
            "id": 9,
            "method": "tools/call",
            "params": {"name": "asam_a2l_validator", "arguments": {"target_path": str(a2l_file)}},
        }
    )
    assert rpc is not None
    payload = json.loads(rpc["result"]["content"][0]["text"])
    assert payload["status"] == "PASS"
