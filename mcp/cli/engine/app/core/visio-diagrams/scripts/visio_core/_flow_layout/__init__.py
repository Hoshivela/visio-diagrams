"""Controlled F5 entry. Never imported by the public command path."""
from .plan import make_plan


def generate_flow(*args, **kwargs):
    from .pipeline import generate_flow as run
    return run(*args, **kwargs)
