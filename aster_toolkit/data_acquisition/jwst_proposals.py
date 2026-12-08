"""
JWST Proposal Analysis Tools
Three tools for analyzing JWST accepted proposal abstracts:

  FetchJWSTProposals      — Import or download/extract structured proposal data
  ClusterJWSTProposals    — Embed proposals, run UMAP + HDBSCAN, generate cluster plot
  PredictObservationMode  — Predict likely observation mode for a new target description

All outputs are written to {base_directory}/jwst_proposals/.
Heavy imports (sentence-transformers, umap, hdbscan) are lazy-loaded inside _run()to avoid slowing down aster startup time.

Requirements (add to requirements.txt):
    anthropic
    sentence-transformers
    umap-learn
    hdbscan
    plotly
"""

import os
import ast
import json
import time
import base64
from pathlib import Path
from typing import Optional
from collections import Counter

from orchestral.tools.base.tool import BaseTool
from orchestral.tools.base.field_utils import RuntimeField, StateField

# Constants 
STSCI_PDF_URL = "https://www.stsci.edu/jwst-program-info/download/jwst/pdf/{proposal_id}/"
EXTRACT_MODEL = "claude-opus-4-8"
EMBED_MODEL = "all-MiniLM-L6-v2"

EXTRACT_PROMPT = """\
You are analyzing a JWST (James Webb Space Telescope) accepted proposal abstract.

Extract the following fields and return ONLY valid JSON, no markdown, no preamble:

{
  "targets": ["list of planet/star system names"],
  "instrument": "NIRSpec | MIRI | NIRCam | NIRISS | FGS",
  "observation_mode": "specific mode e.g. NIRSpec/PRISM, NIRSpec/G140M, NIRCam/grism, MIRI/MRS, MIRI/LRS, NIRISS/SOSS, NIRISS/AMI, Coronagraphy",
  "science_type": "transmission_spectroscopy | emission_spectroscopy | phase_curve | direct_imaging | transit_timing | photometry | high_res_spectroscopy | other",
  "target_type": "hot_jupiter | warm_neptune | sub_neptune | super_earth | terrestrial | brown_dwarf | debris_disk | protoplanetary_disk | other",
  "atmospheric_properties": ["species/properties being probed e.g. H2O, CO2, CH4, haze, clouds, thermal_structure"],
  "science_goals": ["2-4 key objectives as short phrases"],
  "wavelength_range": "e.g. 0.6-5.3 micron — null if not mentioned",
  "n_observations": "number of transits/eclipses/visits if mentioned — null if not",
  "summary": "2-3 sentences capturing the science case and why this target/mode was chosen"
}

Use null for unknown strings, [] for unknown lists.\
"""

#  helpers 

def _download_pdf(proposal_id: str, cache_dir: Path) -> Optional[Path]:
    """Download a PDF from STScI return path or None on failure."""
    import requests
    cache_dir.mkdir(parents=True, exist_ok=True)
    pdf_path = cache_dir / f"{proposal_id}.pdf"
    if pdf_path.exists():
        return pdf_path
    try:
        resp = requests.get(
            STSCI_PDF_URL.format(proposal_id=proposal_id),timeout=30,headers={"User-Agent": "Mozilla/5.0"},
        )
        resp.raise_for_status()
        if not resp.content.startswith(b"%PDF"):
            return None
        pdf_path.write_bytes(resp.content)
        return pdf_path
    except Exception:
        return None


