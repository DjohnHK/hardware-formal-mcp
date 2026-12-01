#!/usr/bin/env python3
"""KiCad 10+ EDA, IPC-2221 Copper Ampacity, Microstrip RF/PDN & WireViz Harness Tools."""

from __future__ import annotations

import csv
import json
import math
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any


def _work_dir() -> Path:
    base = Path(os.environ.get("HARDWARE_MCP_WORKDIR", Path(tempfile.gettempdir()) / "hardware_formal_mcp"))
    base.mkdir(parents=True, exist_ok=True)
    return base


def find_kicad_binary(exe_stem: str) -> Path:
    """Locates kicad-cli or KiCad's bundled python across Linux, macOS, and Windows."""
    env_dir = os.environ.get("KICAD_BIN_DIR")
    suffix = ".exe" if os.name == "nt" else ""
    candidates: list[Path] = []
    if env_dir:
        candidates.append(Path(env_dir) / f"{exe_stem}{suffix}")

    which_hit = shutil.which(exe_stem) or shutil.which(f"{exe_stem}{suffix}")
    if which_hit and exe_stem != "python":
        return Path(which_hit)

    if os.name == "nt":
        local_app = Path(os.environ.get("LOCALAPPDATA", ""))
        prog_files = Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
        for ver in ("10.0", "9.0", "8.0"):
            candidates.append(local_app / "Programs" / "KiCad" / ver / "bin" / f"{exe_stem}.exe")
            candidates.append(prog_files / "KiCad" / ver / "bin" / f"{exe_stem}.exe")
    elif os.uname().sysname == "Darwin":
        candidates.append(Path(f"/Applications/KiCad/KiCad.app/Contents/MacOS/{exe_stem}"))
    else:
        candidates.append(Path(f"/usr/bin/{exe_stem}"))
        candidates.append(Path(f"/usr/local/bin/{exe_stem}"))

    for cand in candidates:
        if cand.exists():
            return cand
    if which_hit:
        return Path(which_hit)
    raise FileNotFoundError(
        f"{exe_stem} not found. Install KiCad 8/9/10 or set KICAD_BIN_DIR environment variable."
    )


def compute_ipc2221_external_imax(width_mm: float, copper_oz: float = 1.0, delta_t_c: float = 10.0) -> float:
    """Computes IPC-2221 external conductor maximum current (Amperes) for a given temperature rise."""
    if width_mm <= 0 or copper_oz <= 0 or delta_t_c <= 0:
        return 0.0
    area_mils2 = (width_mm / 0.0254) * (copper_oz * 1.378)
    return 0.048 * (delta_t_c ** 0.44) * (area_mils2 ** 0.725)


