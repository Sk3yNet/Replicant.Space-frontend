"""Device kinds the app recognizes by what a device does, not only by its type name, so a new variant the game adds
(v4.2.0, 2026-12-23: the signal loom, "a faster variant of the survey drone") works where the old type does."""
from __future__ import annotations

# survey drone variants by type name: the signal loom's type name is unverified live (guess from the changelog)
SURVEY_DRONE_TYPES = ("survey_drone", "signal_loom")


def is_survey_drone(d: dict) -> bool:
    """A survey drone or a variant of one: its type, or a stowable device with the survey feature that isn't a
    controller, a belt surveyor or a modular one (the planetary surveyor: cruise, survey, modular)."""
    t = d.get("device_type") or ""
    if any(k in t for k in SURVEY_DRONE_TYPES):
        return True
    f = d.get("features") or []
    return "survey" in f and "stow" in f and "modular" not in f and "controller" not in t and t != "belt_surveyor"