def _extract_info(proposal_id: str, pdf_path: Path, cache_dir: Path) -> Optional[dict]:
    """Extract structured fields from a PDF using Claude."""
    import anthropic
    cache_dir.mkdir(parents=True, exist_ok=True)
    cache_path = cache_dir / f"{proposal_id}.json"
    if cache_path.exists():
        return json.loads(cache_path.read_text())
    try:
        pdf_b64 = base64.standard_b64encode(pdf_path.read_bytes()).decode()
        client = anthropic.Anthropic()
        response = client.messages.create(
            model=EXTRACT_MODEL,
            max_tokens=1024,
            messages=[{
                "role": "user",
                "content": [
                    {
                        "type": "document",
                        "source": {"type": "base64", "media_type": "application/pdf", "data": pdf_b64},
                        "title": f"JWST Proposal {proposal_id}",
                    },
                    {"type": "text", "text": EXTRACT_PROMPT},
                ],
            }],
        )
        text = response.content[0].text.strip()
        if "```" in text:
            text = text.split("```")[1].lstrip("json\n").strip()
        data = json.loads(text)
        data["proposal_id"] = str(proposal_id)
        cache_path.write_text(json.dumps(data, indent=2))
        return data
    except Exception as e:
        print(f"  Extraction failed for {proposal_id}: {e}")
        return None


def _to_embedding_text(info: dict) -> str:
    """Flatten a proposal info dict into a single string for embedding."""
    targets = info.get("targets") or []
    if isinstance(targets, str):
        try:
            targets = ast.literal_eval(targets)
        except Exception:
            targets = [targets]

    atm = info.get("atmospheric_properties") or []
    if isinstance(atm, str):
        try:
            atm = ast.literal_eval(atm)
        except Exception:
            atm = [atm]

    goals = info.get("science_goals") or []
    if isinstance(goals, str):
        try:
            goals = ast.literal_eval(goals)
        except Exception:
            goals = [goals]

    parts = [
        f"Instrument: {info.get('instrument') or 'unknown'}",
        f"Mode: {info.get('observation_mode') or 'unknown'}",
        f"Science type: {info.get('science_type') or 'unknown'}",
        f"Target type: {info.get('target_type') or 'unknown'}",
        f"Targets: {', '.join(targets)}",
        f"Atmosphere: {', '.join(atm)}",
        f"Goals: {'; '.join(goals)}",
        info.get("summary") or "",
    ]
    return " | ".join(p for p in parts if p.split(": ", 1)[-1] not in ("unknown", "", "None", "[]"))


def _load_proposals_csv(csv_path: str):
    """Load proposals CSV; returns pandas DataFrame."""
    import pandas as pd
    df = pd.read_csv(csv_path)
    return df


# FetchJWSTProposals 