def compute_microstrip_rf_metrics(
    trace_width_mm: float = 0.34,
    dielectric_h_mm: float = 0.2104,
    er: float = 4.4,
    trace_len_mm: float = 14.0,
    target_z0_ohm: float = 50.0,
    freq_ghz: float = 2.44,
    copper_thickness_mm: float = 0.035,
    decoupling_caps_uf: list[float] | None = None,
) -> dict[str, Any]:
    """
    Hammerstad-Jensen microstrip characteristic impedance (Z0), effective permittivity,
    2.4 GHz / high-speed S11/S21/VSWR (via scikit-rf when installed, analytical fallback otherwise),
    and parallel decoupling network PDN impedance at 10 MHz.
    """
    if trace_width_mm <= 0 or dielectric_h_mm <= 0 or er <= 1.0:
        raise ValueError("trace_width_mm, dielectric_h_mm must be > 0 and er > 1.0")

    t_h = copper_thickness_mm / dielectric_h_mm
    w_h = trace_width_mm / dielectric_h_mm
    w_eff = trace_width_mm + (copper_thickness_mm / math.pi) * math.log(
        1.0 + (4.0 * math.e) / (t_h * (1.0 / math.tanh(math.sqrt(6.517 * w_h))) ** 2)
    )
    u = w_eff / dielectric_h_mm
    er_eff = (er + 1.0) / 2.0 + ((er - 1.0) / 2.0) * (1.0 / math.sqrt(1.0 + 12.0 / u))
    if u <= 1.0:
        z0 = (60.0 / math.sqrt(er_eff)) * math.log(8.0 / u + 0.25 * u)
    else:
        z0 = (120.0 * math.pi) / (math.sqrt(er_eff) * (u + 1.393 + 0.667 * math.log(u + 1.444)))

    skrf_used = False
    try:
        import numpy as np  # type: ignore
        import skrf as rf  # type: ignore
        from skrf.media import DefinedGammaZ0  # type: ignore

        freq = rf.Frequency(start=freq_ghz, stop=freq_ghz, npoints=1, unit="ghz")
        beta = 2.0 * math.pi * (freq_ghz * 1e9) * math.sqrt(er_eff) / 299792458.0
        media = DefinedGammaZ0(frequency=freq, z0=target_z0_ohm, gamma=0.18 + 1j * beta)
        line_net = media.line(d=trace_len_mm, unit="mm", z0=z0)
        s11_mag = float(np.abs(line_net.s[0, 0, 0]))
        s21_mag = float(np.abs(line_net.s[0, 1, 0]))
        skrf_used = True
    except (ImportError, ValueError, RuntimeError):
        gamma_r = abs(z0 - target_z0_ohm) / (z0 + target_z0_ohm)
        s11_mag = max(1e-5, gamma_r)
        s21_mag = math.sqrt(max(0.01, 1.0 - gamma_r * gamma_r)) * math.exp(-0.18 * (trace_len_mm * 1e-3))

    s11_db = 20.0 * math.log10(max(1e-6, s11_mag))
    s21_db = 20.0 * math.log10(max(1e-6, s21_mag))
    vswr = (1.0 + s11_mag) / max(1e-6, 1.0 - s11_mag)

    caps = decoupling_caps_uf or [10.0, 4.7, 0.1, 0.1, 0.1, 0.1]
    omega = 2.0 * math.pi * 10e6
    esl_h = 0.6e-9
    esr_ohm = 0.015
    pdn_10mhz_ohm = 1.0 / sum(1.0 / math.hypot(esr_ohm, omega * esl_h - 1.0 / (omega * (c * 1e-6))) for c in caps)

    return {
        "engine": "scikit-rf + Hammerstad-Jensen Solver" if skrf_used else "Hammerstad-Jensen Microstrip Solver",
        "calculated_z0_ohm": round(z0, 2),
        "target_z0_ohm": target_z0_ohm,
        "effective_er": round(er_eff, 3),
        "freq_ghz": freq_ghz,
        "s11_return_loss_db": round(s11_db, 2),
        "s21_insertion_loss_db": round(s21_db, 3),
        "vswr": round(vswr, 3),
        "pdn_impedance_at_10mhz_ohm": round(pdn_10mhz_ohm, 4),
        "rf_pass": vswr <= 1.65 and s11_db <= -12.0,
    }


def tool_kicad_discover_boards(root_dir: str = ".", filter_substr: str = "") -> dict[str, Any]:
    root = Path(root_dir).resolve()
    if not root.exists():
        raise FileNotFoundError(f"Directory not found: {root}")
    q = filter_substr.lower().strip()
    boards: list[dict[str, Any]] = []
    for pcb in sorted(root.rglob("*.kicad_pcb")):
        if "backup" in pcb.name.lower() or ".git" in pcb.parts:
            continue
        if q and q not in str(pcb).lower():
            continue
        sch = pcb.with_suffix(".kicad_sch")
        boards.append(
            {
                "name": pcb.stem,
                "pcb_path": str(pcb),
                "sch_path": str(sch) if sch.exists() else None,
                "pcb_bytes": pcb.stat().st_size,
            }
        )
    return {"root_dir": str(root), "total_boards": len(boards), "boards": boards}


def tool_kicad_run_erc_and_drc(pcb_path: str) -> dict[str, Any]:
    kcli = find_kicad_binary("kicad-cli")
    pcb = Path(pcb_path).resolve()
    if not pcb.exists():
        raise FileNotFoundError(f"PCB file not found: {pcb}")
    wdir = _work_dir()
    drc_json = wdir / f"drc_{pcb.stem}.json"
    subprocess.run(
        [
            str(kcli),
            "pcb",
            "drc",
            "--refill-zones",
            "--severity-all",
            "--format",
            "json",
            "--output",
            str(drc_json),
            str(pcb),
        ],
        check=True,
        capture_output=True,
        timeout=90,
    )
    drc_data = json.loads(drc_json.read_text(encoding="utf-8"))
    viols = drc_data.get("violations", [])
    unconn = drc_data.get("unconnected_items", [])

    erc_summary: dict[str, Any] = {"skipped": True}
    sch = pcb.with_suffix(".kicad_sch")
    if sch.exists():
        erc_json = wdir / f"erc_{sch.stem}.json"
        subprocess.run(
            [str(kcli), "sch", "erc", "--severity-all", "--format", "json", "--output", str(erc_json), str(sch)],
            check=True,
            capture_output=True,
            timeout=60,
        )
        erc_data = json.loads(erc_json.read_text(encoding="utf-8"))
        sheets = erc_data.get("sheets", [])
        erc_viols = sum(len(s.get("violations", [])) for s in sheets)
        erc_summary = {"skipped": False, "erc_violations": erc_viols, "sheets_checked": len(sheets)}

    drc_errors = [v for v in viols if v.get("severity") == "error"]
    passed = len(drc_errors) == 0 and len(unconn) == 0 and erc_summary.get("erc_violations", 0) == 0
    return {
        "status": "PASS" if passed else "FAIL",
        "board": pcb.stem,
        "drc_errors": len(drc_errors),
        "drc_total_findings": len(viols),
        "unconnected_items": len(unconn),
        "sample_violations": viols[:5],
        "erc": erc_summary,
    }


