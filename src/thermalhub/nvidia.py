# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 CodeAIForge
"""NVIDIA GPU fans and temperatures via NVML (nvidia-ml-py).

Reading works as any user. Setting fan speed needs root (an NVML restriction), so control is only
offered when the bridge runs as root; otherwise the fans are shown read-only.
"""

import logging
import os

from .channels import Channel

log = logging.getLogger("thermalhub.nvidia")


class NvChannel(Channel):
    backend = "nvidia"

    def __init__(self, nv, handle, gi, fi, name, can_write):
        super().__init__(f"nv:{gi}:fan{fi}", f"nv{gi}", name, f"GPU fan {fi + 1}", "gpu")
        self.nv, self.h, self.fi = nv, handle, fi
        try:
            self.hw_min, self.hw_max = nv.nvmlDeviceGetMinMaxFanSpeed(handle)
        except Exception:
            self.hw_min, self.hw_max = 30, 100
        self.taken = False
        self.writable = can_write
        self.note = None if can_write else "control needs ThermalHub to run as root: sudo thermalhub-setup --nvidia-control"
        self.modes = ["auto", "fixed", "curve", "target"] if can_write else ["auto"]

    def read(self):
        duty = rpm = None
        try:
            duty = self.nv.nvmlDeviceGetFanSpeed_v2(self.h, self.fi)
        except Exception:
            pass
        try:
            rpm = self.nv.nvmlDeviceGetFanSpeedRPM(self.h, self.fi).speed  # newer drivers only
        except Exception:
            pass
        return {"rpm": rpm, "duty": duty}

    def set_fixed(self, duty, remember=lambda *_: None):
        if not self.taken:
            remember(self.id, "default")
        self.nv.nvmlDeviceSetFanSpeed_v2(self.h, self.fi, int(duty))
        self.taken = True

    def set_auto(self, original=None):
        if self.taken or original is not None:
            self.nv.nvmlDeviceSetDefaultFanSpeed_v2(self.h, self.fi)
        self.taken = False


class NvBackend:
    def __init__(self):
        self.ok, self.reason, self.gpus, self.channels_ = False, None, [], []
        try:
            import pynvml as nv

            nv.nvmlInit()
        except Exception as e:
            self.reason = f"NVML unavailable: {e}"
            return
        self.nv = nv
        can_write = os.geteuid() == 0
        try:
            for gi in range(nv.nvmlDeviceGetCount()):
                h = nv.nvmlDeviceGetHandleByIndex(gi)
                name = nv.nvmlDeviceGetName(h)
                name = name.decode() if isinstance(name, bytes) else name
                self.gpus.append((gi, h, name))
                try:
                    nfans = nv.nvmlDeviceGetNumFans(h)
                except Exception:
                    nfans = 0
                for fi in range(nfans):
                    self.channels_.append(NvChannel(nv, h, gi, fi, name, can_write))
            self.ok = True
            log.info("nvidia: %d GPU(s), %d fan(s), control=%s", len(self.gpus), len(self.channels_), can_write)
        except Exception as e:
            self.reason = str(e)

    def channels(self):
        return self.channels_

    def usage(self):
        """The first GPU's load in %, or None."""
        try:
            return self.nv.nvmlDeviceGetUtilizationRates(self.gpus[0][1]).gpu
        except Exception:
            return None

    def sources(self):
        out = []
        for gi, h, name in self.gpus:
            try:
                t = self.nv.nvmlDeviceGetTemperature(h, self.nv.NVML_TEMPERATURE_GPU)
            except Exception:
                t = None
            out.append({"id": f"nv:{gi}", "label": f"GPU · {name}", "kind": "gpu", "value": t})
        return out