class FetchJWSTProposals(BaseTool):
    """
    Prepare JWST proposal data for analysis within ASTER.

    Pass a single `source` string, the tool auto-detects what you gave it:

    **A) Path to an already extracted proposals CSV** (fastest, no API cost):
        source="/Users/epanek1/Desktop/jwst_proposal_analyzer/jwst_proposals_extracted.csv"
        source="jwst_proposals_extracted.csv"   ← relative to workspace
        The file must have columns: proposal_id, instrument, observation_mode,science_type, target_type, targets, atmospheric_properties, science_goals, summary.
        Auto-detected when: file ends in .csv AND has a 'proposal_id' column.

    **B) Path to a TEXOList export CSV** (downloads + extracts with Claude):
        source="trexolist_export.csv"
        The file must have a 'ProposalID' column.
        Requires ANTHROPIC_API_KEY in the .env file.
        Auto-detected when: file ends in .csv AND has a 'ProposalID' column.

    **C) A list of proposal IDs** (downloads + extracts with Claude):
        source="[9825, 1366, 1184, 1274]"
        Requires ANTHROPIC_API_KEY in the .env file.
        Auto-detected when: source starts with '['.

    Output is always saved to: jwst_proposals/proposals.csv
    Run ClusterJWSTProposals next.
    """

    source: str = RuntimeField(
        description=(
            "What proposals to load. Provide ONE of:\n"
            "(A) Path to an already-extracted proposals CSV "
            "(has 'proposal_id' column — output of jwst_analyzer.py). "
            "Example: '/Users/epanek1/Desktop/jwst_proposal_analyzer/jwst_proposals_extracted.csv'\n"
            "(B) Path to a TEXOList export CSV with a 'ProposalID' column. "
            "Example: 'trexolist_export.csv'\n"
            "(C) A Python list of proposal IDs as a string. "
            "Example: '[9825, 1366, 1184]'\n"
            "The tool auto-detects which type you provided."
        ),
    )
    delay: float = RuntimeField(
        default=2.0,
        description="Seconds between Claude API calls (only used when fetching fresh proposals).",
    )

    base_directory: str = StateField()

    def _resolve_path(self, s: str, workspace: Path):
        """Try to find a file at s, handling stripped leading slashes."""
        candidates = [
            Path(s),
            Path("/" + s.lstrip("/")),
            workspace / s,
        ]
        return next((p for p in candidates if p.exists()), None)

    def _run(self) -> str:
        import pandas as pd

        workspace = Path(self.base_directory)
        out_dir = workspace / "jwst_proposals"
        out_dir.mkdir(parents=True, exist_ok=True)
        out_csv = out_dir / "proposals.csv"

        source = self.source.strip()

        # ── Mode C: list of IDs ────────────────────────────────────────────
        if source.startswith("["):
            try:
                ids = [int(i) for i in ast.literal_eval(source)]
            except Exception:
                return f"Error: could not parse proposal ID list: {source}"
            return self._fetch_and_extract(ids, out_dir, out_csv)

        # ── CSV file: detect type by columns ──────────────────────────────
        if not source.lower().endswith(".csv"):
            return (
                f"Error: could not interpret source '{source}'.\n"
                "Provide a .csv file path or a list like '[9825, 1366]'."
            )

        path = self._resolve_path(source, workspace)
        if path is None:
            tried = [Path(source), Path("/" + source.lstrip("/")), workspace / source]
            return "Error: file not found. Tried:\n" + "\n".join(f"  {p}" for p in tried)

        df_raw = pd.read_csv(path)
        cols_lower = [c.lower().replace("_", "") for c in df_raw.columns]

        # Already-extracted CSV → has 'proposal_id' (lowercase)
        if "proposalid" in cols_lower and "instrument" in cols_lower:
            df_raw.to_csv(out_csv, index=False)
            instr_counts = df_raw.get("instrument", pd.Series()).value_counts()
            return (
                f"Imported {len(df_raw)} proposals from {path.name}\n"
                f"Saved to: jwst_proposals/proposals.csv\n\n"
                f"Columns: {', '.join(df_raw.columns.tolist())}\n\n"
                f"Instrument distribution:\n"
                + "\n".join(f"  {v}: {c}" for v, c in instr_counts.items())
                + "\n\nRun ClusterJWSTProposals next."
            )

        # TEXOList CSV → has 'ProposalID' but no 'instrument'
        id_col = next(
            (c for c in df_raw.columns if c.lower().replace("_", "") in
             ("proposalid", "pid", "programid")),
            None,
        )
        if id_col is None:
            return (
                f"Error: '{path.name}' doesn't look like an extracted proposals CSV "
                f"or a TEXOList CSV.\nFound columns: {', '.join(df_raw.columns)}"
            )
        ids = df_raw[id_col].dropna().astype(int).unique().tolist()
        return self._fetch_and_extract(ids, out_dir, out_csv)

    def _fetch_and_extract(self, ids: list, out_dir: Path, out_csv: Path) -> str:
        import pandas as pd

        pdf_cache = out_dir / "pdfs"
        extract_cache = out_dir / "extracted"
        results = []
        n = len(ids)

        for i, pid in enumerate(ids, 1):
            pid = str(pid)
            print(f"[{i}/{n}] Proposal {pid}")
            pdf_path = _download_pdf(pid, pdf_cache)
            if pdf_path is None:
                print(f"  Download failed for {pid}")
                continue
            info = _extract_info(pid, pdf_path, extract_cache)
            if info:
                results.append(info)
            if i < n:
                time.sleep(self.delay)

        if not results:
            return "Error: no proposals processed. Check ANTHROPIC_API_KEY in .env."

        df = pd.DataFrame(results)
        df.to_csv(out_csv, index=False)

        return (
            f"Processed {len(results)}/{n} proposals.\n"
            f"Saved to: jwst_proposals/proposals.csv\n\n"
            f"Instrument distribution:\n"
            + "\n".join(f"  {v}: {c}" for v, c in df["instrument"].value_counts().items())
            + "\n\nObservation mode distribution:\n"
            + "\n".join(f"  {v}: {c}" for v, c in df["observation_mode"].value_counts().items())
            + "\n\nRun ClusterJWSTProposals next."
        )