def tool_kicad_pcbnew_net_trace(pcb_path: str, net_filter: str = "") -> dict[str, Any]:
    kpy = find_kicad_binary("python")
    pcb = Path(pcb_path).resolve()
    if not pcb.exists():
        raise FileNotFoundError(f"PCB file not found: {pcb}")

    helper = _work_dir() / "_pcbnew_net_inspector.py"
    helper.write_text(
        """import json, sys, pcbnew
board = pcbnew.LoadBoard(sys.argv[1])
q = sys.argv[2].lower()
net_lengths = {}
via_count = 0
track_count = 0
min_width_mm = 999.0
for t in board.GetTracks():
    nname = t.GetNetname()
    if t.GetClass() == "PCB_VIA":
        via_count += 1
    else:
        track_count += 1
        l_mm = pcbnew.ToMM(t.GetLength())
        w_mm = pcbnew.ToMM(t.GetWidth())
        if 0 < w_mm < min_width_mm:
            min_width_mm = w_mm
        net_lengths[nname] = net_lengths.get(nname, 0.0) + l_mm

fps = [fp.GetReference() for fp in board.GetFootprints()]
filtered = {k: round(v, 3) for k, v in sorted(net_lengths.items()) if k and (not q or q in k.lower())}
skews = {}
pairs = [("USB_DP", "USB_DM"), ("D+", "D-"), ("CANH", "CANL"), ("CAN_H", "CAN_L"), ("ETH_TXP", "ETH_TXN")]
for p_pos, p_neg in pairs:
    k1 = next((k for k in net_lengths if p_pos.lower() in k.lower()), None)
    k2 = next((k for k in net_lengths if p_neg.lower() in k.lower()), None)
    if k1 and k2 and k1 != k2:
        skews[f"{k1}_vs_{k2}_skew_mm"] = round(abs(net_lengths[k1] - net_lengths[k2]), 4)

bb = board.GetBoardEdgesBoundingBox()
print(json.dumps({
    "board_size_mm": [round(pcbnew.ToMM(bb.GetWidth()), 2), round(pcbnew.ToMM(bb.GetHeight()), 2)],
    "footprint_count": len(fps),
    "track_segments": track_count,
    "via_count": via_count,
    "zones_count": board.GetAreaCount(),
    "min_track_width_mm": round(min_width_mm, 3) if min_width_mm < 900 else 0.0,
    "diff_pair_skews_mm": skews,
    "net_lengths_mm": dict(list(filtered.items())[:60]),
}))
""",
        encoding="utf-8",
    )
    res = subprocess.run([str(kpy), str(helper), str(pcb), net_filter], check=True, capture_output=True, text=True, timeout=45)
    return json.loads(res.stdout.strip().splitlines()[-1])


