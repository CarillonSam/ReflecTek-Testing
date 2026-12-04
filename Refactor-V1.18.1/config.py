from __future__ import annotations

from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Sequence


@dataclass
class StageConfig:
    port: str = "COM13"
    baud: int = 115200
    feed_mm_per_min: float = 500.0
    settle_s: float = 0.15
    position_tolerance_mm: float = 0.09
    readback_poll_s: float = 0.1
    startup_delay_s: float = 2.0

    # How long wait_until_reached allows for each move: the move's own travel time at
    # feed_mm_per_min, times move_timeout_factor, plus move_timeout_extra_s (covers
    # acceleration and status-poll latency). Long diagonal moves get proportionally
    # longer, so a big array or a slow feed can't time out while the stage is still moving.
    move_timeout_factor: float = 1.7
    move_timeout_extra_s: float = 15.0

    # JSON file with saved scale/skew calibration coefficients (see calibrate_stage.py).
    # If unset or the file doesn't exist yet, moves are uncalibrated (identity transform).
    calibration_file: Path | None = None

    # Surface (warpage) calibration: copper-plate measurements at 5 sites (four corners and
    # the centre), collected by the calibration walkthrough and solved with nfp_calibrate.py.
    # Each calibration is saved as a new dated folder (surface_cal_<date>_<time>) in
    # surface_cal_dir, or, if that's blank, in the folder the stage calibration file is in.
    # The Analysis tab uses the newest one by default.
    # surface_plates: "all_full" = plates at 0, 1 and 2 mm at every site;
    #                 "centre_full" = all three at the centre, surface plate only at the corners.
    surface_cal_dir: Path | None = None
    surface_plates: str = "all_full"


@dataclass
class PixelControllerConfig:
    port: str = "COM11"
    baud: int = 115200
    timeout_s: float = 0.1
    ack_timeout_ping_s: float = 2.0
    ack_timeout_set_s: float = 3.0
    ack_timeout_save_s: float = 5.0
    batch_size_pixels: int = 512
    total_pixels: int = 3072
    min_voltage_v: float = 0.0
    max_voltage_v: float = 10.05
    save_to_flash_after_set: bool = False

    # The pinout spreadsheet that says which controller index drives each element (see
    # pinout.py). Blank = pinout_32x32.xlsx shipped in the app folder; set only to use a
    # different board's pinout.
    pinout_file: Path | None = None

    # How each element is identified in set commands (the 12-bit codes are the same either way):
    #   "index"  - CMD_SET_BY_INDEX (0x12): its position in the firmware's wiring table; the
    #              firmware looks up the hardware address itself.
    #   "addr16" - CMD_SET_BY_ADDR16 (0x10): its hardware address, (DAC select << 9) | MUX word,
    #              taken from the pinout, so the firmware's wiring table isn't involved.
    # Programming the same pattern both ways and comparing the board checks the firmware's table.
    addressing: str = "index"


# VNA sweep defaults for each RF band. Picking a band in the GUI's General section loads
# these into vna.start_hz / vna.stop_hz / vna.points (still editable under Advanced).
BAND_VNA_DEFAULTS: dict[str, tuple[float, float, int]] = {
    "hb": (26e9, 36e9, 5001),  # high band
    "lb": (16e9, 26e9, 5001),  # low band
}


@dataclass
class VNAConfig:
    # Defaults match BAND_VNA_DEFAULTS["lb"], since RunConfig.band defaults to "lb".
    start_hz: float = 16e9
    stop_hz: float = 26e9
    points: int = 5001
    dwell_s: float = 0.0
    visa_resource: str = "TCPIP0::169.254.232.150::inst0::INSTR"
    visa_timeout_ms: float = 100000
    # '@py' = pyvisa-py, the pure-Python backend (no NI-VISA/vendor driver install needed).
    # Set to '' for pyvisa's default (NI-VISA or another installed vendor backend).
    visa_backend: str = "@py"


@dataclass
class ScanGeometryConfig:
    """Defines a hex-packed (triangular lattice) grid of scan points."""

    # rows/cols are the size of ONE sub-grid (L), so the full interleaved grid has
    # 3 * rows * cols points (e.g. 32 x 32 -> 3072: 1024 L + 2048 H).
    rows: int = 32
    cols: int = 32

    # Nearest-neighbor spacing of the FULL interleaved grid (all three sub-grids
    # together) -- the smallest point-to-point distance on the board. Each individual
    # sub-grid (L, or either half of H) is then a hex grid with sqrt(3) * spacing_mm
    # between its own neighbors; HexGridPlanner derives that automatically.
    spacing_mm: float = 4.0

    # Row-to-row pitch of the FULL grid. None (default) = true hex packing,
    # spacing_mm / 2, so every point is equidistant from its 6 nearest neighbors.
    # Set a number to override (stretches the grid vertically).
    row_spacing_mm: float | None = None

    offset_odd_rows: bool = True  # alternates which full-grid rows get the half-pitch horizontal offset
    stagger_sign: float = 1.0  # +1.0 (default) offsets rows to the right; -1.0 mirrors it to the left
    x_direction_sign: float = 1.0
    y_direction_sign: float = -1.0
    serpentine: bool = True  # alternate scan direction each row, to minimize stage travel

    # The physical lattice is 3 interleaved sub-lattices (a dense hex lattice 3-colored
    # by row): one sub-lattice is "L" (low density — rows/cols above describe exactly
    # this sub-lattice, same as before), the other two combined are "H" (high density,
    # 2x the point count). density_mode picks which one actually gets scanned/plotted
    # as active; l_subgrid (1, 2, or 3) picks which of the 3 possible row-phases is L.
    density_mode: str = "L"
    l_subgrid: int = 1


