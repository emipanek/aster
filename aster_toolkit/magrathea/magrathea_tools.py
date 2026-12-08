"""
MAGRATHEA planetary interior tools.
    RunMagratheaMode0  Mode 0 (run/mode0.cfg), the full forward solver: layer masses + outer boundary pressure/temperature -> radial structure and radius.
    RunMagratheaMode4  Mode 4 (run/mode4.cfg), the composition finder: observed mass + radius (or posterior samples) -> mass of one layer, with two other layers held at a fixed ratio.

MAGRATHEA is a compiled C++ code, so the tools run the `planet` binary of a built checkout (magrathea_directory) instead of importing anything

Setup:
    git clone https://github.com/Magrathea-model/Magrathea.git && cd Magrathea && make -B && ./planet --test
    magrathea_directory = checkout root containing planet, run/mode0.cfg, run/mode4.cfg and tabulated/    (MAGRATHEA_DIR)
"""
import csv
import json
import math
import os
import random
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from orchestral.tools.base.tool import BaseTool
from orchestral.tools.base.field_utils import RuntimeField, StateField


# MAGRATHEA constants (src/define.h), converted to SI
R_EARTH_M = 6.3781e6
M_EARTH_KG = 5.9722e24
G_SI = 6.67384e-11
# Same values as taurex.constants RJUP/MJUP, so planet_radius/planet_mass can go in TauREx tools
R_JUP_M = 7.1492e7
M_JUP_KG = 1.8981245973360505e27


# MAGRATHEA falls back to the default on a typo, so names are checked here:
PHASE_DIAGRAMS = {
    "core_phasedgm": ["Fe_default", "Fe_fccbcc"],
    "mantle_phasedgm": ["Si_default", "Si_simple", "PREM", "C_simple", "SiC"],
    "hydro_phasedgm": ["water_default", "water_tabulated", "water_legacy"],
    "atm_phasedgm": ["gas_default", "HHe_tabulated"],
}
LAYERS = ["core", "mantle", "hydrosphere", "atmosphere"]

# Lines in MAGRATHEA's stdout meaning the solve failed or the profile can't be trusted
FAILED_FLAGS = ["No solution found", "does not exist, using default"]
UNRELIABLE_FLAGS = ["dummy EOS", "within maximum iteration"]

MAGRATHEA_CITATION_NOTICE = (
    "CITATION REQUIRED: results from MAGRATHEA must cite Huang, Rice & Steffen 2022, MNRAS 513, 5256 (doi:10.1093/mnras/stac1133) and Rice et al. 2026, JOSS (doi:10.21105/joss.10692), plus the equation-of-state references for the phases listed above (given next to each EOS in src/EOSlist.cpp).")

