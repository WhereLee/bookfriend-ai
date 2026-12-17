from __future__ import annotations


class AdmissionBusy(RuntimeError):
    pass


class SessionBusy(RuntimeError):
    pass


__all__ = ["AdmissionBusy", "SessionBusy"]