@dataclass
class PiControllerConfig:
    host: str = "169.254.232.2"
    username: str = ""
    password: str | None = "password"
    key_filename: str | None = None
    port: int = 22

    local_file_hb: str = "hb_voltages.csv"
    local_file_lb: str = "lb_voltages.csv"
    remote_file_hb: str = "/home/carillon/Desktop/DataHB.txt"
    remote_file_lb: str = "/home/carillon/Desktop/DataLB.txt"
    remote_command: str = "python3 /home/carillon/Downloads/temp.py"
    stop_file: str = "/home/carillon/Downloads/STOP.txt"
    stop_settle_s: float = 1.0

    # The Pi has its own internal element -> DAC channel map, so no PC-side mapping is
    # needed: set_voltage_grid's array is uploaded directly as a row-per-line CSV,
    # where csv[row][col] is the voltage for the element at that (row, col) position.
    # active_band picks which file ("lb" or "hb") gets that real scan data; the other
    # file is still uploaded (in case the remote script expects both present) but
    # filled with zeros at its own configured shape. Always overwritten from
    # RunConfig.band (see RunConfig.__post_init__), so set the band there, not here.
    active_band: str = "lb"
    hb_shape: tuple[int, int] = (24, 8)  # (rows, cols) for DataHB.csv when it's the inactive band
    lb_shape: tuple[int, int] = (12, 8)  # (rows, cols) for DataLB.csv when it's the inactive band

    min_voltage_v: float = 0.0
    max_voltage_v: float = 10.0


@dataclass
class SaveConfig:
    output_dir: Path = Path(r"C:\Data\ArrayScans")
    run_name: str = "scan_run"
    # One .npz per visited coordinate, rewritten as each voltage is measured there
    # (see data.py for the file layout).
    save_individual_npz: bool = True
    # Optional extra copy of every trace in one summary_sdata.npy array. Duplicates the
    # per-coordinate files (doubles disk use), so off by default.
    save_summary_npz: bool = False
    save_metadata_json: bool = True


@dataclass
class TransientConfig:
    """
    Transient scan (scan_type "transient"): at every point, one continuous CW capture of S11
    at freq_hz while the board steps through voltages_v, holding voltages_v[i] for hold_s[i]
    (one number holds every voltage that long). The capture covers the sum of the holds; its
    sample interval is about 1 / ifbw_hz + sample_overhead_s, and the VNA allows at most
    max_points samples, so a long profile needs a low IF bandwidth.
    """
    voltages_v: Sequence[float] = (0.0, 10.0, 0.0)   # the profile, applied in order at every point
    # How long each voltage is held: one number for all of them, or one per voltage, in the same
    # order (voltages 1, 2, 3 with holds 20, 30, 10 = 20 s at 1 V, 30 s at 2 V, 10 s at 3 V).
    hold_s: float | Sequence[float] = 1.0
    freq_hz: float = 19.3e9      # CW frequency
    ifbw_hz: float = 1000.0      # IF bandwidth: sets the sample rate
    max_points: int = 16001      # the VNA's limit on points per CW capture
    # "usb": a pulse on trigger_port (the VNA's external trigger) starts each capture;
    # "software": the VNA is triggered over the VISA connection.
    trigger: str = "usb"
    trigger_port: str = "COM3"
    read_margin_s: float = 0.5   # recorded after the last step ends, before the VNA is stopped and read (uses points)
    # Wait after each capture, with the board left at the profile's last voltage, before the stage
    # moves on. Not recorded, so it uses no VNA points (the 5 s arming wait before the next capture
    # also happens at that voltage).
    settle_s: float = 0.0
    sample_overhead_s: float = 0.1111111e-3   # per-sample overhead on top of 1 / ifbw_hz (estimate only)

    def holds_s(self) -> tuple[float, ...]:
        """Each step's hold, one per voltage (a single number is used for every step). Raises
        ValueError if the counts don't match; see hold_error()."""
        n = len(self.voltages_v)
        holds = tuple(float(h) for h in self.hold_s) if isinstance(self.hold_s, (list, tuple)) \
            else (float(self.hold_s),)
        if len(holds) == 1:
            return holds * n
        if len(holds) != n:
            raise ValueError(f"{len(holds)} hold times for {n} voltages: give one per voltage, or one for all")
        return holds

    def hold_error(self) -> str:
        """Why the holds can't be used with this profile, or "" if they can."""
        try:
            holds = self.holds_s()
        except (TypeError, ValueError) as e:
            return str(e)
        if not holds:
            return "no hold times"
        if any(not h > 0 for h in holds):
            return "every hold time must be greater than 0"
        return ""

    def step_starts_s(self) -> tuple[float, ...]:
        """When each voltage is due, from the start of the capture: 0, then the running total
        of the holds before it."""
        starts, t = [], 0.0
        for h in self.holds_s():
            starts.append(t)
            t += h
        return tuple(starts)

    @property
    def duration_s(self) -> float:
        return float(sum(self.holds_s()))

    @property
    def buffer_s(self) -> float:
        """How long the VNA's capture buffer is made: the profile, the read margin, and headroom
        (2% of the profile, at least 1 s). The capture is read, and the sweep stopped with HOLD,
        at duration_s + read_margin_s, so the VNA is always stopped partway through its buffer,
        as the lab's working gimbal scanner does (it sizes each sweep to 80-95% of the buffer).
        A single sweep left to finish on its own stopped the next external trigger from
        starting a capture. The headroom also covers the sample-interval estimate being off, so
        it is kept small to leave points for a high IF bandwidth; with sample_overhead_s set from
        the measured interval the estimate is good to well under 1%."""
        return self.duration_s + self.read_margin_s + max(1.0, 0.02 * self.duration_s)

    def estimated_points(self) -> int:
        """Samples needed to cover the profile, from the estimated sample interval (the VNA's
        own sweep time is used once connected)."""
        import math
        return math.ceil(self.buffer_s / (1.0 / self.ifbw_hz + self.sample_overhead_s))