# ─── Tool 2: ClusterJWSTProposals ─────────────────────────────────────────────

class ClusterJWSTProposals(BaseTool):
    """
    Embed JWST proposals with sentence-transformers, reduce to 2D with UMAP,
    and cluster with HDBSCAN.

    **Prerequisites:** Run FetchJWSTProposals first to create jwst_proposals/proposals.csv.

    **Outputs (in jwst_proposals/):**
    - proposals_clustered.csv   — proposals with umap_x, umap_y, cluster columns
    - embeddings.npy            — proposal embeddings (needed by PredictObservationMode)
    - cluster_plot.html         — interactive Plotly scatter plot (open in browser)

    Each point in the plot is one proposal. Points close together share similar
    science cases. The axes (UMAP 1, UMAP 2) have no physical meaning — only
    relative distances matter.

    **color_by options:** observation_mode | science_type | instrument | target_type | cluster
    """

    proposals_file: str = RuntimeField(
        default="jwst_proposals/proposals.csv",
        description=(
            "Path to the proposals CSV (relative to base_directory). "
            "This is the output of FetchJWSTProposals."
        ),
    )
    color_by: str = RuntimeField(
        default="observation_mode",
        description=(
            "Which field to use for cluster plot coloring. "
            "Options: observation_mode | science_type | instrument | target_type | cluster"
        ),
    )
    n_neighbors: int = RuntimeField(
        default=15,
        description="UMAP n_neighbors — controls how tightly local vs global structure is preserved. "
                    "Smaller = more local clusters. Use 5-10 for small datasets, 15-30 for large ones.",
    )
    min_cluster_size: int = RuntimeField(
        default=3,
        description="HDBSCAN minimum cluster size. Points in groups smaller than this are marked as noise (-1).",
    )

    base_directory: str = StateField()

    def _run(self) -> str:
        import numpy as np
        import pandas as pd
        from sentence_transformers import SentenceTransformer
        import umap
        import hdbscan as hdb

        workspace = Path(self.base_directory)
        csv_path = workspace / self.proposals_file
        if not csv_path.exists():
            return f"Error: {self.proposals_file} not found. Run FetchJWSTProposals first."

        df = pd.read_csv(csv_path)
        if len(df) < 3:
            return f"Error: need at least 3 proposals to cluster, found {len(df)}."

        out_dir = workspace / "jwst_proposals"

        # ── Embed ──────────────────────────────────────────────────────────
        print("Loading sentence-transformer model (first run downloads ~90 MB)...")
        embedder = SentenceTransformer(EMBED_MODEL)
        texts = [_to_embedding_text(row.to_dict()) for _, row in df.iterrows()]
        embeddings = embedder.encode(texts, show_progress_bar=True, normalize_embeddings=True)
        np.save(out_dir / "embeddings.npy", embeddings)

        # ── UMAP ──────────────────────────────────────────────────────────
        n_nb = min(self.n_neighbors, len(df) - 1)
        print(f"Running UMAP (n_neighbors={n_nb})...")
        reducer = umap.UMAP(n_neighbors=n_nb, n_components=2, metric="cosine", random_state=42)
        coords = reducer.fit_transform(embeddings)

        # ── HDBSCAN ───────────────────────────────────────────────────────
        min_cs = max(2, self.min_cluster_size)
        clusterer = hdb.HDBSCAN(min_cluster_size=min_cs, metric="euclidean")
        labels = clusterer.fit_predict(coords)

        df["umap_x"] = coords[:, 0]
        df["umap_y"] = coords[:, 1]
        df["cluster"] = labels

        n_clusters = len(set(labels)) - (1 if -1 in labels else 0)
        n_noise = int((labels == -1).sum())

        clustered_csv = out_dir / "proposals_clustered.csv"
        df.to_csv(clustered_csv, index=False)

        # ── Plot ───────────────────────────────────────────────────────────
        plot_path = out_dir / "cluster_plot.html"
        color_col = self.color_by if self.color_by in df.columns else "observation_mode"
        hover_cols = [c for c in ["proposal_id", "targets", "instrument",
                                   "observation_mode", "science_type", "summary"]
                      if c in df.columns]
        try:
            import plotly.express as px
            fig = px.scatter(
                df, x="umap_x", y="umap_y",
                color=color_col,
                hover_data=hover_cols,
                title=f"JWST proposals — colored by {color_col} ({len(df)} proposals, {n_clusters} clusters)",
                labels={"umap_x": "UMAP 1", "umap_y": "UMAP 2"},
            )
            fig.update_traces(marker=dict(size=9, opacity=0.8))
            fig.write_html(str(plot_path))
        except ImportError:
            plot_path = out_dir / "cluster_plot.png"
            import matplotlib.pyplot as plt
            import numpy as np
            fig, ax = plt.subplots(figsize=(10, 8))
            unique = df[color_col].unique()
            colors = plt.cm.tab20(np.linspace(0, 1, len(unique)))
            for val, col in zip(unique, colors):
                mask = df[color_col] == val
                ax.scatter(df[mask]["umap_x"], df[mask]["umap_y"],
                           label=str(val), color=col, alpha=0.75, s=65)
            ax.set_xlabel("UMAP 1"); ax.set_ylabel("UMAP 2")
            ax.legend(bbox_to_anchor=(1.05, 1), loc="upper left", fontsize=7)
            plt.tight_layout()
            plt.savefig(str(plot_path), dpi=150, bbox_inches="tight")
            plt.close()

        # ── Mode distribution summary ──────────────────────────────────────
        mode_counts = df["observation_mode"].value_counts() if "observation_mode" in df.columns else {}
        mode_str = "\n".join(f"  {v}: {c}" for v, c in mode_counts.items())

        return (
            f"Clustering complete!\n\n"
            f"Proposals: {len(df)}  |  Clusters found: {n_clusters}  |  Noise points: {n_noise}\n\n"
            f"Files saved:\n"
            f"  jwst_proposals/proposals_clustered.csv\n"
            f"  jwst_proposals/embeddings.npy\n"
            f"  jwst_proposals/{plot_path.name}   ← open this in a browser\n\n"
            f"Observation mode distribution:\n{mode_str}\n\n"
            f"You can now use PredictObservationMode to predict the most likely mode for a new target."
        )


