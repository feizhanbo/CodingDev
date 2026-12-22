"""Optional batch admission at the transport boundary, including parse retries."""

from contextvars import ContextVar

active_meter = ContextVar("active_meter", default=None)


def admit(messages, maximum):
    meter = active_meter.get()
    if meter is not None:
        meter.admit(messages, maximum)


def settle(total, inputs, outputs):
    meter = active_meter.get()
    if meter is not None:
        meter.settle(total, inputs, outputs)
