"""Modelo acordado por el equipo para definir los escenarios."""
import os

ANALYZER_ALIAS = "Opus 5.5 High"
ANALYZER_MODEL = "claude-opus-5-5"
ANALYZER_EFFORT = "high"


def analyzer_model():
    return os.environ.get("DADI_ANALYZER_MODEL", ANALYZER_MODEL)

