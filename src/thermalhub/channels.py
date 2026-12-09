# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 CodeAIForge
"""A speed channel is anything with a duty cycle: pump, AIO fan, motherboard header, GPU fan.

Modes a channel may offer:
  auto      hand control back to the BIOS / GPU driver (hwmon, NVIDIA)
  fixed     constant duty
  curve     duty from a temperature source, computed by the bridge every poll
  hardware  duty curve stored in the device itself (liquid temperature), survives the bridge
"""


class Channel:
    backend = "?"

    def __init__(self, cid, group_id, group, label, kind, hw_min=0, hw_max=100):
        self.id = cid
        self.group_id = group_id
        self.group = group
        self.label = label
        self.kind = kind  # pump | fan | case | gpu
        self.hw_min = hw_min
        self.hw_max = hw_max
        self.modes = ["fixed", "curve", "target"]
        self.writable = True
        self.note = None
        self.hardware_domain = (20, 60)  # liquid temperature range for "hardware" curves

    # --- readings (override)
    def read(self):
        """Return {'rpm': int|None, 'duty': float|None}."""
        return {"rpm": None, "duty": None}

    # --- control (override what the backend supports)
    def set_fixed(self, duty):
        raise NotImplementedError

    def set_hardware(self, points):
        raise NotImplementedError

    def set_auto(self):
        raise NotImplementedError

    def describe(self):
        r = self.read()
        return {
            "id": self.id,
            "backend": self.backend,
            "group_id": self.group_id,
            "group": self.group,
            "label": self.label,
            "kind": self.kind,
            "rpm": r.get("rpm"),
            "duty": r.get("duty"),
            "modes": self.modes,
            "writable": self.writable,
            "note": self.note,
            "hw_max": self.hw_max,
        }
