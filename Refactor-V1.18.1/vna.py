"""
VNA handler: talks to the VNA instrument and returns amplitude/phase results.

Frequency sweeps (initialize / trigger) are what the sweep and pattern scans use. Transient
scans use CW capture instead (setup_cw / arm_cw / fire_cw / read_cw): S11 at one frequency
against time, with the same SCPI sequence as the standalone vna_cw_s11_capture.py script.
The time axis is never resampled: sample k is at k * cw_dt_s, the VNA's own reported sweep
time divided by the number of points. A capture that comes back with a different number of
points than was set up is refused, since cw_dt_s would then be wrong for it. setup_cw reads
the settings CW capture changes (CW mode, IF bandwidth, trigger source, hold function) and
close() puts them back, so the next frequency sweep isn't left waiting for an external trigger.

"""

from __future__ import annotations

import logging
import math
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Optional

import numpy as np
import pyvisa

from config import TransientConfig, VNAConfig

ARM_SETTLE_S = 5.0    # after arming, before the USB pulse (from the working range-test client)
READ_SETTLE_S = 0.1   # after :SENS1:HOLD:FUNC HOLD, before reading (same)


def _measured_length(s11: np.ndarray) -> int:
    """Samples before the unmeasured tail (points not yet swept read back as exactly 1+0j or 0)."""
    real = np.flatnonzero(~((s11 == 1) | (s11 == 0)))
    return int(real[-1]) + 1 if real.size else 0


class UsbTrigger:
    """A pulse on a serial port, wired to the VNA's external trigger input."""

    def __init__(self, port: str) -> None:
        import serial
        self.ser = serial.Serial(port, baudrate=921600)
        self.ser.setRTS(False)
        self.ser.setDTR(False)

    def pulse(self) -> None:
        self.ser.write(b"\x00")

    def close(self) -> None:
        self.ser.close()


@dataclass
class VNAResult:
    sdata: np.ndarray
    amplitude: np.ndarray
    phase_deg: np.ndarray


class VNAInstrument(ABC):
    """Interface a VNA handler must implement, so run_scan can work with any of them."""

    @abstractmethod
    def initialize(self) -> None: ...

    @abstractmethod
    def trigger(self) -> VNAResult: ...

    @abstractmethod
    def close(self) -> None: ...