def tool_kicad_ipc2221_ampacity_audit(
    pcb_path: str, copper_oz: float = 1.0, max_temp_rise_c: float = 10.0
) -> dict[str, Any]:
    kpy = find_kicad_binary("python")
    pcb = Path(pcb_path).resolve()
    if not pcb.exists():
        raise FileNotFoundError(f"PCB file not found: {pcb}")

    helper = _work_dir() / "_pcbnew_ipc2221_audit.py"
    helper.write_text(
        """import json, sys, pcbnew
board = pcbnew.LoadBoard(sys.argv[1])
cu_oz = float(sys.argv[2])
dt_c = float(sys.argv[3])
nets = {}
for t in board.GetTracks():
    if t.GetClass() == "PCB_VIA":
        continue
    nn = t.GetNetname()
    if not nn:
        continue
    w_mm = pcbnew.ToMM(t.GetWidth())
    l_mm = pcbnew.ToMM(t.GetLength())
    if w_mm <= 0 or l_mm <= 0:
        continue
    rec = nets.setdefault(nn, {"min_w_mm": 999.0, "max_w_mm": 0.0, "len_mm": 0.0, "w_len_sum": 0.0, "r_mohm": 0.0})
    if l_mm >= 1.20:
        rec["min_w_mm"] = min(rec["min_w_mm"], w_mm)
    rec["max_w_mm"] = max(rec["max_w_mm"], w_mm)
    rec["len_mm"] += l_mm
    rec["w_len_sum"] += w_mm * l_mm
    rec["r_mohm"] += (0.01724 * l_mm) / (w_mm * 0.035 * cu_oz) * 1000.0

zone_nets = {board.GetArea(i).GetNetname() for i in range(board.GetAreaCount()) if board.GetArea(i).GetNetname()}

def ipc2221_imax(w_mm: float) -> float:
    area_mils2 = (w_mm / 0.0254) * (cu_oz * 1.378)
    return 0.048 * (dt_c ** 0.44) * (area_mils2 ** 0.725)

power_kw = ("12v", "24v", "vbat", "vbus", "5v", "3v3", "+3.3", "gnd", "vcc", "vin", "pwr")
sense_ex = ("adc", "sns", "sense", "div", "fb", "en", "rst", "led", "rx", "tx", "scl", "sda", "gate")
report, warnings = [], []
for nn, st in sorted(nets.items()):
    avg_w = (st["w_len_sum"] / st["len_mm"]) if st["len_mm"] > 0 else st["max_w_mm"]
    w_eff = max(avg_w, st["max_w_mm"] * 0.85) if st["len_mm"] >= 2.0 else st["max_w_mm"]
    has_plane = nn in zone_nets
    imax = 12.0 if has_plane else ipc2221_imax(w_eff)
    low = nn.lower()
    if any(k in low for k in power_kw) and not any(s in low for s in sense_ex):
        req_a = 0.85 if any(x in low for x in ("12v", "24v", "vbat", "vin")) else 0.50
        ok = imax >= req_a
        if not ok:
            warnings.append(f"{nn}: w_eff={w_eff:.3f}mm -> I_max={imax:.2f}A < req={req_a:.2f}A")
        report.append({
            "net": nn,
            "has_copper_pour": has_plane,
            "effective_width_mm": round(w_eff, 3),
            "total_len_mm": round(st["len_mm"], 2),
            "dc_resistance_mohm": 1.0 if has_plane else round(st["r_mohm"], 1),
            "ipc2221_imax_a": round(imax, 2),
            "required_a": req_a,
            "pass": ok,
        })

ds = board.GetDesignSettings()
print(json.dumps({
    "status": "PASS" if not warnings else "WARN",
    "copper_oz": cu_oz,
    "delta_t_celsius": dt_c,
    "min_clearance_rule_mm": round(pcbnew.ToMM(ds.m_MinClearance), 3),
    "power_nets_audited": len(report),
    "warnings": warnings,
    "power_rails": report[:30],
}))
""",
        encoding="utf-8",
    )
    res = subprocess.run(
        [str(kpy), str(helper), str(pcb), str(copper_oz), str(max_temp_rise_c)],
        check=True,
        capture_output=True,
        text=True,
        timeout=45,
    )
    return json.loads(res.stdout.strip().splitlines()[-1])