# ─── Tool 3: PredictObservationMode ──────────────────────────────────────────

class PredictObservationMode(BaseTool):
    """
    Predict the most likely JWST observation mode for a new target description.

    Finds the most semantically similar accepted proposals to a free-text description
    of a new planet/system and ranks observation modes by similarity-weighted frequency.

    **Prerequisites:** Run ClusterJWSTProposals first to generate:
    - jwst_proposals/proposals_clustered.csv
    - jwst_proposals/embeddings.npy

    **Usage example:**
    PredictObservationMode(
        description="TRAPPIST-1e is a rocky planet in the HZ of an M-dwarf.
                     We want to detect CO2 and water vapor via transmission spectroscopy."
    )

    The output lists:
    - Predicted modes ranked by probability (similarity-weighted frequency)
    - Predicted instruments
    - The 5 most similar accepted proposals with their modes and summaries
    """

    description: str = RuntimeField(
        description=(
            "Free-text description of the new target and science goals. "
            "Include: planet type, host star type, science case, species of interest, "
            "technique (transmission/emission/etc). The more detail, the better the prediction."
        ),
    )
    proposals_file: str = RuntimeField(
        default="jwst_proposals/proposals_clustered.csv",
        description="Path to the clustered proposals CSV (relative to base_directory). "
                    "Output of ClusterJWSTProposals.",
    )
    top_k: int = RuntimeField(
        default=10,
        description="Number of similar proposals to consider for the prediction. "
                    "Higher = more proposals influence the result.",
    )

    base_directory: str = StateField()

    def _run(self) -> str:
        import numpy as np
        import pandas as pd
        from sentence_transformers import SentenceTransformer
        from sklearn.metrics.pairwise import cosine_similarity

        workspace = Path(self.base_directory)
        csv_path = workspace / self.proposals_file
        emb_path = workspace / "jwst_proposals" / "embeddings.npy"

        if not csv_path.exists():
            return (
                f"Error: {self.proposals_file} not found.\n"
                "Run FetchJWSTProposals then ClusterJWSTProposals first."
            )
        if not emb_path.exists():
            return (
                "Error: jwst_proposals/embeddings.npy not found.\n"
                "Run ClusterJWSTProposals first."
            )

        df = pd.read_csv(csv_path)
        embeddings = np.load(str(emb_path))

        if len(df) != len(embeddings):
            return (
                f"Error: proposals CSV has {len(df)} rows but embeddings.npy has {len(embeddings)} rows.\n"
                "Re-run ClusterJWSTProposals to regenerate consistent files."
            )

        embedder = SentenceTransformer(EMBED_MODEL)
        query_emb = embedder.encode([self.description], normalize_embeddings=True)
        sims = cosine_similarity(query_emb, embeddings)[0]

        k = min(self.top_k, len(df))
        top_idx = sims.argsort()[::-1][:k]

        mode_scores: Counter = Counter()
        instr_scores: Counter = Counter()
        similar = []

        for idx in top_idx:
            row = df.iloc[idx]
            sim = float(sims[idx])
            mode = str(row.get("observation_mode") or "unknown")
            instr = str(row.get("instrument") or "unknown")
            mode_scores[mode] += sim
            instr_scores[instr] += sim

            summary = str(row.get("summary") or "")
            if len(summary) > 160:
                summary = summary[:157] + "..."

            similar.append({
                "proposal_id": row.get("proposal_id"),
                "similarity": round(sim, 3),
                "instrument": instr,
                "observation_mode": mode,
                "science_type": row.get("science_type"),
                "summary": summary,
            })

        total_mode = sum(mode_scores.values()) or 1.0
        total_instr = sum(instr_scores.values()) or 1.0

        lines = [
            f"Prediction for: \"{self.description[:100]}{'...' if len(self.description) > 100 else ''}\"\n",
            f"(Based on {k} most similar proposals from a corpus of {len(df)})\n",
            "",
            "PREDICTED OBSERVATION MODES",
            "─" * 40,
        ]
        for mode, score in mode_scores.most_common(5):
            prob = score / total_mode
            bar = "█" * int(prob * 28)
            lines.append(f"  {mode:<35} {bar}  {prob:.0%}")

        lines += ["", "PREDICTED INSTRUMENTS", "─" * 40]
        for instr, score in instr_scores.most_common(3):
            prob = score / total_instr
            lines.append(f"  {instr:<20} {prob:.0%}")

        lines += ["", "MOST SIMILAR ACCEPTED PROPOSALS", "─" * 40]
        for p in similar[:5]:
            lines.append(
                f"\n  Proposal {p['proposal_id']}  (similarity {p['similarity']:.3f})\n"
                f"  {p['instrument']} / {p['observation_mode']}  [{p['science_type']}]\n"
                f"  {p['summary']}"
            )

        return "\n".join(lines)
