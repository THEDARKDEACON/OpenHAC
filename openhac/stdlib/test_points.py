"""Mechanical test-point modules for ICT / bring-up (REL-003)."""

from openhac.core.base import Component, Module


class TestPoint(Module):
    """Single test point; the design chooses the part (pad size / style)."""

    __test__ = False  # not a pytest class

    def __init__(self, part: str, *, name: str = "TestPoint"):
        super().__init__(name)
        tp = self.add(Component(part))
        pins = tp.part.get_pins()
        if len(pins) != 1:
            raise ValueError(f"test point part {part!r} has {len(pins)} pins; expected 1")
        self.declare_interface("pad", pins[0])
