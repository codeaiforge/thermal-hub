"""Minimal stand-in for nvidia-ml-py: one GPU with two fans."""

NVML_TEMPERATURE_GPU = 0
FAN = [45, 45]
AUTO = [True, True]


def nvmlInit():
    pass


def nvmlDeviceGetCount():
    return 1


def nvmlDeviceGetHandleByIndex(i):
    return "gpu0"


def nvmlDeviceGetName(h):
    return b"NVIDIA GeForce RTX 3070"


def nvmlDeviceGetNumFans(h):
    return 2


def nvmlDeviceGetMinMaxFanSpeed(h):
    return (30, 100)


def nvmlDeviceGetFanSpeed_v2(h, i):
    return FAN[i]


def nvmlDeviceSetFanSpeed_v2(h, i, speed):
    FAN[i] = speed
    AUTO[i] = False


def nvmlDeviceSetDefaultFanSpeed_v2(h, i):
    FAN[i] = 45
    AUTO[i] = True


def nvmlDeviceGetTemperature(h, sensor):
    return 51
