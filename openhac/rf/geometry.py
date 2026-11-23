"""Generative RF Geometry for OpenHaC."""

from __future__ import annotations

import math
from dataclasses import dataclass


@dataclass
class Substrate:
    """Represents PCB stackup properties for RF calculations."""
    er: float = 4.4          # Dielectric constant (e.g., FR4)
    h_mm: float = 1.6        # Dielectric thickness in mm
    t_mm: float = 0.035      # Copper thickness in mm (e.g., 1oz = 0.035mm)
    loss_tangent: float = 0.02


class TraceGeometry:
    """Base class for all generative RF trace geometries."""
    
    def __init__(self, impedance_ohms: float = 50.0):
        self.impedance = impedance_ohms
        self.points: list[tuple[float, float]] = []
        self.width_mm: float = 0.0

    def calculate_geometry(self, substrate: Substrate) -> None:
        """Calculate physical dimensions required to meet the impedance target."""
        raise NotImplementedError

    def export_kicad_polygon(self, layer: str = "F.Cu") -> str:
        """Export as a raw KiCad polygon S-expression (for layout intent manifest)."""
        # A simple placeholder for the polygon generator
        pts = " ".join(f"(xy {x:.4f} {y:.4f})" for x, y in self.points)
        return f"(gr_poly (pts {pts}) (layer {layer}) (width 0))"


class Microstrip(TraceGeometry):
    """A standard microstrip line over a solid ground plane."""
    
    def __init__(self, impedance_ohms: float = 50.0, length_mm: float = 10.0):
        super().__init__(impedance_ohms)
        self.length = length_mm

    def calculate_geometry(self, substrate: Substrate) -> None:
        """Solve the trace width for the target impedance (Hammerstad & Jensen, SIG-010)."""
        from openhac.compiler.impedance import solve_microstrip_width_mm

        self.width_mm = solve_microstrip_width_mm(self.impedance, substrate)
        
        # Generate simple rectangular polygon points for the trace
        hw = self.width_mm / 2.0
        self.points = [
            (0.0, -hw),
            (self.length, -hw),
            (self.length, hw),
            (0.0, hw)
        ]


class CoplanarWaveguide(TraceGeometry):
    """A coplanar waveguide (CPW) with ground on the same layer."""
    
    def __init__(self, impedance_ohms: float = 50.0, length_mm: float = 10.0):
        super().__init__(impedance_ohms)
        self.length = length_mm
        self.gap_mm = 0.2  # Clearance to coplanar ground
        
    def calculate_geometry(self, substrate: Substrate) -> None:
        """SIG-010: CPW width at a fixed gap (conformal mapping, exact elliptic integrals)."""
        from openhac.compiler.impedance import solve_cpw_mm

        d = solve_cpw_mm(self.impedance, substrate)
        self.width_mm = float(d["width_mm"])
        self.gap_mm = float(d["gap_mm"])
        hw = self.width_mm / 2.0
        self.points = [
            (0.0, -hw),
            (self.length, -hw),
            (self.length, hw),
            (0.0, hw),
        ]


class MeanderedAntenna(TraceGeometry):
    """A meandered inverted-F or simple patch antenna structure."""
    
    def __init__(self, frequency_hz: float = 2.4e9):
        super().__init__(50.0)
        self.frequency = frequency_hz
        
    def calculate_geometry(self, substrate: Substrate) -> None:
        # Calculate wavelength in the dielectric
        c = 299792458.0
        v = c / math.sqrt(substrate.er)
        wavelength_mm = (v / self.frequency) * 1000.0
        
        # Quarter wave monopole
        trace_length = wavelength_mm / 4.0
        self.width_mm = 1.0
        
        # Generate a simple meander (placeholder geometry)
        hw = self.width_mm / 2.0
        self.points = [
            (0.0, -hw),
            (trace_length, -hw),
            (trace_length, hw),
            (0.0, hw)
        ]