# for a safe folder name
def _safe_name(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", name.strip()).strip("_") or "run"

# checks the installation 
def _magrathea_checkout(magrathea_directory: str, template: str = "run/mode0.cfg") -> Path:
    """Locate a built MAGRATHEA checkout (planet binary + the mode's config template + EOS tables)."""
    directory = os.path.expanduser(magrathea_directory or os.getenv("MAGRATHEA_DIR", ""))
    if not directory:
        raise RuntimeError(
            "magrathea_directory is not set. Set it (or MAGRATHEA_DIR in .env) to the root of a MAGRATHEA checkout, built with `make -B`. See skills/magrathea.md."
        )
    root = Path(directory).resolve()
    missing = [p for p in ("planet", template, "tabulated") if not (root / p).exists()]
    if missing:
        hint = " Build it with `make -B` from the checkout root (needs GSL)." if "planet" in missing else ""
        raise RuntimeError(f"{root} is not a usable MAGRATHEA checkout, missing: {', '.join(missing)}.{hint}")
    return root

# check which magrathea version is used, for reproducibility, and good book keeping since David wants to change a bunch of things
def _revision(root: Path) -> str:
    try:
        completed = subprocess.run(["git", "-C", str(root), "rev-parse", "--short", "HEAD"], capture_output=True, text=True, timeout=10)
        return completed.stdout.strip() or "unknown"
    except (OSError, subprocess.TimeoutExpired):
        return "unknown"

# writing the config file here, using the template
def _write_config(template: str, settings: dict) -> str:
    """Replace each key of a run/modeN.cfg template in place."""
    config = template
    for key, value in settings.items():
        config, count = re.subn(rf"(?m)^[ \t]*{key}[ \t]*=.*$", f"{key}={value}", config)
        if count != 1:
            raise ValueError(f"Expected exactly one '{key}' line in the MAGRATHEA config template, found {count}.")
    return config

# reading the output table here 
def _parse_profile(path: Path) -> list[dict]:
    """Rows of a Mode 0 profile: index, radius (R_earth), P (GPa), M (M_earth), density (g/cm^3), T (K), phase."""
    rows = []
    for line in path.read_text().splitlines():
        parts = line.split(maxsplit=6)
        if len(parts) != 7 or not parts[0].isdigit():
            continue  # header or blank line skipped
        rows.append({
            "index": int(parts[0]), "radius": float(parts[1]), "pressure_GPa": float(parts[2]), "mass": float(parts[3]),
            "density": float(parts[4]), "temperature": float(parts[5]), "phase": parts[6].strip(),
        })
    return rows

# finding layer boundaries in the profile
def _interfaces(rows: list[dict], masses: list[float]) -> list[dict]:
    """Radius, pressure and temperature at each boundary between present layers, found at the enclosed mass of the inner layers
    """
    present = [i for i, m in enumerate(masses) if m > 0]
    total = sum(masses)
    found = []
    for inner, outer in zip(present, present[1:]):
        boundary_mass = sum(masses[: inner + 1])
        on_boundary = [r for r in rows if math.isclose(r["mass"], boundary_mass, rel_tol=1e-6, abs_tol=1e-9 * total)]
        entry = {"between": f"{LAYERS[inner]}/{LAYERS[outer]}", "mass_Mearth": boundary_mass}
        if on_boundary:
            below, above = on_boundary[0], on_boundary[-1]
            entry.update({
                "radius_Rearth": below["radius"], "pressure_bar": below["pressure_GPa"] * 1e4,"temperature_inner_K": below["temperature"], "temperature_outer_K": above["temperature"],"phase_inner": below["phase"], "phase_outer": above["phase"],
            })
        else:
            below = max((r for r in rows if r["mass"] < boundary_mass), key=lambda r: r["mass"], default=None)
            above = min((r for r in rows if r["mass"] > boundary_mass), key=lambda r: r["mass"], default=None)
            entry["unresolved_radius_range_Rearth"] = [below and below["radius"], above and above["radius"]]
        found.append(entry)
    return found


def _plot_structure(rows: list[dict], interfaces: list[dict], title: str, path: Path):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    radius = [r["radius"] for r in rows]
    panels = [
        ("density", "Density (g cm$^{-3}$)", False),
        ("pressure_GPa", "Pressure (GPa)", True),
        ("temperature", "Temperature (K)", False),
    ]
    fig, axes = plt.subplots(3, 1, figsize=(7, 9), sharex=True)
    for ax, (key, label, log) in zip(axes, panels):
        ax.plot(radius, [r[key] for r in rows], color="k")
        if log:
            ax.set_yscale("log")
        for interface in interfaces:
            if "radius_Rearth" in interface:
                ax.axvline(interface["radius_Rearth"], color="gray", ls="--", lw=0.8)
        ax.set_ylabel(label)
    axes[-1].set_xlabel(r"Radius (R$_\oplus$)")
    axes[0].set_title(title)
    fig.tight_layout()
    fig.savefig(path, dpi=150)
    plt.close(fig)


class _MagratheaBaseTool(BaseTool):
    """
    Reset every runtime input the call doesn't give back to its declared default first, so each call means exactly what its arguments say."""

    def execute(self, stream_callback=None, **kwargs):
        for name in self._get_runtime_fields():
            if name not in kwargs:
                setattr(self, name, type(self).model_fields[name].get_default(call_default_factory=True))
        return super().execute(stream_callback=stream_callback, **kwargs)


# the whole shabang
class RunMagratheaMode0(_MagratheaBaseTool):
    """Run a MAGRATHEA Mode 0 interior forward model: the full solver for a fully differentiated planet of up to four layers (iron core, silicate mantle, water hydrosphere, gas envelope), integrating hydrostatic equilibrium with adiabatic temperature profiles inside each layer.

    Give the masses of each layer in Earth masses (not fractions; zero omits a layer) and the outer boundary pressure (bar) and temperature (K). Returns the planet radius at that boundary, central conditions, the radius/pressure/temperature of every layer interface, surface gravity, and planet_radius/planet_mass/atm_max_pressure values ready for RunTaurexTransmissionModelTool. One solve takes about a second.

    Saved to workspace/magrathea/<run_name>/: profile.txt (radius, P, mass, density, T, phase from center to surface), model.cfg, run.log, summary.json, structure.png.
    """

    run_name: str | None = RuntimeField(description="REQUIRED. Folder name for this model, e.g. 'GJ1214b_cmf0.325'. Reusing a name overwrites that run.")
    mass_of_core: float = RuntimeField(default=0.325, description="Iron core mass in Earth masses (default 0.325, the Earth-like template).")
    mass_of_mantle: float = RuntimeField(default=0.675, description="Silicate mantle mass in Earth masses (default 0.675).")
    mass_of_hydro: float = RuntimeField(default=0.0, description="Water/ice hydrosphere mass in Earth masses (default 0).")
    mass_of_atm: float = RuntimeField(default=0.0, description="Gas envelope mass in Earth masses (default 0). For a deep H/He envelope also set atm_phasedgm='HHe_tabulated'.")
    surface_pressure_bar: float = RuntimeField(
        default=0.1,
        description="Outer boundary pressure in bar, where the model stops and its radius is defined (default 0.1 bar, roughly the optical transit radius). To sit beneath a TauREx atmosphere use that atmosphere's bottom pressure (TauREx atm_max_pressure in Pa / 1e5).",
    )
    surface_temp: float = RuntimeField(default=300.0, description="Temperature (K) at the outer boundary. Take it from the same level as surface_pressure_bar.")
    temp_jump_1: float = RuntimeField(default=0.0, description="Temperature jump (K) at the atmosphere/hydrosphere boundary, positive = hotter inward. Keep 0 for continuity and at absent interfaces.")
    temp_jump_2: float = RuntimeField(default=0.0, description="Temperature jump (K) at the hydrosphere/mantle boundary.")
    temp_jump_3: float = RuntimeField(default=0.0, description="Temperature jump (K) at the mantle/core boundary.")
    core_phasedgm: str = RuntimeField(default="Fe_default", description="Core phase diagram: 'Fe_default' (hcp + liquid Fe) or 'Fe_fccbcc' (adds low-pressure fcc/bcc Fe).")
    mantle_phasedgm: str = RuntimeField(default="Si_default", description="Mantle phase diagram: 'Si_default', 'Si_simple', 'PREM', 'C_simple' (graphite/diamond) or 'SiC'.")
    hydro_phasedgm: str = RuntimeField(default="water_default", description="Hydrosphere phase diagram: 'water_default', 'water_tabulated' (AQUA) or 'water_legacy'.")
    atm_phasedgm: str = RuntimeField(default="gas_default", description="Atmosphere phase diagram: 'gas_default' (ideal gas) or 'HHe_tabulated' (Chabrier & Debras 2021 H/He above 100 bar).")
    timeout: int = RuntimeField(default=600, description="Seconds before the solver is stopped (default 600).")

    base_directory: str = StateField(description="ASTER workspace directory.")
    magrathea_directory: str = StateField(default="", description="Root of a built MAGRATHEA checkout (planet, run/mode0.cfg, tabulated/). Empty = MAGRATHEA_DIR.")

    def _run(self):
        if not self.run_name:
            raise ValueError("run_name is required.")
        masses = [float(self.mass_of_core), float(self.mass_of_mantle), float(self.mass_of_hydro), float(self.mass_of_atm)]
        if not all(math.isfinite(m) and m >= 0 for m in masses) or sum(masses) <= 0:
            raise ValueError(f"Layer masses must be finite, nonnegative and sum to a positive total, got {masses} (Earth masses).")
        p_bar, t_surface = float(self.surface_pressure_bar), float(self.surface_temp)
        if not (math.isfinite(p_bar) and p_bar > 0 and math.isfinite(t_surface) and t_surface > 0):
            raise ValueError("surface_pressure_bar and surface_temp must be finite and positive.")
        phase_diagrams = {key: getattr(self, key) for key in PHASE_DIAGRAMS}
        for key, value in phase_diagrams.items():
            if value not in PHASE_DIAGRAMS[key]:
                raise ValueError(f"Unknown {key} {value!r}. Choose one of {PHASE_DIAGRAMS[key]}.")

        root = _magrathea_checkout(self.magrathea_directory)
        run_dir = Path(self.base_directory).resolve() / "magrathea" / _safe_name(self.run_name)
        run_dir.mkdir(parents=True, exist_ok=True)

        settings = {
            "input_mode": 0,
            "mass_of_core": repr(masses[0]), 
            "mass_of_mantle": repr(masses[1]),
            "mass_of_hydro": repr(masses[2]), 
            "mass_of_atm": repr(masses[3]),
            "surface_temp": repr(t_surface),
            "temp_jump_1": repr(float(self.temp_jump_1)), 
            "temp_jump_2": repr(float(self.temp_jump_2)), 
            "temp_jump_3": repr(float(self.temp_jump_3)),
            "P_surface": repr(p_bar * 1e6),  # MAGRATHEA wants microbar
            **{key: f'"{value}"' for key, value in phase_diagrams.items()},
        }
        template = (root / "run" / "mode0.cfg").read_text()
        profile = run_dir / "profile.txt"

        # MAGRATHEA's parser drops all whitespace and stops at '#', and the profile is opened in append mode the solver writes into a fresh temporary folder and the profile is moved into the workspace afterwards
        with tempfile.TemporaryDirectory(prefix="magrathea_") as scratch:
            scratch_profile = Path(scratch) / "profile.txt"
            if re.search(r"[\s#]", str(scratch_profile)):
                raise RuntimeError(f"Temporary path {scratch_profile} contains whitespace or '#', which MAGRATHEA's config parser cannot read.")
            scratch_cfg = Path(scratch) / "model.cfg"
            scratch_cfg.write_text(_write_config(template, {**settings, "output_file": f'"{scratch_profile}"'}))
            try:
                completed = subprocess.run(
                    [str(root / "planet"), str(scratch_cfg)], cwd=root, capture_output=True, text=True, timeout=self.timeout,
                )
            except subprocess.TimeoutExpired:
                raise RuntimeError(f"MAGRATHEA did not finish within {self.timeout} s for masses {masses} M_earth.")
            log = completed.stdout + (f"\n[stderr]\n{completed.stderr}" if completed.stderr.strip() else "")
            profile.unlink(missing_ok=True)
            if scratch_profile.is_file():
                shutil.move(str(scratch_profile), profile)

        # Saved config points at the workspace profile so it can be rerun by hand from the checkout root when that path is parser-safe
        (run_dir / "model.cfg").write_text(_write_config(template, {**settings, "output_file": f'"{profile}"'}))
        (run_dir / "run.log").write_text(log)

        revision = _revision(root)
        rows = _parse_profile(profile) if profile.is_file() else []
        failed = [flag for flag in FAILED_FLAGS if flag in log]
        if completed.returncode != 0 or failed or len(rows) < 2:
            reason = ", ".join(failed) or (f"exit code {completed.returncode}" if completed.returncode else "no profile written")
            tail = "\n".join(log.strip().splitlines()[-8:])
            raise RuntimeError(f"MAGRATHEA Mode 0 failed ({reason}) for masses {masses} M_earth. Config and log kept in {run_dir}.\n{tail}")

        warnings = [line.strip() for line in log.splitlines() if any(flag in line for flag in UNRELIABLE_FLAGS)]
        dummy_phases = sorted({r["phase"] for r in rows if "Dummy" in r["phase"]})
        if dummy_phases:
            warnings.append(f"Profile passes through placeholder (dummy) EOS: {', '.join(dummy_phases)}.")

        surface, center = rows[-1], rows[0]
        total_mass = sum(masses)
        for label, actual, expected in [("mass", surface["mass"], total_mass), ("pressure", surface["pressure_GPa"], p_bar * 1e-4), ("temperature", surface["temperature"], t_surface)]:
            if not math.isclose(actual, expected, rel_tol=1e-5):
                warnings.append(f"Surface {label} {actual:g} does not match the requested {expected:g}.")
        notes = []
        for jump, layer in [(self.temp_jump_1, 3), (self.temp_jump_2, 2), (self.temp_jump_3, 1)]:
            if jump and not (masses[layer] > 0 and masses[layer - 1] > 0):
                notes.append(f"A temperature jump is set at the {LAYERS[layer - 1]}/{LAYERS[layer]} interface, but one of those layers is absent. MAGRATHEA still applies it, which shifts the surface temperature away from surface_temp; set it to 0.")

        radius_m, mass_kg = surface["radius"] * R_EARTH_M, total_mass * M_EARTH_KG
        interfaces = _interfaces(rows, masses)
        summary = {
            "run_name": self.run_name,
            "status": "unreliable" if warnings else "ok",
            "warnings": warnings,
            "notes": notes,
            "inputs": {"masses_Mearth": dict(zip(LAYERS, masses)), "surface_pressure_bar": p_bar, "surface_temp_K": t_surface,
                       "temp_jumps_K": {"atmosphere/hydrosphere": self.temp_jump_1, "hydrosphere/mantle": self.temp_jump_2, "mantle/core": self.temp_jump_3},
                       **phase_diagrams},
            "surface": {"radius_Rearth": surface["radius"], "mass_Mearth": surface["mass"], "pressure_bar": surface["pressure_GPa"] * 1e4,
                        "temperature_K": surface["temperature"], "density_g_cm3": surface["density"], "phase": surface["phase"],
                        "gravity_m_s2": G_SI * mass_kg / radius_m**2},
            "center": {"pressure_GPa": center["pressure_GPa"], "temperature_K": center["temperature"], "density_g_cm3": center["density"], "phase": center["phase"]},
            "interfaces": interfaces,
            "phases_used": list(dict.fromkeys(r["phase"] for r in rows)),
            "taurex": {"planet_radius_RJup": radius_m / R_JUP_M, "planet_mass_MJup": mass_kg / M_JUP_KG,
                       "atm_max_pressure_Pa": p_bar * 1e5, "planet_temp_K": t_surface},
            "magrathea_revision": revision,
            "files": {name: str(run_dir / name) for name in ("profile.txt", "model.cfg", "run.log", "summary.json", "structure.png")},
        }
        (run_dir / "summary.json").write_text(json.dumps(summary, indent=2))
        _plot_structure(rows, interfaces, f"MAGRATHEA Mode 0: {self.run_name} ({total_mass:g} M$_\\oplus$)", run_dir / "structure.png")

        s = summary["surface"]
        lines = [f"MAGRATHEA Mode 0 '{self.run_name}' (revision {revision}): status {summary['status'].upper()}"]
        lines += [f"  WARNING: {w}" for w in warnings]
        lines += [f"  Note: {n}" for n in notes]
        lines.append(f"Layer masses (M_earth): core {masses[0]:g}, mantle {masses[1]:g}, hydrosphere {masses[2]:g}, atmosphere {masses[3]:g} (total {total_mass:g})")
        lines.append(f"Radius at {s['pressure_bar']:g} bar, {s['temperature_K']:g} K: {s['radius_Rearth']:.6f} R_earth, g = {s['gravity_m_s2']:.3f} m/s^2, outer phase {s['phase']}")
        lines.append(f"Center: {center['pressure_GPa']:.4g} GPa, {center['temperature']:.5g} K, {center['density']:.4g} g/cm^3 ({center['phase']})")
        for interface in interfaces:
            if "radius_Rearth" in interface:
                temperature = f"{interface['temperature_inner_K']:.5g} K"
                if not math.isclose(interface["temperature_inner_K"], interface["temperature_outer_K"]):
                    temperature = f"{interface['temperature_inner_K']:.5g} K (inner) / {interface['temperature_outer_K']:.5g} K (outer)"
                lines.append(f"Interface {interface['between']}: {interface['radius_Rearth']:.6f} R_earth, {interface['pressure_bar']:.5g} bar, {temperature}")
            else:
                low, high = interface["unresolved_radius_range_Rearth"]
                lines.append(f"Interface {interface['between']}: not resolved in the profile, between {low} and {high} R_earth")
        t = summary["taurex"]
        lines.append(f"For RunTaurexTransmissionModelTool: planet_radius={t['planet_radius_RJup']:.6g} (RJup), planet_mass={t['planet_mass_MJup']:.6g} (MJup), atm_max_pressure={t['atm_max_pressure_Pa']:.6g} (Pa), planet_temp={t['planet_temp_K']:g} (K)")
        lines.append(f"Phases used: {', '.join(summary['phases_used'])}")
        lines.append(f"Saved to {run_dir}: profile.txt, model.cfg, run.log, summary.json, structure.png")
        lines.append("")
        lines.append(MAGRATHEA_CITATION_NOTICE)
        return "\n".join(lines)


# Mode 4: composition finder (compfinder() in src/compfind.cpp)
MODE4_COMBINATIONS = [("mantle", "hydrosphere"), ("mantle", "atmosphere"), ("hydrosphere", "atmosphere")]

MODE4_STATUS = {
    "ok": "solved, model radius matches the target within r_error",
    "too_dense": "target radius is below the model with none of the found layer (planet denser than the held layers allow)",
    "no_solution": "MAGRATHEA wrote no row, usually because the planet is too dense at this PMR (it then also skips the higher PMRs of that sample), occasionally because the secant search stepped below zero",
    "too_large": "even 100% of the found layer cannot reach the target radius (MAGRATHEA returned negative held-layer masses)",
    "not_converged": "MAGRATHEA stopped after 30 secant iterations without matching the radius",
    "not_run": "the run hit the timeout before this case was solved",
}

def _is_float(text: str) -> bool:
    try:
        float(text)
        return True
    except ValueError:
        return False

def _percentile(values: list[float], q: float) -> float:
    ordered = sorted(values)
    if not ordered:
        return float("nan")
    position = (len(ordered) - 1) * q / 100
    low, high = math.floor(position), math.ceil(position)
    return ordered[low] + (ordered[high] - ordered[low]) * (position - low)

def _read_samples_file(path: Path) -> list[tuple[float, float]]:
    """Mass (M_earth) and radius (R_earth) from the first two numeric columns, header and comment lines are skipped."""
    samples = []
    for line in path.read_text().splitlines():
        parts = line.replace(",", " ").split()
        if len(parts) >= 2 and _is_float(parts[0]) and _is_float(parts[1]):
            samples.append((float(parts[0]), float(parts[1])))
    return samples

def _parse_mode4_output(path: Path, samples: list[tuple[float, float]], pmr_grid: list[int], outer_index: int):
    """Assign each row of MAGRATHEA's Mode 4 output to its sample index, PMR in tenths of a percent
    MAGRATHEA writes rows in loop order (samples, then ascending PMR) but leaves out unsolved cases and has no PMR column, so the PMR is recovered from the two held masses and a row moves on to the next sample when its mass/radius differs or its PMR does not increase.
    """
    assigned, last_assigned = {}, (-1, None)
    i, last_pmr = 0, None
    for line in path.read_text().splitlines()[1:]:
        parts = line.split()
        if len(parts) < 3 or not (_is_float(parts[0]) and _is_float(parts[1])):
            continue
        if len(parts) == 10 and all(_is_float(p) for p in parts):
            values = [float(p) for p in parts]
            masses, radii, target = values[1:5], values[5:9], values[9]
            held = masses[0] + masses[outer_index]
            pmr = min(pmr_grid, key=lambda g: abs(g - 1000 * masses[outer_index] / held)) if held else pmr_grid[0]
            row = {"masses": masses, "radii": radii}
        else:  # "<M> <R> Radius too small for mass.", only written at PMR 0
            target, pmr, row = float(parts[1]), pmr_grid[0], {"too_dense": True}
        mass = float(parts[0])
        while i < len(samples):
            m, r = samples[i]
            if math.isclose(mass, m, rel_tol=1e-5) and math.isclose(target, r, rel_tol=1e-5) and (last_pmr is None or pmr > last_pmr):
                break
            i, last_pmr = i + 1, None
        if i >= len(samples):
            break
        assigned[(i, pmr)] = row
        last_pmr, last_assigned = pmr, (i, pmr)
    return assigned, last_assigned


def _plot_mode4(records: list[dict], pmr_values: list[float], found_layer: str, title: str, path: Path) -> bool:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    ok = [r for r in records if r["status"] == "ok"]
    fig, ax = plt.subplots(figsize=(7, 4.5))
    if len(pmr_values) > 1:
        x, med, low, high, solved = [], [], [], [], []
        for pmr in pmr_values:
            fractions = [r["found_fraction"] for r in ok if r["pmr"] == pmr]
            if fractions:
                x.append(pmr)
                med.append(_percentile(fractions, 50))
                low.append(med[-1] - _percentile(fractions, 16))
                high.append(_percentile(fractions, 84) - med[-1])
                solved.append((len(fractions), sum(r["pmr"] == pmr for r in records)))
        if not x:
            plt.close(fig)
            return False
        ax.errorbar(x, med, yerr=[low, high], fmt="-", color="k", capsize=3)
        # Open markers where only part of the samples were solved: that median covers a biased subset (the denser samples drop out first)
        for xi, mi, (n_ok, n_all) in zip(x, med, solved):
            ax.plot(xi, mi, "o", color="k", mfc="k" if n_ok == n_all else "white", zorder=3)
            ax.annotate(f"{n_ok}/{n_all}", (xi, mi), textcoords="offset points", xytext=(6, 6), fontsize=8)
        ax.set_xlabel("PMR (%) = outer / (core + outer) held mass")
        ax.set_ylabel(f"{found_layer} mass fraction" + (" (median, 16-84%)" if len(ok) > len(x) else ""))
        if any(n_ok < n_all for n_ok, n_all in solved):
            ax.text(0.01, 0.01, "open marker: not all samples solved at this PMR (label = solved/total)", transform=ax.transAxes, fontsize=7, color="0.4")
    elif len(ok) >= 2:
        ax.hist([r["found_fraction"] for r in ok], bins=min(40, max(5, len(ok) // 5)), color="0.4")
        ax.set_xlabel(f"{found_layer} mass fraction")
        ax.set_ylabel("samples")
    else:
        plt.close(fig)
        return False
    ax.set_title(title)
    fig.tight_layout()
    fig.savefig(path, dpi=150)
    plt.close(fig)
    return True


class RunMagratheaMode4(_MagratheaBaseTool):
    """Run MAGRATHEA Mode 4, the composition finder: from an observed planet mass and radius (one value, Gaussian uncertainties, or a file of posterior samples) find the mass of one layer that reproduces the radius, while two other layers are held at a fixed mass ratio. Each step is a full Mode 0 interior solve, and MAGRATHEA root-finds with a secant search (tolerance r_error, max 30 iterations).

    Mode 4 is a 3-layer model (the fourth layer is zero). The inner held layer is always the core. Valid (held_outer_layer, find_layer) pairs:
      - ('mantle', 'hydrosphere'): how much water does a rocky core+mantle planet need? (default)
      - ('mantle', 'atmosphere'): how much gas envelope on a rocky planet? Use atm_phasedgm='HHe_tabulated' for H/He.
      - ('hydrosphere', 'atmosphere'): gas on an iron+water planet (no mantle).
    The held ratio is the partial mass ratio PMR (%) = outer / (core + outer) * 100, so PMR 67.5 = Earth-like core:mantle 32.5:67.5 and PMR 0 = pure iron. pmr_min/pmr_max/pmr_step sweep it (multiples of 0.1).

    Returns, per PMR, the found-layer mass fraction (median and 16-84% range over samples) and how many cases were solved, too dense (no amount of the layer is small enough), too large (even 100% is not enough) or not converged. Takes about 2s per sample per PMR for water, more with gas, so 500 samples x 5 PMRs is over an hour; keep it under the timeout.

    Saved to workspace/magrathea/<run_name>/: samples.txt (input M, R), solutions.txt (MAGRATHEA's raw output), solutions.csv (every sample x PMR with status, layer masses, mass fractions, interface radii), model.cfg, run.log, summary.json, composition.png.
    """

    run_name: str | None = RuntimeField(description="REQUIRED. Folder name for this run, e.g. 'K2-18b_water'. Reusing a name overwrites that run.")
    planet_mass: float = RuntimeField(default=0.0, description="Planet mass in Earth masses. Give planet_mass + planet_radius, or samples_file (0 = not given).")
    planet_radius: float = RuntimeField(default=0.0, description="Planet radius in Earth radii, at the surface_pressure_bar level (0 = not given).")
    planet_mass_err: float = RuntimeField(default=0.0, description="1-sigma mass uncertainty (M_earth). If this or planet_radius_err is > 0, n_samples Gaussian (M, R) draws are solved (truncated at > 0).")
    planet_radius_err: float = RuntimeField(default=0.0, description="1-sigma radius uncertainty (R_earth).")
    n_samples: int = RuntimeField(default=200, description="Number of Gaussian (M, R) draws when an uncertainty is given (default 200).")
    seed: int = RuntimeField(default=42, description="Random seed for the Gaussian draws.")
    samples_file: str = RuntimeField(default="", description="Instead of planet_mass/planet_radius: a text/CSV file (path relative to the workspace, or absolute) whose first two numeric columns are mass (M_earth) and radius (R_earth), e.g. posterior samples. Header lines are skipped.")
    find_layer: str = RuntimeField(default="hydrosphere", description="Layer whose mass is solved for: 'hydrosphere' or 'atmosphere'.")
    held_outer_layer: str = RuntimeField(default="mantle", description="Layer held at a fixed ratio with the core: 'mantle' or 'hydrosphere' (the latter only with find_layer='atmosphere').")
    pmr_min: float = RuntimeField(default=67.5, description="Partial mass ratio (%) = held_outer / (core + held_outer) * 100. Default 67.5 = Earth-like core:mantle. Multiple of 0.1.")
    pmr_max: float = RuntimeField(default=0.0, description="Upper end of a PMR sweep (%). Values <= pmr_min (default) solve only pmr_min.")
    pmr_step: float = RuntimeField(default=1.0, description="PMR sweep step (%), multiple of 0.1.")
    r_error: float = RuntimeField(default=1e-4, description="Relative radius tolerance of the secant search (default 1e-4).")
    surface_pressure_bar: float = RuntimeField(default=0.1, description="Outer boundary pressure in bar where the radius is defined (default 0.1 bar, roughly the optical transit radius).")
    surface_temp: float = RuntimeField(default=300.0, description="Temperature (K) at the outer boundary.")
    temp_jump_1: float = RuntimeField(default=0.0, description="Temperature jump (K) at the atmosphere/hydrosphere boundary, positive = hotter inward. Keep 0 at absent interfaces.")
    temp_jump_2: float = RuntimeField(default=0.0, description="Temperature jump (K) at the hydrosphere/mantle boundary.")
    temp_jump_3: float = RuntimeField(default=0.0, description="Temperature jump (K) at the mantle/core boundary.")
    core_phasedgm: str = RuntimeField(default="Fe_default", description="Core phase diagram: 'Fe_default' or 'Fe_fccbcc'.")
    mantle_phasedgm: str = RuntimeField(default="Si_default", description="Mantle phase diagram: 'Si_default', 'Si_simple', 'PREM', 'C_simple' or 'SiC'.")
    hydro_phasedgm: str = RuntimeField(default="water_default", description="Hydrosphere phase diagram: 'water_default', 'water_tabulated' (AQUA) or 'water_legacy'.")
    atm_phasedgm: str = RuntimeField(default="gas_default", description="Atmosphere phase diagram: 'gas_default' (ideal gas) or 'HHe_tabulated' (Chabrier & Debras 2021 H/He above 100 bar).")
    timeout: int = RuntimeField(default=3000, description="Seconds before MAGRATHEA is stopped (default 3000); cases solved by then are still reported.")

    base_directory: str = StateField(description="ASTER workspace directory.")
    magrathea_directory: str = StateField(default="", description="Root of a built MAGRATHEA checkout (planet, run/mode4.cfg, tabulated/). Empty = MAGRATHEA_DIR.")

    def _samples(self) -> tuple[list[tuple[float, float]], str]:
        if self.samples_file:
            if self.planet_mass or self.planet_radius:
                raise ValueError("Give either samples_file or planet_mass/planet_radius, not both.")
            path = Path(os.path.expanduser(self.samples_file))
            if not path.is_absolute():
                path = Path(self.base_directory).resolve() / path
            if not path.is_file():
                raise ValueError(f"samples_file {path} does not exist.")
            return _read_samples_file(path), f"{path}"
        if not (self.planet_mass and self.planet_radius):
            raise ValueError("Give planet_mass and planet_radius (with optional planet_mass_err/planet_radius_err), or samples_file.")
        mass, radius = float(self.planet_mass), float(self.planet_radius)
        mass_err, radius_err = float(self.planet_mass_err or 0), float(self.planet_radius_err or 0)
        if mass_err < 0 or radius_err < 0:
            raise ValueError("planet_mass_err and planet_radius_err must be >= 0.")
        if mass_err == 0 and radius_err == 0:
            return [(mass, radius)], f"single planet M = {mass:g} M_earth, R = {radius:g} R_earth"
        n = int(self.n_samples)
        if not 2 <= n <= 100000:
            raise ValueError("n_samples must be between 2 and 100000.")
        rng = random.Random(self.seed)

        def draw(mean, sigma):
            for _ in range(1000):
                value = rng.gauss(mean, sigma)
                if value > 0:
                    return value
            raise ValueError(f"Could not draw a positive value from N({mean}, {sigma}).")

        samples = [(draw(mass, mass_err), draw(radius, radius_err)) for _ in range(n)]
        return samples, f"{n} Gaussian draws of M = {mass:g} +/- {mass_err:g} M_earth, R = {radius:g} +/- {radius_err:g} R_earth (seed {self.seed})"

    def _run(self):
        if not self.run_name:
            raise ValueError("run_name is required.")
        find, outer = self.find_layer, self.held_outer_layer
        if (outer, find) not in MODE4_COMBINATIONS:
            raise ValueError(
                f"Mode 4 cannot hold core+{outer} and find {find}. Valid (held_outer_layer, find_layer) pairs: {MODE4_COMBINATIONS}. MAGRATHEA's compfinder only works with the core as inner held layer and the found layer outside both held layers."
            )
        outer_index, find_index = LAYERS.index(outer), LAYERS.index(find)
        absent_index = ({0, 1, 2, 3} - {0, outer_index, find_index}).pop()

        pmr_max = max(float(self.pmr_min), float(self.pmr_max or 0))
        tenths = [float(self.pmr_min) * 10, float(pmr_max) * 10, float(self.pmr_step) * 10]
        if not all(math.isfinite(t) and abs(t - round(t)) < 1e-6 for t in tenths):
            raise ValueError("pmr_min, pmr_max and pmr_step must be multiples of 0.1.")
        pmr_lo, pmr_hi, pmr_step = (round(t) for t in tenths)
        if not (0 <= pmr_lo <= pmr_hi <= 1000 and pmr_step > 0):
            raise ValueError("Need 0 <= pmr_min <= pmr_max <= 100 and pmr_step > 0.")
        pmr_grid = list(range(pmr_lo, pmr_hi + 1, pmr_step))

        r_error = float(self.r_error)
        if not (math.isfinite(r_error) and 0 < r_error < 0.1):
            raise ValueError("r_error must be between 0 and 0.1.")
        p_bar, t_surface = float(self.surface_pressure_bar), float(self.surface_temp)
        if not (math.isfinite(p_bar) and p_bar > 0 and math.isfinite(t_surface) and t_surface > 0):
            raise ValueError("surface_pressure_bar and surface_temp must be finite and positive.")
        phase_diagrams = {key: getattr(self, key) for key in PHASE_DIAGRAMS}
        for key, value in phase_diagrams.items():
            if value not in PHASE_DIAGRAMS[key]:
                raise ValueError(f"Unknown {key} {value!r}. Choose one of {PHASE_DIAGRAMS[key]}.")

        samples, sample_source = self._samples()
        if not samples:
            raise ValueError(f"No mass/radius samples found ({sample_source}).")
        bad = [s for s in samples if not all(math.isfinite(x) and x > 0 for x in s)]
        if bad:
            raise ValueError(f"Masses and radii must be finite and positive, got e.g. {bad[0]}.")

        root = _magrathea_checkout(self.magrathea_directory, "run/mode4.cfg")
        run_dir = Path(self.base_directory).resolve() / "magrathea" / _safe_name(self.run_name)
        run_dir.mkdir(parents=True, exist_ok=True)

        # compfinder() turns PMR values into integers with static_cast<int>(PMR*10), which truncates (2.3 -> 22). A 1e-4 nudge keeps the intended tenth without changing the physics, since the held fraction is then computed from that integer.
        settings = {
            "input_mode": 4,
            "find_layer": find_index + 1, "layer_outer": outer_index + 1, "layer_inner": 1,
            "PMR_min": f"{pmr_lo / 10 + 1e-4:.4f}", "PMR_max": f"{pmr_hi / 10 + 1e-4:.4f}", "PMR_step": f"{pmr_step / 10 + 1e-4:.4f}",
            "R_error": repr(r_error),
            "surface_temp": repr(t_surface),
            "temp_jump_1": repr(float(self.temp_jump_1)), "temp_jump_2": repr(float(self.temp_jump_2)), "temp_jump_3": repr(float(self.temp_jump_3)),
            "P_surface": repr(p_bar * 1e6),  # MAGRATHEA wants microbar
            **{key: f'"{value}"' for key, value in phase_diagrams.items()},
        }
        template = (root / "run" / "mode4.cfg").read_text()
        samples_text = "M (Earth-masses)\tR (Earth-radii)\n" + "".join(f"{m!r} {r!r}\n" for m, r in samples)
        samples_path, solutions_path = run_dir / "samples.txt", run_dir / "solutions.txt"
        samples_path.write_text(samples_text)

        # Same as Mode 0: MAGRATHEA's parser can't read paths with whitespace, so input and output live in a temporary folder during the run
        timed_out = False
        with tempfile.TemporaryDirectory(prefix="magrathea_") as scratch:
            scratch_in, scratch_out, scratch_cfg = (Path(scratch) / name for name in ("samples.txt", "solutions.txt", "model.cfg"))
            if re.search(r"[\s#]", str(scratch_in)):
                raise RuntimeError(f"Temporary path {scratch_in} contains whitespace or '#', which MAGRATHEA's config parser cannot read.")
            scratch_in.write_text(samples_text)
            scratch_cfg.write_text(_write_config(template, {**settings, "input_file": f'"{scratch_in}"', "output_file": f'"{scratch_out}"'}))
            try:
                completed = subprocess.run([str(root / "planet"), str(scratch_cfg)], cwd=root, capture_output=True, text=True, timeout=self.timeout)
                stdout, stderr, returncode = completed.stdout, completed.stderr, completed.returncode
            except subprocess.TimeoutExpired as expired:
                timed_out, returncode = True, None
                stdout, stderr = (x.decode(errors="replace") if isinstance(x, bytes) else (x or "") for x in (expired.stdout, expired.stderr))
            solutions_path.unlink(missing_ok=True)
            if scratch_out.is_file():
                shutil.move(str(scratch_out), solutions_path)

        # progress counter uses carriage returns; keep the log readable
        log_lines = [line for line in (stdout + (f"\n[stderr]\n{stderr}" if stderr.strip() else "")).replace("\r", "\n").splitlines()
                     if line.strip() and not re.fullmatch(r"\d+%", line.strip())]
        log = "\n".join(log_lines) + "\n"
        (run_dir / "model.cfg").write_text(_write_config(template, {**settings, "input_file": f'"{samples_path}"', "output_file": f'"{solutions_path}"'}))
        (run_dir / "run.log").write_text(log)
        revision = _revision(root)

        failed = [flag for flag in ("does not exist, using default", "Failed to open", "failed to open") if flag in log]
        if failed or (not timed_out and returncode != 0) or not solutions_path.is_file():
            reason = ", ".join(failed) or (f"exit code {returncode}" if returncode else "no output written")
            raise RuntimeError(f"MAGRATHEA Mode 4 failed ({reason}). Config and log kept in {run_dir}.\n" + "\n".join(log_lines[-8:]))

        assigned, (last_i, last_pmr) = _parse_mode4_output(solutions_path, samples, pmr_grid, outer_index)
        tolerance = r_error + 1e-5  # MAGRATHEA prints 6 significant digits
        records = []
        for i, (mass, radius) in enumerate(samples):
            for pmr in pmr_grid:
                row = assigned.get((i, pmr))
                record = {"sample": i, "planet_mass": mass, "planet_radius": radius, "pmr": pmr / 10}
                if row is None:
                    late = timed_out and (i > last_i or (i == last_i and pmr > last_pmr))
                    record["status"] = "not_run" if late else "no_solution"
                elif row.get("too_dense"):
                    record["status"] = "too_dense"
                else:
                    masses, radii = row["masses"], row["radii"]
                    if any(m < 0 for m in masses):
                        record["status"] = "too_large"
                    elif abs(radii[3] - radius) / radius > tolerance:
                        record["status"] = "not_converged"
                    else:
                        record["status"] = "ok"
                    if record["status"] != "too_large":
                        total = sum(masses)
                        record.update({f"mass_{name}": m for name, m in zip(LAYERS, masses)})
                        record.update({f"frac_{name}": m / total for name, m in zip(LAYERS, masses)})
                        record["found_fraction"] = masses[find_index] / total
                        record.update({"R_core_top": radii[0], "R_mantle_top": radii[1], "R_hydrosphere_top": radii[2], "R_planet": radii[3]})
                records.append(record)

        columns = ["sample", "planet_mass", "planet_radius", "pmr", "status", "found_fraction",
                   *[f"mass_{n}" for n in LAYERS], *[f"frac_{n}" for n in LAYERS], "R_core_top", "R_mantle_top", "R_hydrosphere_top", "R_planet"]
        with open(run_dir / "solutions.csv", "w", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=columns)
            writer.writeheader()
            writer.writerows(records)

        per_pmr = []
        for pmr in pmr_grid:
            subset = [r for r in records if r["pmr"] == pmr / 10]
            fractions = [r["found_fraction"] for r in subset if r["status"] == "ok"]
            entry = {"pmr": pmr / 10, f"{outer}_to_core_ratio": f"{pmr / 10:g}:{100 - pmr / 10:g}",
                     "counts": {status: sum(r["status"] == status for r in subset) for status in MODE4_STATUS}}
            if fractions:
                entry["found_fraction"] = {"median": _percentile(fractions, 50), "p16": _percentile(fractions, 16), "p84": _percentile(fractions, 84),
                                           "min": min(fractions), "max": max(fractions)}
            per_pmr.append(entry)

        warnings = sorted({line.strip() for line in log_lines if any(flag in line for flag in UNRELIABLE_FLAGS)})
        if timed_out:
            warnings.append(f"Stopped at the {self.timeout} s timeout; unsolved cases are marked not_run. Use fewer samples/PMRs or a longer timeout.")
        notes = ["MAGRATHEA writes Mode 4 results with 6 significant digits, so layer masses and radii in solutions.csv carry that precision."]
        absent = LAYERS[absent_index]
        for jump, inner_layer, outer_layer in [(self.temp_jump_1, 2, 3), (self.temp_jump_2, 1, 2), (self.temp_jump_3, 0, 1)]:
            if jump and absent_index in (inner_layer, outer_layer):
                notes.append(f"A temperature jump is set at the {LAYERS[inner_layer]}/{LAYERS[outer_layer]} interface, but the {absent} is absent in this Mode 4 setup. MAGRATHEA still applies it, shifting the temperature profile; set it to 0.")
        if find == "atmosphere" and phase_diagrams["atm_phasedgm"] == "gas_default":
            notes.append("The envelope uses the ideal-gas EOS (gas_default). For an H/He envelope atm_phasedgm='HHe_tabulated' is more accurate at depth.")

        runtime = re.search(r"running time ([\d.eE+-]+)s", log)
        summary = {
            "run_name": self.run_name,
            "warnings": warnings,
            "notes": notes,
            "inputs": {"samples": sample_source, "n_samples": len(samples), "find_layer": find, "held_layers": ["core", outer],
                       "pmr_percent": [p / 10 for p in pmr_grid], "r_error": r_error, "surface_pressure_bar": p_bar, "surface_temp_K": t_surface,
                       "temp_jumps_K": {"atmosphere/hydrosphere": self.temp_jump_1, "hydrosphere/mantle": self.temp_jump_2, "mantle/core": self.temp_jump_3},
                       **phase_diagrams},
            "per_pmr": per_pmr,
            "status_meanings": MODE4_STATUS,
            "runtime_s": float(runtime.group(1)) if runtime else None,
            "magrathea_revision": revision,
        }
        title = f"MAGRATHEA Mode 4: {self.run_name}, {find} with core+{outer} held"
        plotted = _plot_mode4(records, [p / 10 for p in pmr_grid], find, title, run_dir / "composition.png")
        if not plotted:
            (run_dir / "composition.png").unlink(missing_ok=True)
        files = ["samples.txt", "solutions.txt", "solutions.csv", "model.cfg", "run.log", "summary.json"] + (["composition.png"] if plotted else [])
        summary["files"] = {name: str(run_dir / name) for name in files}
        (run_dir / "summary.json").write_text(json.dumps(summary, indent=2))

        lines = [f"MAGRATHEA Mode 4 '{self.run_name}' (revision {revision}): {find} mass solved with core and {outer} held at a fixed ratio"
                 + (f", run time {summary['runtime_s']:g} s" if summary["runtime_s"] is not None else "")]
        lines += [f"  WARNING: {w}" for w in warnings]
        lines.append(f"Samples: {sample_source}")
        lines.append(f"Boundary: {p_bar:g} bar, {t_surface:g} K; phase diagrams: " + ", ".join(f"{k.split('_')[0]} {v}" for k, v in phase_diagrams.items()))
        for entry in per_pmr:
            counts = entry["counts"]
            other = ", ".join(f"{status.replace('_', ' ')} {n}" for status, n in counts.items() if status != "ok" and n)
            header = f"PMR {entry['pmr']:g}% (core:{outer} = {100 - entry['pmr']:g}:{entry['pmr']:g}): "
            if "found_fraction" in entry:
                ff = entry["found_fraction"]
                if len(samples) == 1:
                    record = next(r for r in records if r["pmr"] == entry["pmr"])
                    lines.append(header + f"{find} mass fraction {ff['median']:.5g} ({record[f'mass_{find}']:.5g} M_earth); masses core {record['mass_core']:.5g}, "
                                 f"mantle {record['mass_mantle']:.5g}, hydrosphere {record['mass_hydrosphere']:.5g}, atmosphere {record['mass_atmosphere']:.5g} M_earth; "
                                 f"layer tops at {record['R_core_top']:.5g}, {record['R_mantle_top']:.5g}, {record['R_hydrosphere_top']:.5g}, {record['R_planet']:.5g} R_earth")
                else:
                    lines.append(header + f"{find} mass fraction median {ff['median']:.4g} (16-84%: {ff['p16']:.4g}-{ff['p84']:.4g}, range {ff['min']:.4g}-{ff['max']:.4g}), "
                                 f"solved {counts['ok']}/{len(samples)}" + (f"; {other}" if other else ""))
            else:
                lines.append(header + f"no solution ({other})")
        used = {r["status"] for r in records} - {"ok"}
        for status in MODE4_STATUS:
            if status in used:
                lines.append(f"  {status}: {MODE4_STATUS[status]}")
        lines += [f"  Note: {n}" for n in notes[1:]]
        lines.append(f"Saved to {run_dir}: {', '.join(files)}")
        lines.append("")
        lines.append(MAGRATHEA_CITATION_NOTICE.replace(" for the phases listed above", ""))
        return "\n".join(lines)
