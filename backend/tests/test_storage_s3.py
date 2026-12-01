from __future__ import annotations

from io import BytesIO
from pathlib import Path

import pytest
from botocore.exceptions import ClientError
from botocore.response import StreamingBody
from botocore.stub import Stubber

from app.config import Settings
from app.services.storage import S3Storage, build_storage


def s3_settings(**overrides) -> Settings:
    values: dict[str, object] = {
        "storage_backend": "s3",
        "s3_bucket": "muzdyq-media",
        "s3_endpoint_url": "https://demo.storage.supabase.co/storage/v1/s3",
        "s3_region": "eu-central-1",
        "s3_access_key_id": "test-key",
        "s3_secret_access_key": "test-secret",
        "s3_prefix": "muzdyq/",
    }
    values.update(overrides)
    return Settings(**values)


def test_s3_storage_uses_path_style_for_supabase() -> None:
    storage = S3Storage(s3_settings())

    assert storage.bucket == "muzdyq-media"
    assert storage.client.meta.config.s3 == {"addressing_style": "path"}


def test_s3_storage_roundtrip_with_prefix() -> None:
    storage = S3Storage(s3_settings())
    expected = {"Bucket": "muzdyq-media", "Key": "muzdyq/photos/2026-07/x.jpg"}

    with Stubber(storage.client) as stubber:
        stubber.add_response("put_object", {}, {**expected, "Body": b"data"})
        assert storage.save("photos/2026-07/x.jpg", b"data") == "photos/2026-07/x.jpg"

        stubber.add_response(
            "get_object",
            {"Body": StreamingBody(BytesIO(b"data"), 4)},
            expected,
        )
        assert storage.read("photos/2026-07/x.jpg") == b"data"

        stubber.add_response("delete_object", {}, expected)
        storage.delete("photos/2026-07/x.jpg")
        stubber.assert_no_pending_responses()


def test_s3_missing_object_raises_file_not_found() -> None:
    storage = S3Storage(s3_settings())

    with Stubber(storage.client) as stubber:
        stubber.add_client_error(
            "get_object",
            service_error_code="NoSuchKey",
            service_message="The specified key does not exist.",
            http_status_code=404,
        )
        with pytest.raises(FileNotFoundError):
            storage.read("photos/missing.jpg")


def test_s3_exists_maps_missing_and_propagates_errors() -> None:
    storage = S3Storage(s3_settings())
    expected = {"Bucket": "muzdyq-media", "Key": "muzdyq/photos/x.jpg"}

    with Stubber(storage.client) as stubber:
        stubber.add_client_error("head_object", http_status_code=404)
        assert storage.exists("photos/x.jpg") is False

        stubber.add_response("head_object", {}, expected)
        assert storage.exists("photos/x.jpg") is True
        stubber.assert_no_pending_responses()

    with Stubber(storage.client) as stubber:
        stubber.add_client_error(
            "head_object",
            service_error_code="AccessDenied",
            service_message="Access Denied",
            http_status_code=403,
        )
        with pytest.raises(ClientError):
            storage.exists("photos/x.jpg")


def test_build_storage_selects_backend(tmp_path: Path) -> None:
    assert isinstance(build_storage(s3_settings()), S3Storage)

    local = build_storage(
        Settings(media_root=tmp_path / "media", storage_backend="local")
    )
    assert not isinstance(local, S3Storage)
    assert (tmp_path / "media").is_dir()