@dataclass
class RunConfig:
    stage: StageConfig = field(default_factory=StageConfig)
    pixels: PixelControllerConfig = field(default_factory=PixelControllerConfig)
    pi: PiControllerConfig = field(default_factory=PiControllerConfig)
    vna: VNAConfig = field(default_factory=VNAConfig)
    transient: TransientConfig = field(default_factory=TransientConfig)
    geometry: ScanGeometryConfig = field(default_factory=ScanGeometryConfig)
    save: SaveConfig = field(default_factory=SaveConfig)

    voltages_v: Sequence[float] = (0.0,)
    return_home: bool = True
    uniform_board_mode: bool = True
    dry_run: bool = False

    # Which BoardController implementation to use: "pixel" (PixelController, serial
    # protocol) or "pi" (PiBoardController, SSH file-upload to a Raspberry Pi).
    controller_type: str = "pixel"

    # "sweep": step every element through voltages_v together (the usual scan).
    # "pattern": set each element to its own voltage from pattern_csv once, then measure
    # every element of the scanned density a single time (see pattern.py for CSV layouts).
    # "transient": at every point, step the board through transient.voltages_v during one
    # continuous CW capture (see TransientConfig).
    scan_type: str = "sweep"
    pattern_csv: Path | None = None

    # RF band for this run: "lb" (low band) or "hb" (high band). The single source of
    # truth for band: pi.active_band is synced from it automatically, and the GUI loads
    # BAND_VNA_DEFAULTS[band] into the VNA sweep when the band is changed.
    band: str = "lb"

    uniform_board_settle_s: float = 60.0
    single_pixel_settle_s: float = 0.2

    # Only relevant when uniform_board_mode=True. False (default): send the grid once
    # per voltage step, delay once, then scan every point. True: re-send the grid and
    # delay again before every single point (slower, but re-affirms voltage at each
    # measurement).
    uniform_board_settle_per_point: bool = False

    def __post_init__(self) -> None:
        if self.pi.active_band != self.band:
            self.pi = replace(self.pi, active_band=self.band)


def config_from_dict(cls, d: dict):
    """
    Rebuilds a config dataclass (e.g. RunConfig) from the plain dict a run saved in its
    metadata.json (dataclasses.asdict, written with default=str): nested sections become
    their dataclasses again, path strings become Paths and lists become tuples where the
    field is a tuple. Keys this version doesn't know are ignored; missing ones keep their
    defaults, so metadata from older versions still loads.
    """
    from dataclasses import MISSING, fields, is_dataclass
    kwargs = {}
    for f in fields(cls):
        if f.name not in d:
            continue
        value = d[f.name]
        default = f.default_factory() if f.default_factory is not MISSING else f.default
        hint = f.type if isinstance(f.type, str) else getattr(f.type, "__name__", str(f.type))
        if is_dataclass(default) and isinstance(value, dict):
            value = config_from_dict(type(default), value)
        elif value is not None and "Path" in hint:
            value = Path(value)
        elif isinstance(value, list) and hint.startswith("tuple"):
            value = tuple(value)
        kwargs[f.name] = value
    return cls(**kwargs)