class VNAController(VNAInstrument):
    """
    Driver for the lab's VNA over VISA/SCPI (formerly the standalone VNATest module).
    Connects lazily on first use, to VNAConfig.visa_resource.
    """

    def __init__(self, config: VNAConfig) -> None:
        self.config = config
        self.rm: Optional[pyvisa.ResourceManager] = None
        self.instr = None
        # Frequency axis of the sweep, set by initialize() from the instrument's read-back
        # start/stop/points (assumes a linear sweep).
        self.frequencies_hz: Optional[np.ndarray] = None
        # CW capture (setup_cw): the trigger, and the capture's shape.
        self._cw: Optional[TransientConfig] = None
        self._trigger_pin: Optional[UsbTrigger] = None
        self.cw_points = 0
        self.cw_sweep_time_s = 0.0
        self.cw_dt_s = 0.0
        self.cw_dt_source = ""
        self._last_cw: Optional[np.ndarray] = None   # previous capture, to catch a stale buffer

    def _ensure_open(self) -> None:
        if self.instr is None:
            self.rm = pyvisa.ResourceManager(self.config.visa_backend)
            self.instr = self.rm.open_resource(self.config.visa_resource)
            self.instr.timeout = self.config.visa_timeout_ms

    def check_response(self, label: str) -> None:
        """Debug helper: prints *OPC? and SYST:ERR? for manual troubleshooting."""
        self._ensure_open()
        print(self.instr.query("*OPC?"))
        print(f"[OK] {label}")
        print("ERRORS", self.instr.query("SYST:ERR?"))

    def _write_checked(self, cmd: str) -> None:
        """
        Sends a SCPI command and checks the instrument's error queue immediately after.
        Plain instr.write() is fire-and-forget — if the instrument rejects a command
        (wrong mode, value out of range, unsupported on this model), write() itself never
        raises, so a rejected command silently does nothing. Querying SYST:ERR? (standard
        on any SCPI instrument) after each write catches that instead of staying silent.
        This also replaces the old fixed time.sleep()s between commands: the query
        itself doesn't return until the instrument has finished processing the write, so
        it's a correct sync point rather than a guessed delay.
        """
        self.instr.write(cmd)
        error = self.instr.query("SYST:ERR?").strip()
        if not (error.startswith(("0,", "+0,")) or error.lower().startswith("no error")):
            raise RuntimeError(f"VNA rejected {cmd!r}: {error}")

    def initialize(self) -> None:
        self._ensure_open()
        c = self.config
        logging.info("VNA identified as: %s", self.instr.query("*IDN?").strip())

        self._write_checked("LSB;FMB")
        self._write_checked(f"SENS1:FREQ:START {c.start_hz}")
        self._write_checked(f"SENS1:FREQ:STOP {c.stop_hz}")
        self._write_checked(f":SENS1:SWE:POIN {c.points}")
        self._write_checked(":CALC1:PAR1:DEF S11")
        self._write_checked(":SENS:HOLD:FUNC HOLD")

        # Read back what the instrument actually thinks its settings are now, rather
        # than trusting the writes took effect just because none of them errored.
        actual_start = float(self.instr.query("SENS1:FREQ:START?"))
        actual_stop = float(self.instr.query("SENS1:FREQ:STOP?"))
        actual_points = int(float(self.instr.query("SENS1:SWE:POIN?")))
        logging.info(
            "VNA readback: start=%.0f Hz (requested %.0f), stop=%.0f Hz (requested %.0f), points=%d (requested %d)",
            actual_start, c.start_hz, actual_stop, c.stop_hz, actual_points, c.points,
        )
        self.frequencies_hz = np.linspace(actual_start, actual_stop, actual_points)
        if abs(actual_start - c.start_hz) > 1.0 or abs(actual_stop - c.stop_hz) > 1.0 or actual_points != c.points:
            raise RuntimeError(
                "VNA accepted the commands (no SCPI error) but the readback doesn't match what was "
                f"requested — requested start={c.start_hz:.0f} Hz stop={c.stop_hz:.0f} Hz points={c.points}, "
                f"instrument reports start={actual_start:.0f} Hz stop={actual_stop:.0f} Hz points={actual_points}. "
                "This usually means the SCPI command set in VNAController.initialize() doesn't match "
                "this instrument model, or a channel/trace needs selecting before these commands apply."
            )

    def trigger(self) -> VNAResult:
        self._ensure_open()
        if self.config.dwell_s > 0:
            time.sleep(self.config.dwell_s)

        self.instr.write(":TRIG:SING; *OPC?")
        self.instr.read()
        raw = self.instr.query_binary_values(
            ":CALC1:DATA:SDAT?", datatype="d", container=np.array
        ).reshape((-1, 2))
        sdata = raw[:, 0] + 1j * raw[:, 1]

        return VNAResult(
            sdata=sdata,
            amplitude=np.round(np.abs(sdata), 5),
            phase_deg=np.round(np.degrees(np.angle(sdata)), 3),
        )

    def sweep_only(self) -> None:
        """One sweep with whatever the VNA is currently set to (the Scan tab's VNA "Scan"
        button): the same trigger trigger() sends, without fetching the data. *OPC?'s reply
        is read so it isn't left in the buffer for the next read."""
        self._ensure_open()
        self.instr.write(":TRIG:SING; *OPC?")
        self.instr.read()

    # ---------------------------------------------------------------- CW capture ----

    def setup_cw(self, transient: TransientConfig) -> None:
        """Puts the VNA in CW mode for one capture long enough for the whole profile (the sum of
        the holds). The commands for setup, arm, fire and read are exactly those of the lab's
        working range-test client (vna_client.py / trigger.py): plain writes, the only query
        *OPC?. This VNA is sensitive to the command sequence; a query it doesn't answer (it gives
        no sweep time) can leave every later reply one step behind, so nothing else is asked of
        it. The sample interval is therefore the estimate 1 / ifbw_hz + sample_overhead_s (about
        0.00063 s at 100 Hz on this VNA); the Analysis tab recovers the real one from the data."""
        self._ensure_open()
        self._cw = transient
        if transient.trigger == "usb" and self._trigger_pin is None:
            self._trigger_pin = UsbTrigger(transient.trigger_port)
        t = transient
        points = t.estimated_points()   # covers the profile plus headroom (buffer_s)
        if points > t.max_points:
            raise ValueError(
                f"A {t.duration_s:g} s profile (a {t.buffer_s:g} s buffer) needs {points} points at {t.ifbw_hz:g} Hz IF bandwidth, more than the "
                f"VNA's {t.max_points}. Use a lower IF bandwidth (fewer samples per second), shorter holds, or fewer steps.")
        self.instr.write("*CLS")
        self.instr.write(":SENS1:SWE:CW 1")                 # CW mode on CH1
        self.instr.write(f":SENS1:FREQ:CW {t.freq_hz}")
        self.instr.write(f":SENS1:BAND {t.ifbw_hz}")
        self.instr.write(f":SENS1:SWE:CW:POIN {points}")
        self.instr.write(":FORM:DATA REAL")                 # 64-bit binary
        self.instr.write(":FORM:BORD SWAP")                 # little-endian, matching the read
        self.instr.write(":CALC1:PAR1:DEF S11")
        self.instr.write(":CALC1:PAR1:SEL")
        self.instr.query("*OPC?")                           # wait for setup to apply
        dt = 1.0 / t.ifbw_hz + t.sample_overhead_s
        self._last_cw = None
        self.cw_points, self.cw_sweep_time_s = points, points * dt
        self.cw_dt_s, self.cw_dt_source = dt, "estimate (1 / IFBW + sample_overhead_s)"
        logging.info("CW capture: %.4f GHz, IFBW %g Hz, %d points, one every %.4f ms, %.3f s (estimated)",
                     t.freq_hz / 1e9, t.ifbw_hz, points, dt * 1e3, self.cw_sweep_time_s)

    def arm_cw(self) -> None:
        """As the working client: trigger source, then single-sweep hold, *OPC?, then wait
        ARM_SETTLE_S (the VNA drops a trigger edge that arrives while it is still arming)."""
        if self._cw.trigger == "usb":
            self.instr.write(":TRIG:SOUR EXT")
            self.instr.write(":SENS1:HOLD:FUNC SING")
            self.instr.query("*OPC?")
            time.sleep(ARM_SETTLE_S)
        else:   # software trigger (not in the working client): as the original vna.py
            self.instr.write(":SENS1:HOLD:FUNC SING")
            self.instr.write(":TRIG:SOUR INT")
            self.instr.query("*OPC?")

    def fire_cw(self) -> float:
        """Starts the capture. Returns time.perf_counter() taken immediately before the trigger
        was sent: the time zero every voltage change is measured from."""
        t0 = time.perf_counter()
        if self._trigger_pin is not None:
            self._trigger_pin.pulse()
        else:
            self.instr.write(":TRIG:SING")
        self._fired_at = t0
        return t0

    def read_cw(self) -> np.ndarray:
        """As the working client: hold the channel, 0.1 s, then read. Holding can end the buffer
        early (the client notes the read may be shorter than the points set up); the missing end
        is filled with 1+0j, the VNA's own marker for unmeasured points, so sample k stays at k * dt."""
        held_after = time.perf_counter() - getattr(self, "_fired_at", time.perf_counter())
        self.instr.write(":SENS1:HOLD:FUNC HOLD")
        time.sleep(READ_SETTLE_S)
        raw = self.instr.query_binary_values(":CALC1:DATA:SDATA?", datatype="d", is_big_endian=False,
                                             container=np.array)
        if raw.size % 2:
            raise RuntimeError(f"The VNA returned an odd number of values ({raw.size}) for complex S11.")
        s11 = raw[0::2] + 1j * raw[1::2]
        if s11.size > self.cw_points:
            raise RuntimeError(f"The VNA returned {s11.size} points, more than the {self.cw_points} set up, so the "
                               "time axis would be wrong for this capture; not saved.")
        if s11.size < self.cw_points:
            s11 = np.concatenate([s11, np.ones(self.cw_points - s11.size, dtype=complex)])
        # Checks below only look at the data; they send nothing to the VNA.
        if self._last_cw is not None and np.array_equal(s11, self._last_cw):
            raise RuntimeError("The VNA returned exactly the previous capture: no sweep ran. Not saved.")
        self._last_cw = s11.copy()
        if _measured_length(s11) >= s11.size:
            # The buffer is sized so the read stops the sweep partway (TransientConfig.buffer_s).
            logging.warning("The VNA finished the whole capture buffer before it was read (read %.1f s after the "
                            "trigger, buffer %.1f s estimated). A capture left to finish has stopped the next "
                            "trigger from working; lower Sample overhead or Read margin.",
                            held_after, self.cw_sweep_time_s)
        return s11

    def close(self) -> None:
        # After a transient capture: hold the channel and leave CW mode, with plain writes (no
        # queries). The trigger source stays External and the IF bandwidth at the capture's: set
        # them back on the VNA before a frequency sweep.
        try:
            if self.instr is not None and self._cw is not None:
                self.instr.write(":SENS1:HOLD:FUNC HOLD")
                self.instr.write(":SENS1:SWE:CW 0")
                self._cw = None
        except Exception:
            pass
        try:
            if self._trigger_pin is not None:
                self._trigger_pin.close()
        except Exception:
            pass
        self._trigger_pin = None
        try:
            if self.instr is not None:
                self.instr.close()
        except Exception:
            pass
        try:
            if self.rm is not None:
                self.rm.close()
        except Exception:
            pass
        self.instr = None
        self.rm = None
