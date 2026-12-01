#!/usr/bin/env python3
"""JSON-RPC 2.0 stdio Model Context Protocol (MCP) Server for Hardware EDA & Formal Verification."""

from __future__ import annotations

import json
import sys
from typing import Any

from hardware_formal_mcp import __version__
from hardware_formal_mcp.formal_embedded import (
    tool_asam_a2l_validator,
    tool_c_flawfinder_and_lizard_gate,
    tool_cbmc_formal_model_check,
    tool_embedded_toolchain_doctor,
    tool_uds_isotp_virtual_can_verifier,
)
from hardware_formal_mcp.kicad_eda import (
    compute_microstrip_rf_metrics,
    tool_kicad_dfm_bom_audit,
    tool_kicad_discover_boards,
    tool_kicad_ipc2221_ampacity_audit,
    tool_kicad_pcbnew_net_trace,
    tool_kicad_run_erc_and_drc,
    tool_wireviz_harness_audit,
)

TOOLS_SCHEMA: list[dict[str, Any]] = [
    {
        "name": "embedded_toolchain_doctor",
        "description": "Checks availability of KiCad CLI, CBMC, Cppcheck, ARM/RISC-V GCC, WireViz, scikit-rf, and CAN/UDS stacks.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "kicad_discover_boards",
        "description": "Discovers KiCad (.kicad_pcb / .kicad_sch) hardware boards under a directory.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "root_dir": {"type": "string", "default": "."},
                "filter_substr": {"type": "string", "default": ""},
            },
        },
    },
    {
        "name": "kicad_run_erc_and_drc",
        "description": "Runs headless KiCad ERC and DRC (--refill-zones --severity-all) returning structured JSON diagnostics.",
        "inputSchema": {"type": "object", "properties": {"pcb_path": {"type": "string"}}, "required": ["pcb_path"]},
    },
    {
        "name": "kicad_pcbnew_net_trace",
        "description": "Uses KiCad pcbnew API to compute exact net lengths (mm), USB/CAN/Ethernet differential pair skew, vias, and zones.",
        "inputSchema": {
            "type": "object",
            "properties": {"pcb_path": {"type": "string"}, "net_filter": {"type": "string", "default": ""}},
            "required": ["pcb_path"],
        },
    },
    {
        "name": "kicad_ipc2221_ampacity_audit",
        "description": "Computes IPC-2221 copper trace ampacity (A), DC resistance (mOhm), and power-rail safety margins.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "pcb_path": {"type": "string"},
                "copper_oz": {"type": "number", "default": 1.0},
                "max_temp_rise_c": {"type": "number", "default": 10.0},
            },
            "required": ["pcb_path"],
        },
    },
    {
        "name": "kicad_rf_and_pdn_audit",
        "description": "Computes 2.4 GHz / High-Speed microstrip Z0, effective permittivity, S11/S21, VSWR (Hammerstad-Jensen + scikit-rf), and 10 MHz PDN impedance.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "trace_width_mm": {"type": "number", "default": 0.34},
                "dielectric_h_mm": {"type": "number", "default": 0.2104},
                "er": {"type": "number", "default": 4.4},
                "trace_len_mm": {"type": "number", "default": 14.0},
                "target_z0_ohm": {"type": "number", "default": 50.0},
                "freq_ghz": {"type": "number", "default": 2.44},
            },
        },
    },
    {
        "name": "kicad_dfm_bom_audit",
        "description": "Audits .kicad_pcb S-expression AST (kiutils) for SMD/THT counts, IC decoupling cap proximity, 3D model coverage, and BOM LCSC part numbers.",
        "inputSchema": {"type": "object", "properties": {"pcb_path": {"type": "string"}}, "required": ["pcb_path"]},
    },
    {
        "name": "wireviz_harness_audit",
        "description": "Compiles and verifies connector pinouts and cable harnesses using WireViz + Graphviz.",
        "inputSchema": {"type": "object", "properties": {"harness_yaml_path": {"type": "string", "default": ""}}},
    },
    {
        "name": "cbmc_formal_model_check",
        "description": "Runs diffblue/cbmc SAT/SMT bounded model checker to formally prove absence of buffer overflow, division by zero, signed overflow, and assertion violations in C firmware.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "c_file_path": {"type": "string", "default": ""},
                "entry_function": {"type": "string", "default": "cbmc_proof_entry"},
                "unwind": {"type": "integer", "default": 20},
            },
        },
    },
    {
        "name": "c_flawfinder_and_lizard_gate",
        "description": "Scans C/C++/.ino embedded firmware with Flawfinder (CWE memory safety) and Lizard (cyclomatic complexity).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "target_path": {"type": "string"},
                "max_ccn": {"type": "integer", "default": 25},
            },
            "required": ["target_path"],
        },
    },
    {
        "name": "uds_isotp_virtual_can_verifier",
        "description": "Executes live virtual CAN + ISO-TP (ISO 15765-2 Multi-Frame) + UDS (ISO 14229) diagnostic session & NRC verification.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "asam_a2l_validator",
        "description": "Validates ASAM MCD-2 MC (.A2L) ECU definition files for balanced blocks, PROJECT/MODULE headers, characteristics, and measurements.",
        "inputSchema": {"type": "object", "properties": {"target_path": {"type": "string"}}, "required": ["target_path"]},
    },
]

DISPATCH: dict[str, Any] = {
    "embedded_toolchain_doctor": tool_embedded_toolchain_doctor,
    "kicad_discover_boards": tool_kicad_discover_boards,
    "kicad_run_erc_and_drc": tool_kicad_run_erc_and_drc,
    "kicad_pcbnew_net_trace": tool_kicad_pcbnew_net_trace,
    "kicad_ipc2221_ampacity_audit": tool_kicad_ipc2221_ampacity_audit,
    "kicad_rf_and_pdn_audit": compute_microstrip_rf_metrics,
    "kicad_dfm_bom_audit": tool_kicad_dfm_bom_audit,
    "wireviz_harness_audit": tool_wireviz_harness_audit,
    "cbmc_formal_model_check": tool_cbmc_formal_model_check,
    "c_flawfinder_and_lizard_gate": tool_c_flawfinder_and_lizard_gate,
    "uds_isotp_virtual_can_verifier": tool_uds_isotp_virtual_can_verifier,
    "asam_a2l_validator": tool_asam_a2l_validator,
}


def handle_rpc(req: dict[str, Any]) -> dict[str, Any] | None:
    method = req.get("method", "")
    req_id = req.get("id")
    params = req.get("params") or {}

    if method == "notifications/initialized" or req_id is None:
        return None
    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": "2024-11-05",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "hardware-formal-mcp", "version": __version__},
            },
        }
    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS_SCHEMA}}
    if method == "tools/call":
        tname = params.get("name", "")
        args = params.get("arguments") or {}
        try:
            if tname not in DISPATCH:
                raise ValueError(f"Unknown tool: {tname}")
            out = DISPATCH[tname](**args)
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {"content": [{"type": "text", "text": json.dumps(out, ensure_ascii=False, indent=2)}]},
            }
        except Exception as exc:  # noqa: BLE001
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {"isError": True, "content": [{"type": "text", "text": f"Error in {tname}: {exc}"}]},
            }
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"Method not found: {method}"}}


def main() -> int:
    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
            resp = handle_rpc(req)
            if resp is not None:
                sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
                sys.stdout.flush()
        except Exception as exc:  # noqa: BLE001
            err = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": str(exc)}}
            sys.stdout.write(json.dumps(err) + "\n")
            sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
