#!/usr/bin/env python3
"""CBMC Bounded Model Checking, MISRA/SAST C Gates, ISO-14229 UDS/ISO-TP & ASAM .A2L Tools."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

REFERENCE_EMBEDDED_SAFETY_C = r"""
typedef unsigned char uint8_t;
typedef unsigned short uint16_t;
typedef unsigned int uint32_t;
typedef signed short int16_t;
typedef signed int int32_t;

/* 1. Safety-critical starter / actuator interlock (ISO 26262 style invariants) */
uint8_t safety_actuator_interlock(
    uint16_t rpm,
    uint16_t hold_ms,
    uint8_t is_neutral,
    uint8_t brake_asserted,
    uint8_t auth_valid,
    int16_t temp_degc_x10
) {
    if (auth_valid != 1U) return 0U;
    if (is_neutral != 1U || brake_asserted != 1U) return 0U;
    if (rpm >= 450U) return 0U;
    if (hold_ms < 800U || hold_ms > 4500U) return 0U;
    if (temp_degc_x10 > 1150) return 0U;
    return 1U;
}

/* 2. Fixed-point 17-point ratiometric NTC thermistor LUT (zero float, zero div-by-zero, zero overflow) */
static const int16_t g_ntc_lut_x10[17] = {
    1500, 1250, 1080, 950, 840, 740, 650, 560,
    470,  380,  290,  200, 100, 0,  -120, -250, -400
};

int16_t ntc_adc12_to_temp_x10(uint16_t adc_raw) {
    uint16_t clamped = (adc_raw > 4095U) ? 4095U : adc_raw;
    uint32_t idx = ((uint32_t)clamped) >> 8U;
    uint32_t rem = ((uint32_t)clamped) & 0xFFU;
    if (idx >= 16U) {
        return g_ntc_lut_x10[16];
    }
    int32_t y0 = (int32_t)g_ntc_lut_x10[idx];
    int32_t y1 = (int32_t)g_ntc_lut_x10[idx + 1U];
    int32_t interp = y0 + (((y1 - y0) * (int32_t)rem) / 256);
    return (int16_t)interp;
}

