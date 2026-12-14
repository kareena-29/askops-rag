from dataclasses import dataclass


@dataclass(frozen=True)
class Principal:
    subject: str = "askops-demo-user"
    tenant: str = "askops-workspace"
    groups: tuple[str, ...] = ("workspace",)
    admin: bool = True


def principal() -> Principal:
    return Principal()
