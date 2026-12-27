"""What a check is, and how the areas are weighted. Weights are provisional judgment, not a standard."""
from dataclasses import dataclass, field

AREAS = {
    "verify": ("Can an agent verify its work?", 30),
    "quality": ("Code quality", 25),
    "guardrails": ("Delivery guardrails", 20),
    "context": ("Agent context", 15),
    "governance": ("AI governance", 10),
}


@dataclass
class Check:
    area: str
    name: str
    weight: float
    ratio: float | None  # 0..1, or None when it does not apply
    evidence: str
    details: list[str] = field(default_factory=list)
    root: str = ""  # checks that fail for the same reason share a root, and count as one gap


def grade(value: float, good: float, bad: float) -> float:
    """1 at or below `good`, 0 at or above `bad`, linear between."""
    return max(0.0, min(1.0, (bad - value) / (bad - good)))


def pct(x: float) -> str:
    return f"{x:.0%}" if x == 0 or x >= .01 else "<1%"
