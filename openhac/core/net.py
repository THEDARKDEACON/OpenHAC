"""
Native Net and Bus classes for OpenHaC.

These classes manage electrical connectivity and grouping without external EDA dependencies.
"""

from __future__ import annotations

import logging
from typing import Any, Optional, TYPE_CHECKING
if TYPE_CHECKING:
    from openhac.core.part import Pin

logger = logging.getLogger("openhac.core")


class Net:
    """Represents an electrical net/wire in the circuit.
    
    Replaces SKiDL's Net class. Tracks connected pins and generates
    netlist entries.
    """
    
    def __new__(cls, name: Optional[str] = None):
        """Enable name-based singleton lookup in the default circuit."""
        if name is not None:
            try:
                from openhac.core.circuit import default_circuit
                for n in default_circuit.nets:
                    if n.name == name:
                        return n
            except (ImportError, AttributeError):
                pass
        return super().__new__(cls)

    def __init__(self, name: Optional[str] = None):
        if hasattr(self, "_initialized"):
            return
            
        if name is None:
            # Auto-name like SKiDL (_1, _2, ...), counted per circuit so concurrent
            # DesignContexts do not share (or race on) one process-wide counter.
            from openhac.core.circuit import get_active_circuit

            name = get_active_circuit().next_anon_net_name()
        
        self.name = name
        self.pins: list[Pin] = []
        self.code: Optional[int] = None  # Assigned by Circuit
        self.current_a: float = 0.0  # Current in Amperes for IPC-2221 trace width
        self.voltage_v: float = 0.0  # Nominal voltage for ElectricalContext / derating
        self.guard_net: Optional[Net] = None
        self._openhac_net_type: str | None = None
        self.domain: Optional[Any] = None
        self._initialized = True
        
        # Auto-register with default circuit if possible
        try:
            from openhac.core.circuit import default_circuit
            default_circuit.add_net(self)
        except (ImportError, AttributeError):
            pass
        
    @classmethod
    def fresh(cls, name: str) -> "Net":
        """A new net that never joins an existing net by name.

        ``Net("X")`` deliberately returns the circuit's existing ``X`` (global names such
        as ``GND``). Module-internal nets must not: two instances of a module would share
        ``P1``/``VCC``/``TX`` and short their parts together. ``fresh`` appends ``_2``,
        ``_3``... until the name is unused in the active circuit.
        """
        from openhac.core.circuit import get_active_circuit

        taken = {getattr(n, "name", None) for n in getattr(get_active_circuit(), "nets", [])}
        candidate, i = name, 2
        while candidate in taken:
            candidate = f"{name}_{i}"
            i += 1
        return cls(candidate)

    def set_current(self, amps: float) -> Net:
        """Define the expected maximum current on this net (in Amperes).
        Used for physics-based DRC trace width generation via IPC-2221.
        """
        self.current_a = float(amps)
        return self

    def set_voltage(self, v: float) -> Net:
        """Declare the nominal voltage on this net (volts)."""
        self.voltage_v = float(v)
        return self

    def wrap_guard_ring(self, guard_net: "Net") -> Net:
        """Declare an intent to synthesize a grounded copper guard ring tightly coupled to this net.
        
        This prevents leakage currents in precision analog circuits (SIG-006 / PCB-004).
        """
        self.guard_net = guard_net
        return self
        
    def add_pin(self, pin: Pin):
        """Connect a pin to this net (detaches from any previous net, including NC)."""
        prev = getattr(pin, "net", None)
        if prev is not None and prev is not self:
            try:
                prev.remove_pin(pin)
            except Exception:
                pass
        # If pin.net was overwritten without remove_pin, scrub stale NC membership.
        stale = getattr(pin, "net", None)
        if stale is not None and stale is not self:
            try:
                stale.remove_pin(pin)
            except Exception:
                pin.net = None
        if pin not in self.pins:
            self.pins.append(pin)
        pin.net = self

    def remove_pin(self, pin: Pin) -> None:
        """Disconnect a pin (VAR-001 DNP)."""
        try:
            self.pins.remove(pin)
        except ValueError:
            pass
        if getattr(pin, "net", None) is self:
            pin.net = None
            
    def get_pins(self) -> list[Pin]:
        """Compatibility alias for SKiDL-like APIs."""
        return self.pins
    
    def __add__(self, other: Net | Pin) -> Net:
        """Merge two nets or add a pin using + operator."""
        if isinstance(other, Net):
            # Resolve aliases to prevent circular references (A->B and B->A)
            self_true = self
            while getattr(self_true, "merged_into", None) is not None:
                self_true = self_true.merged_into  # type: ignore

            other_true = other
            while getattr(other_true, "merged_into", None) is not None:
                other_true = other_true.merged_into  # type: ignore

            if self_true is other_true:
                return self_true

            # Merge other_true into self_true, but skip NC pins
            if getattr(other_true, "name", "") == "__NOCONNECT":
                return self_true
            
            for pin in list(other_true.pins):
                self_true.add_pin(pin)
            other_true.pins.clear()
            other_true.merged_into = self_true  # type: ignore[attr-defined]
            return self_true
        elif type(other).__name__ == "Pin":
            self.add_pin(other)
            return self
        elif hasattr(other, "connect") and hasattr(other, "direction"):
            other.connect(self)
            return self
        else:
            raise TypeError(f"Cannot add {type(other)} to Net")
    
    def __iadd__(self, other: Net | Pin) -> Net:
        """Merge nets or add pin using += operator."""
        return self.__add__(other)
    
    def is_connected(self) -> bool:
        """Check if any pins are connected to this net."""
        return len(self.pins) > 0
    
    def __repr__(self) -> str:
        return f"Net({self.name}, pins={len(self.pins)})"