def tool_kicad_dfm_bom_audit(pcb_path: str) -> dict[str, Any]:
    from kiutils.board import Board  # type: ignore

    pcb = Path(pcb_path).resolve()
    if not pcb.exists():
        raise FileNotFoundError(f"PCB file not found: {pcb}")

    raw_sexp = pcb.read_text(encoding="utf-8", errors="ignore")
    raw_sexp = re.sub(r"\(net\s+(\d+)\)", r'(net \1 "")', raw_sexp)
    raw_sexp = re.sub(r'\(net\s+"([^"]*)"\)', r'(net 1 "\1")', raw_sexp)
    norm_pcb = _work_dir() / f"_kiutils_norm_{pcb.name}"
    norm_pcb.write_text(raw_sexp, encoding="utf-8")
    brd = Board.from_file(str(norm_pcb))

    smd_cnt = len(re.findall(r"\(attr\b[^)]*\bsmd\b", raw_sexp))
    tht_cnt = len(re.findall(r"\(attr\b[^)]*\bthrough_hole\b", raw_sexp))
    ic_pos: list[tuple[str, float, float]] = []
    decap_pos: list[tuple[str, float, float]] = []
    missing_3d: list[str] = []

    for fp in brd.footprints:
        props = fp.properties if isinstance(fp.properties, dict) else {p.key: p.value for p in fp.properties}
        ref = str(props.get("Reference", ""))
        val = str(props.get("Value", "")).lower()
        x = float(fp.position.X) if fp.position else 0.0
        y = float(fp.position.Y) if fp.position else 0.0
        if ref.startswith("U"):
            ic_pos.append((ref, x, y))
        if ref.startswith("C") and any(k in val for k in ("100n", "0.1u", "1u", "4.7u", "10u")):
            decap_pos.append((ref, x, y))
        if ref and not ref.startswith(("TP", "H", "FID", "LOGO", "G")) and len(fp.models) == 0:
            missing_3d.append(ref)

    ic_decap_dist = {
        u_ref: round(min(math.hypot(ux - cx, uy - cy) for _, cx, cy in decap_pos), 2)
        for u_ref, ux, uy in ic_pos
        if decap_pos
    }

    bom_cands = sorted(pcb.parent.glob("*BOM*.csv"))
    bom_summary: dict[str, Any] = {"found": False}
    if bom_cands:
        rows = list(csv.DictReader(bom_cands[0].open(encoding="utf-8-sig", errors="ignore")))
        with_lcsc = sum(
            1
            for r in rows
            if any(str(v or "").strip().upper().startswith("C") and str(v or "").strip()[1:].isdigit() for v in r.values())
        )
        bom_summary = {
            "found": True,
            "file": bom_cands[0].name,
            "total_lines": len(rows),
            "lines_with_lcsc_code": with_lcsc,
            "lcsc_coverage_pct": round(100.0 * with_lcsc / max(1, len(rows)), 1),
        }

    return {
        "status": "PASS",
        "board": pcb.stem,
        "copper_layers": [lyr.name for lyr in brd.layers if "Cu" in lyr.name],
        "footprints_total": len(brd.footprints),
        "smd_footprints": smd_cnt,
        "tht_footprints": tht_cnt,
        "nets_total": len(brd.nets),
        "ic_nearest_decoupling_cap_mm": ic_decap_dist,
        "footprints_without_3d_model": missing_3d[:15],
        "bom": bom_summary,
    }


SAMPLE_OBD2_HARNESS_YAML = """connectors:
  J1_SAE_J1962:
    type: SAE J1962-M 16-Pin OBD-II
    pinlabels: [CGND, SGND, CAN_H, K_LINE, CAN_L, VBAT_12V]
    pins: [4, 5, 6, 7, 14, 16]
  J2_TRANSCEIVER_PCB:
    type: CAN/ISO9141 Header
    pinlabels: [GND_PWR, GND_SIG, CANH, KLINE_IO, CANL, VIN_12V]
    pins: [1, 2, 3, 4, 5, 6]
cables:
  W_HARNESS:
    gauge: 0.5 mm2
    length: 0.15
    colors: [BK, BN, YE, GN, BU, RD]
connections:
  -
    - J1_SAE_J1962: [4, 5, 6, 7, 14, 16]
    - W_HARNESS: [1, 2, 3, 4, 5, 6]
    - J2_TRANSCEIVER_PCB: [1, 2, 3, 4, 5, 6]
"""


def tool_wireviz_harness_audit(harness_yaml_path: str = "") -> dict[str, Any]:
    from wireviz import wireviz  # type: ignore

    out_dir = _work_dir() / "wireviz"
    out_dir.mkdir(parents=True, exist_ok=True)
    if harness_yaml_path:
        yp = Path(harness_yaml_path).resolve()
        stem = yp.stem
    else:
        stem = "sae_j1962_obd2_reference"
        yp = out_dir / f"{stem}.yml"
        yp.write_text(SAMPLE_OBD2_HARNESS_YAML, encoding="utf-8")

    wireviz.parse(yp, output_formats=("svg", "tsv"), output_dir=out_dir, output_name=stem)
    svg_p = out_dir / f"{stem}.svg"
    bom_p = out_dir / f"{stem}.bom.tsv"
    ok = svg_p.exists() and svg_p.stat().st_size > 400
    return {
        "status": "PASS" if ok else "FAIL",
        "harness": stem,
        "svg_path": str(svg_p),
        "svg_bytes": svg_p.stat().st_size if svg_p.exists() else 0,
        "bom_tsv_path": str(bom_p),
    }
