"""Loading of the editable design data in ``data/``.

All design values live in CSV/YAML files so the Department of Feeder Roads can
replace provisional defaults with values from its own manual and GMet records
without touching code. Set the ``CULVERT_DATA_DIR`` environment variable to use
a different data folder.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import pandas as pd
import yaml

DEFAULT_DATA_DIR = Path(__file__).resolve().parent.parent / "data"


def data_dir() -> Path:
    return Path(os.environ.get("CULVERT_DATA_DIR", DEFAULT_DATA_DIR))


@dataclass(frozen=True)
class DesignData:
    criteria: dict
    idf_stations: pd.DataFrame
    runoff_coefficients: pd.DataFrame
    culvert_sizes: pd.DataFrame
    inlet_coeffs: pd.DataFrame
    trrl: dict
    folder: Path
    outlet_fords: dict | None = None
    worldcover_map: pd.DataFrame | None = None


@lru_cache(maxsize=4)
def _load(folder: str) -> DesignData:
    p = Path(folder)
    with open(p / "design_criteria.yaml", encoding="utf-8") as f:
        criteria = yaml.safe_load(f)
    with open(p / "trrl_parameters.yaml", encoding="utf-8") as f:
        trrl = yaml.safe_load(f)
    outlet_fords = None
    if (p / "outlet_and_fords.yaml").exists():
        with open(p / "outlet_and_fords.yaml", encoding="utf-8") as f:
            outlet_fords = yaml.safe_load(f)
    wc = pd.read_csv(p / "worldcover_mapping.csv") if (p / "worldcover_mapping.csv").exists() else None
    inlet = pd.read_csv(p / "hds5_inlet_coeffs.csv")
    inlet["verified"] = inlet["verified"].astype(str).str.lower().eq("true")
    return DesignData(
        criteria=criteria,
        idf_stations=pd.read_csv(p / "idf_stations.csv"),
        runoff_coefficients=pd.read_csv(p / "runoff_coefficients.csv"),
        culvert_sizes=pd.read_csv(p / "culvert_sizes.csv"),
        inlet_coeffs=inlet,
        trrl=trrl,
        folder=p,
        outlet_fords=outlet_fords,
        worldcover_map=wc,
    )


def load_design_data(folder: str | Path | None = None) -> DesignData:
    return _load(str(folder or data_dir()))


def clear_cache() -> None:
    _load.cache_clear()