class Bus:
    """Represents a bus (group of related nets).
    
    Replaces SKiDL's Bus class. Useful for data buses, address buses, etc.
    """
    
    def __init__(self, name: str, width: int = 8):
        self.name = name
        self.width = width
        self.nets: list[Net] = []
        
        # KiCad bus members use NAME[i] so schematic bus graphics + ERC group them.
        for i in range(width):
            net = Net(f"{name}[{i}]")
            try:
                net._openhac_net_type = "bus"
            except Exception:
                pass
            self.nets.append(net)
        try:
            from openhac.core.circuit import default_circuit

            default_circuit.add_bus(self)
        except (ImportError, AttributeError):
            pass
    
    def __getitem__(self, index: int) -> Net:
        """Get a specific net from the bus by index."""
        if 0 <= index < self.width:
            return self.nets[index]
        raise IndexError(f"Bus index {index} out of range (0-{self.width-1})")
    
    def __len__(self) -> int:
        """Return bus width."""
        return self.width
    
    def __iter__(self):
        """Iterate over all nets in the bus."""
        return iter(self.nets)
    
    def __repr__(self) -> str:
        return f"Bus({self.name}, width={self.width})"


# TYPE_CHECKING guard avoids a runtime circular import (net → part → net).
# The 'from __future__ import annotations' at the top makes all annotations
# strings at runtime, so Pin is only needed by type-checkers (STYLE-006 fix).
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from openhac.core.part import Pin  # noqa: F401


class _NCNet(Net):
    """Special net representing a 'No Connect' explicitly.

    Pins connected to this net are ignored in DRC checks for unconnected pins.
    ``NC`` is one object, but its pin list belongs to the active circuit: a process-wide
    list let no-connect pins from one design (or DesignContext) leak into the next.
    """

    def __init__(self):
        super().__init__(name="__NOCONNECT")

    @property  # type: ignore[override]
    def pins(self) -> list:
        from openhac.core.circuit import get_active_circuit

        return get_active_circuit().nc_pins

    @pins.setter
    def pins(self, value) -> None:
        self.pins[:] = list(value)
    
    def __add__(self, other: Net | Pin) -> Net:
        from openhac.core.part import Pin as PinType

        if isinstance(other, PinType):
            # Pin += NC: park on NC (detaches from any prior real net via add_pin).
            self.add_pin(other)
            return self
        if isinstance(other, Net):
            # NC += real_net: never merge NC into a signal. Callers that hit this
            # path (pin already on NC, then pin += signal) must move the pin off NC
            # in Pin.__add__; returning *other* alone used to leave the pin on both.
            return other
        return super().__add__(other)


# Singleton No Connect net
NC = _NCNet()
