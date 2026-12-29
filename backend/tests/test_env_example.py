"""`.env.example` and the Compose files name the same settings, and the example works as it is."""

import re
from pathlib import Path

from smart_basket.config import Settings

ROOT = Path(__file__).resolve().parents[2]
EXAMPLE = ROOT / ".env.example"
#: Only for the backend outside Docker: Compose gives its containers their own.
HOST_ONLY = {"DATABASE_URL", "VALHALLA_URL", "DATA_DIR"}


def _example_names() -> set[str]:
    return set(re.findall(r"^(?:# )?([A-Z][A-Z_]+)=", EXAMPLE.read_text("utf-8"), re.MULTILINE))


def _compose_names() -> set[str]:
    compose = "\n".join(
        (ROOT / name).read_text("utf-8")
        for name in ("compose.yaml", "compose.rules.yaml", "compose.openai.yaml")
    )
    return set(re.findall(r"(?<!\$)\$\{([A-Z_]+)", compose))


def test_every_variable_compose_reads_is_in_the_example():
    assert _compose_names() - _example_names() == set()


def test_every_variable_of_the_example_reaches_compose():
    assert _example_names() - _compose_names() == HOST_ONLY


def test_the_backend_outside_docker_takes_the_password_of_the_db_service(monkeypatch, tmp_path):
    for name in _example_names():
        monkeypatch.delenv(name, raising=False)
    env = tmp_path / ".env"
    env.write_text(EXAMPLE.read_text("utf-8").replace("=change-me\n", "=secret1\n"), "utf-8")

    settings = Settings(_env_file=env)

    assert settings.database_url == (
        "postgresql+psycopg://smart_basket:secret1@localhost:5432/smart_basket"
    )
    assert settings.valhalla_url == "http://localhost:8002"
