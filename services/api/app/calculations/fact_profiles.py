"""Explicit domain fields that can feed one source-record calculation."""
from dataclasses import dataclass

from .engine import OPERATIONS


@dataclass(frozen=True)
class FactProfile:
    kind: str
    collection: str
    module_ids: tuple[str, ...]
    stages: tuple[str, ...]
    # Optional parameter -> source field mapping for distinct facilities.
    fields: tuple[tuple[str, str], ...] = ()
    shared_fields: tuple[str, ...] = ()

    @property
    def binding(self):
        return dict(self.fields) or {key: key for key in OPERATIONS[self.kind][1]
                                     if key not in {"confirmed_complete", "basis"}}


PROFILES = (
    FactProfile("leak", "tanks", ("materials_storage",), ("03", "06", "13")),
    FactProfile("accident_water", "environmental_facilities", ("environmental_facilities",), ("03", "06", "08")),
    FactProfile("bund", "environmental_facilities", ("environmental_facilities",), ("03", "06")),
    FactProfile("treatment", "environmental_facilities", ("environmental_facilities",), ("06", "07")),
    FactProfile("travel", "drainage_connections", ("environmental_facilities",), ("03", "06")),
    FactProfile("channel_capacity", "environmental_facilities", ("environmental_facilities",), ("06", "08"),
                (("width_m", "channel_width_m"), ("depth_m", "channel_depth_m"), ("slope", "channel_slope"),
                 ("manning_n", "channel_manning_n"), ("peak_inflow_m3_h", "peak_inflow_m3_h")), ("peak_inflow_m3_h",)),
    FactProfile("pipe_capacity", "environmental_facilities", ("environmental_facilities",), ("06", "08"),
                (("diameter_m", "pipe_diameter_m"), ("fill_ratio", "pipe_fill_ratio"), ("slope", "pipe_slope"),
                 ("manning_n", "pipe_manning_n"), ("peak_inflow_m3_h", "peak_inflow_m3_h")), ("peak_inflow_m3_h",)),
    FactProfile("pump_capacity", "environmental_facilities", ("environmental_facilities",), ("06", "08"),
                shared_fields=("peak_inflow_m3_h",)),
)
