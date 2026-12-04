"""Repository safety checks: the tracked env template must never contain real credentials."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SECRET_NAMES = ("KEY", "TOKEN", "SECRET", "PASSWORD")


def test_env_example_has_only_placeholders():
    for n, raw in enumerate((ROOT / ".env.example").read_text(encoding="utf-8").splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, value = (part.strip() for part in line.split("=", 1))
        if any(word in name.upper() for word in SECRET_NAMES):
            assert value == "", f".env.example line {n}: {name} must be empty (put real values in .env)"


def test_env_is_gitignored():
    rules = (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert ".env" in rules and "!.env.example" in rules
