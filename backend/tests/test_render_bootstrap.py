from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location(
    "render_bootstrap", ROOT / "scripts" / "render_bootstrap.py"
)
assert SPEC is not None and SPEC.loader is not None
bootstrap = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(bootstrap)

BLUEPRINT = ROOT / "render.yaml"


def env_file(tmp_path: Path, **overrides: str) -> Path:
    values = {
        "RENDER_API_KEY": "rnd_test",
        "DATABASE_URL": (
            "postgresql://postgres.abc:secret@aws-0-eu-central-1.pooler.supabase.com"
            ":5432/postgres?sslmode=require"
        ),
        "S3_ENDPOINT_URL": "https://abc.storage.supabase.co/storage/v1/s3",
        "S3_REGION": "eu-central-1",
        "S3_ACCESS_KEY_ID": "key",
        "S3_SECRET_ACCESS_KEY": "secret",
    }
    values.update(overrides)
    path = tmp_path / ".env.render"
    path.write_text("\n".join(f"{k}={v}" for k, v in values.items()), encoding="utf-8")
    return path


def test_blueprint_is_parsed_like_the_dashboard_would() -> None:
    blueprint = bootstrap.read_blueprint(BLUEPRINT)
    entries = {entry["key"]: entry for entry in blueprint["env_vars"]}

    assert blueprint["name"] == "muzdyq-api"
    assert blueprint["region"] == "singapore"
    assert blueprint["plan"] == "free"
    assert blueprint["dockerfile_path"] == "./backend/Dockerfile"
    assert blueprint["docker_context"] == "./backend"
    assert blueprint["health_check_path"] == "/api/health"

    sync = {key for key, entry in entries.items() if "value" not in entry and "generate" not in entry}
    generated = {key for key, entry in entries.items() if entry.get("generate") == "true"}
    assert sync == {
        "DATABASE_URL",
        "S3_ENDPOINT_URL",
        "S3_REGION",
        "S3_ACCESS_KEY_ID",
        "S3_SECRET_ACCESS_KEY",
    }
    assert generated == {"ADMIN_TOKEN", "IP_HASH_SALT"}


def test_payload_keeps_generated_secrets_and_masks_nothing_in_requests(
    tmp_path: Path,
) -> None:
    blueprint = bootstrap.read_blueprint(BLUEPRINT)
    values = bootstrap.build_env_values(
        blueprint, bootstrap.read_env_file(env_file(tmp_path))
    )
    payload = bootstrap.service_payload(blueprint, {}, values, "usr-test")

    details = payload["serviceDetails"]
    assert details["runtime"] == "docker"
    assert details["region"] == "singapore"
    assert details["envSpecificDetails"]["dockerfilePath"] == "./backend/Dockerfile"

    env = {item["key"]: item for item in payload["envVars"]}
    assert env["DATABASE_URL"]["value"].startswith("postgresql://")
    assert env["ADMIN_TOKEN"] == {"key": "ADMIN_TOKEN", "generateValue": True}
    assert env["PUBLIC_BASE_URL"]["value"] == "https://muzdyq.vercel.app"

    masked = bootstrap.redact(payload)
    masked_env = {item["key"]: item for item in masked["envVars"]}
    assert masked_env["S3_SECRET_ACCESS_KEY"]["value"] == "***"
    assert masked_env["DATABASE_URL"]["value"] == "***"


def test_missing_secret_is_reported_by_name(tmp_path: Path) -> None:
    blueprint = bootstrap.read_blueprint(BLUEPRINT)
    path = tmp_path / ".env.render"
    path.write_text("RENDER_API_KEY=rnd_test\n", encoding="utf-8")

    with pytest.raises(bootstrap.BootstrapError) as excinfo:
        bootstrap.build_env_values(blueprint, bootstrap.read_env_file(path))
    assert "DATABASE_URL" in str(excinfo.value)


def test_placeholders_are_rejected(tmp_path: Path) -> None:
    blueprint = bootstrap.read_blueprint(BLUEPRINT)
    values = bootstrap.read_env_file(
        env_file(tmp_path, S3_REGION="<project-region>")
    )

    with pytest.raises(bootstrap.BootstrapError) as excinfo:
        bootstrap.build_env_values(blueprint, values)
    assert "S3_REGION" in str(excinfo.value)


@pytest.mark.parametrize(
    "url",
    [
        "postgresql://u:p@host:6543/postgres",
        "postgresql://u:p@db.abcdefgh.supabase.co:5432/postgres",
        "mysql://u:p@host:3306/db",
    ],
)
def test_unsupported_database_urls_fail_fast(url: str) -> None:
    with pytest.raises(bootstrap.BootstrapError):
        bootstrap.validate_database_url(url)


@pytest.mark.parametrize(
    ("url", "slug"),
    [
        ("https://github.com/mossimka/muzdyq", "mossimka/muzdyq"),
        ("https://github.com/mossimka/muzdyq.git", "mossimka/muzdyq"),
        ("git@github.com:mossimka/muzdyq.git", "mossimka/muzdyq"),
    ],
)
def test_repo_slug(url: str, slug: str) -> None:
    assert bootstrap.repo_slug(url) == slug


def test_patch_vercel_rewrites_every_rewrite(tmp_path: Path, monkeypatch) -> None:
    config = tmp_path / "vercel.json"
    config.write_text(
        json.dumps(
            {
                "rewrites": [
                    {"source": "/api/:path*", "destination": "https://REPLACE-WITH-YOUR-SERVICE.onrender.com/api/:path*"},
                    {"source": "/docs", "destination": "https://REPLACE-WITH-YOUR-SERVICE.onrender.com/docs"},
                ]
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(bootstrap, "VERCEL_CONFIG", config)

    assert bootstrap.patch_vercel("https://muzdyq-api.onrender.com") is True
    text = config.read_text(encoding="utf-8")
    assert text.count("https://muzdyq-api.onrender.com") == 2
    assert "REPLACE-WITH" not in text
    assert bootstrap.patch_vercel("https://muzdyq-api.onrender.com") is False