void cbmc_proof_entry(
    uint16_t rpm, uint16_t hold_ms, uint8_t neutral, uint8_t brake, uint8_t auth, int16_t clt,
    uint16_t adc_raw
) {
    uint8_t act = safety_actuator_interlock(rpm, hold_ms, neutral, brake, auth, clt);
    if (act == 1U) {
        __CPROVER_assert(neutral == 1U && brake == 1U && auth == 1U, "interlock_mechanical_and_auth");
        __CPROVER_assert(rpm < 450U && hold_ms >= 800U && hold_ms <= 4500U, "anti_grind_and_hold_window");
    }
    int16_t t_x10 = ntc_adc12_to_temp_x10(adc_raw);
    __CPROVER_assert(t_x10 >= -400 && t_x10 <= 1500, "ntc_lut_physical_bounds");
}
"""


def _work_dir() -> Path:
    base = Path(os.environ.get("HARDWARE_MCP_WORKDIR", Path(tempfile.gettempdir()) / "hardware_formal_mcp"))
    base.mkdir(parents=True, exist_ok=True)
    return base


def _find_cbmc() -> str:
    env_bin = os.environ.get("CBMC_BIN")
    if env_bin and Path(env_bin).exists():
        return env_bin
    hit = shutil.which("cbmc") or shutil.which("cbmc.exe")
    if hit:
        return hit
    for cand in (Path(r"C:\Tools\CBMC\cbmc\bin\cbmc.exe"), Path("/usr/bin/cbmc"), Path("/usr/local/bin/cbmc")):
        if cand.exists():
            return str(cand)
    raise FileNotFoundError("cbmc not found. Install diffblue/cbmc or set CBMC_BIN.")


def tool_cbmc_formal_model_check(
    c_file_path: str = "",
    entry_function: str = "cbmc_proof_entry",
    unwind: int = 20,
) -> dict[str, Any]:
    """Runs CBMC SAT/SMT bounded model checking on a C source file or the built-in safety harness."""
    cbmc_bin = _find_cbmc()
    wdir = _work_dir()
    if c_file_path:
        c_src = Path(c_file_path).resolve()
        if not c_src.exists():
            raise FileNotFoundError(f"C source not found: {c_src}")
    else:
        c_src = wdir / "reference_embedded_proofs.c"
        c_src.write_text(REFERENCE_EMBEDDED_SAFETY_C, encoding="utf-8")

    i_src = wdir / f"{c_src.stem}.i"
    gcc_bin = shutil.which("arm-none-eabi-gcc") or shutil.which("gcc") or shutil.which("clang")
    if gcc_bin:
        subprocess.run([gcc_bin, "-E", "-P", str(c_src), "-o", str(i_src)], check=True, capture_output=True, timeout=20)
    else:
        shutil.copy2(c_src, i_src)

    cmd = [
        cbmc_bin,
        str(i_src),
        "--function",
        entry_function,
        "--bounds-check",
        "--pointer-check",
        "--div-by-zero-check",
        "--signed-overflow-check",
        "--unwind",
        str(max(1, min(200, int(unwind)))),
    ]
    t0 = time.perf_counter()
    res = subprocess.run(cmd, check=False, capture_output=True, text=True, timeout=90)
    dt_ms = round((time.perf_counter() - t0) * 1000.0, 1)
    combined = f"{res.stdout or ''}\n{res.stderr or ''}"
    ok = res.returncode == 0 and "VERIFICATION SUCCESSFUL" in combined
    tail = [ln.strip() for ln in combined.splitlines() if ln.strip()][-8:]
    return {
        "status": "PASS" if ok else "FAIL",
        "engine": "diffblue/cbmc Bounded Model Checker (SAT/SMT)",
        "source_file": str(c_src),
        "entry_function": entry_function,
        "solver_time_ms": dt_ms,
        "cbmc_summary": tail,
    }


def tool_c_flawfinder_and_lizard_gate(target_path: str, max_ccn: int = 25) -> dict[str, Any]:
    """Audits C/C++/.ino embedded sources with Flawfinder (CWE memory safety) and Lizard (CCN)."""
    import lizard  # type: ignore

    p = Path(target_path).resolve()
    if not p.exists():
        raise FileNotFoundError(f"Target path not found: {p}")
    targets = (
        [p]
        if p.is_file()
        else sorted(f for f in p.rglob("*") if f.suffix.lower() in (".c", ".cpp", ".h", ".hpp", ".ino"))
    )

    stage_dir = _work_dir() / "flawfinder_stage"
    if stage_dir.exists():
        shutil.rmtree(stage_dir, ignore_errors=True)
    stage_dir.mkdir(parents=True, exist_ok=True)

    staged: list[str] = []
    for f in targets:
        dst = stage_dir / (f.stem + ".cpp" if f.suffix.lower() == ".ino" else f.name)
        shutil.copy2(f, dst)
        staged.append(str(dst))

    r_flaw = subprocess.run(
        [sys.executable, "-m", "flawfinder", "--minlevel=4", "--quiet", "--dataonly", str(stage_dir)],
        check=False,
        capture_output=True,
        text=True,
        timeout=45,
    )
    high_risk_cwe = [ln.strip() for ln in (r_flaw.stdout or "").splitlines() if ln.strip()]

    total_funcs, total_nloc, max_seen_ccn = 0, 0, 0
    hotspots: list[dict[str, Any]] = []
    for sf in staged:
        info = lizard.analyze_file(sf)
        total_nloc += info.nloc
        for fn in info.function_list:
            total_funcs += 1
            max_seen_ccn = max(max_seen_ccn, fn.cyclomatic_complexity)
            if fn.cyclomatic_complexity > max_ccn:
                hotspots.append(
                    {"file": Path(sf).name, "function": fn.name, "ccn": fn.cyclomatic_complexity, "nloc": fn.nloc}
                )

    return {
        "status": "PASS" if len(high_risk_cwe) == 0 and len(hotspots) == 0 else "WARN",
        "files_audited": len(staged),
        "total_functions": total_funcs,
        "total_nloc": total_nloc,
        "flawfinder_high_risk_hits": len(high_risk_cwe),
        "flawfinder_findings": high_risk_cwe[:10],
        "max_cyclomatic_complexity": max_seen_ccn,
        "ccn_hotspots": hotspots[:10],
    }


def tool_uds_isotp_virtual_can_verifier() -> dict[str, Any]:
    """
    Executes an in-memory Virtual CAN + ISO 15765-2 (ISO-TP Multi-Frame FF/FC/CF) + ISO 14229 (UDS)
    diagnostic session verification loop (0x10 Extended Session, 0x3E TesterPresent, 0x22 Multi-Frame VIN,
    and NRC 0x31 negative response handling).
    """
    import can  # type: ignore
    import isotp  # type: ignore
    import udsoncan  # type: ignore
    from udsoncan.client import Client  # type: ignore
    from udsoncan.connections import PythonIsoTpConnection  # type: ignore

    chan = f"mcp_uds_hil_{os.getpid()}"
    bus_client = can.interface.Bus(channel=chan, interface="virtual")
    bus_ecu = can.interface.Bus(channel=chan, interface="virtual")

    tp_params = {"stmin": 0, "blocksize": 8, "wftmax": 0, "tx_data_length": 8, "tx_padding": 0xAA}
    addr_client = isotp.Address(isotp.AddressingMode.Normal_11bits, txid=0x7E0, rxid=0x7E8)
    addr_ecu = isotp.Address(isotp.AddressingMode.Normal_11bits, txid=0x7E8, rxid=0x7E0)

    stack_client = isotp.CanStack(bus=bus_client, address=addr_client, params=tp_params)
    stack_ecu = isotp.CanStack(bus=bus_ecu, address=addr_ecu, params=tp_params)
    stop_evt = threading.Event()

    def _virtual_ecu() -> None:
        stack_ecu.start()
        try:
            while not stop_evt.is_set():
                if stack_ecu.available():
                    req = stack_ecu.recv()
                    if not req:
                        continue
                    sid = req[0]
                    if sid == 0x10 and len(req) >= 2:
                        stack_ecu.send(bytes([0x50, req[1], 0x00, 0x32, 0x01, 0xF4]))
                    elif sid == 0x22 and len(req) >= 3:
                        did = (req[1] << 8) | req[2]
                        if did == 0xF190:
                            stack_ecu.send(b"\x62\xF1\x90WVWZZZ1JZ3W386752")
                        elif did == 0xF187:
                            stack_ecu.send(b"\x62\xF1\x87ECU-SIM-0001")
                        else:
                            stack_ecu.send(bytes([0x7F, 0x22, 0x31]))
                    elif sid == 0x3E:
                        stack_ecu.send(bytes([0x7E, 0x00]))
                    else:
                        stack_ecu.send(bytes([0x7F, sid, 0x11]))
                time.sleep(0.002)
        finally:
            stack_ecu.stop()

    ecu_thr = threading.Thread(target=_virtual_ecu, daemon=True)
    ecu_thr.start()

    cfg = udsoncan.configs.default_client_config.copy()
    cfg["data_identifiers"] = {
        0xF190: udsoncan.AsciiCodec(17),
        0xF187: udsoncan.AsciiCodec(12),
        0x9999: udsoncan.AsciiCodec(4),
    }

    conn = PythonIsoTpConnection(stack_client)
    vin_read, pn_read, neg_caught = "", "", False
    try:
        with Client(conn, config=cfg, request_timeout=2.0) as client:
            client.change_session(3)
            client.tester_present()
            vin_read = client.read_data_by_identifier_first(0xF190)
            pn_read = client.read_data_by_identifier_first(0xF187).strip()
            try:
                client.read_data_by_identifier_first(0x9999)
            except udsoncan.exceptions.NegativeResponseException as nre:
                neg_caught = nre.response.code == 0x31
    finally:
        stop_evt.set()
        ecu_thr.join(timeout=1.0)
        bus_client.shutdown()
        bus_ecu.shutdown()

    ok = vin_read == "WVWZZZ1JZ3W386752" and pn_read == "ECU-SIM-0001" and neg_caught
    return {
        "status": "PASS" if ok else "FAIL",
        "isotp_multiframe_vin_0xf190": vin_read,
        "ecu_part_number_0xf187": pn_read,
        "uds_nrc_0x31_verified": neg_caught,
    }


def validate_asam_a2l_text(txt: str, filename: str = "inline.a2l") -> dict[str, Any]:
    """Validates ASAM MCD-2 MC (.A2L) block balance, PROJECT/MODULE headers, and calibration objects."""
    re_char = re.compile(r"/begin\s+CHARACTERISTIC\s+([A-Za-z0-9_.\[\]]+)", re.IGNORECASE)
    re_meas = re.compile(r"/begin\s+MEASUREMENT\s+([A-Za-z0-9_.\[\]]+)", re.IGNORECASE)
    re_compu = re.compile(r"/begin\s+COMPU_METHOD\s+([A-Za-z0-9_.\[\]]+)", re.IGNORECASE)

    has_proj = "/begin PROJECT" in txt and "/end PROJECT" in txt
    has_mod = "/begin MODULE" in txt and "/end MODULE" in txt
    chars = re_char.findall(txt)
    meass = re_meas.findall(txt)
    compus = re_compu.findall(txt)
    balanced = len(re.findall(r"/begin\s+", txt)) == len(re.findall(r"/end\s+", txt))
    passed = has_proj and has_mod and (len(chars) + len(meass) > 0) and balanced
    return {
        "file": filename,
        "characteristics": len(chars),
        "measurements": len(meass),
        "compu_methods": len(compus),
        "balanced_blocks": balanced,
        "pass": passed,
    }


def tool_asam_a2l_validator(target_path: str) -> dict[str, Any]:
    p = Path(target_path).resolve()
    if not p.exists():
        raise FileNotFoundError(f"Path not found: {p}")
    files = [p] if p.is_file() else sorted(p.rglob("*.a2l"))
    reports = [validate_asam_a2l_text(f.read_text(encoding="utf-8", errors="ignore"), f.name) for f in files]
    all_ok = len(reports) > 0 and all(r["pass"] for r in reports)
    return {
        "status": "PASS" if all_ok else "FAIL",
        "a2l_files_audited": len(reports),
        "files": reports,
    }


def tool_embedded_toolchain_doctor() -> dict[str, Any]:
    import importlib.util

    bins = {
        "kicad_cli": shutil.which("kicad-cli"),
        "cbmc": shutil.which("cbmc"),
        "cppcheck": shutil.which("cppcheck"),
        "arm_none_eabi_gcc": shutil.which("arm-none-eabi-gcc"),
        "riscv32_esp_elf_gcc": shutil.which("riscv32-esp-elf-gcc"),
        "graphviz_dot": shutil.which("dot"),
    }
    py_mods = {
        m: bool(importlib.util.find_spec(m))
        for m in ["kiutils", "skrf", "wireviz", "can", "isotp", "udsoncan", "pyxcp", "flawfinder", "lizard"]
    }
    return {"cli_binaries": bins, "python_modules": py_mods}
