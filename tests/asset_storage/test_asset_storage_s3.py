"""S3AssetStorage-Tests mit moto. Spiegelt weitgehend die Local-Suite."""

from __future__ import annotations

import time

import boto3
import pytest
from moto import mock_aws

from asset_storage import AssetStorageError, S3AssetStorage, S3Config
from tests.asset_storage.conftest import CSV_BYTES, CSV_RAW, IMAGE, PDF, PDF_BYTES, PNG_BYTES

BUCKET = "test-assets"


@pytest.fixture
def s3_store():
    with mock_aws():
        client = boto3.client("s3", region_name="us-east-1")
        client.create_bucket(Bucket=BUCKET)
        store = S3AssetStorage(S3Config(bucket=BUCKET), client=client)
        yield store


# ── Roundtrip ────────────────────────────────────────────────────────────


def test_put_get_roundtrip_pdf(s3_store: S3AssetStorage) -> None:
    ref = s3_store.put("core", PDF, "Q1 Report.pdf", PDF_BYTES, "application/pdf")
    assert ref.key.startswith("core/pdf/")
    assert ref.scope is None
    assert ref.original_filename == "Q1 Report.pdf"
    assert len(ref.etag) == 64
    assert s3_store.get("core", ref) == PDF_BYTES


def test_put_preserves_unicode_filename(s3_store: S3AssetStorage) -> None:
    name = "Bürgeranträge Q1 — März.pdf"
    s3_store.put("core", PDF, name, PDF_BYTES, "application/pdf")
    refs = s3_store.list("core", PDF)
    assert len(refs) == 1
    assert refs[0].original_filename == name


def test_list_newest_first(s3_store: S3AssetStorage) -> None:
    r1 = s3_store.put("core", PDF, "a.pdf", PDF_BYTES, "application/pdf")
    time.sleep(1.1)
    r2 = s3_store.put("core", PDF, "b.pdf", PDF_BYTES, "application/pdf")
    refs = s3_store.list("core", PDF)
    assert [r.key for r in refs] == [r2.key, r1.key]


def test_list_empty(s3_store: S3AssetStorage) -> None:
    assert s3_store.list("core", PDF) == []


def test_delete_removes_object(s3_store: S3AssetStorage) -> None:
    ref = s3_store.put("core", PDF, "x.pdf", PDF_BYTES, "application/pdf")
    s3_store.delete("core", ref)
    assert s3_store.list("core", PDF) == []
    with pytest.raises(AssetStorageError) as exc:
        s3_store.get("core", ref)
    assert exc.value.http_status == 404


# ── Scope ────────────────────────────────────────────────────────────────


def test_put_with_scope(s3_store: S3AssetStorage) -> None:
    ref = s3_store.put("grp", PDF, "a.pdf", PDF_BYTES, "application/pdf", scope="opg-dmc")
    assert ref.key.startswith("grp/opg-dmc/pdf/")
    assert ref.scope == "opg-dmc"


def test_list_scope_isolation(s3_store: S3AssetStorage) -> None:
    s3_store.put("grp", PDF, "a.pdf", PDF_BYTES, "application/pdf", scope="opg-dmc")
    s3_store.put("grp", PDF, "b.pdf", PDF_BYTES, "application/pdf", scope="opg-hhg")
    s3_store.put("grp", PDF, "c.pdf", PDF_BYTES, "application/pdf")  # root

    dmc = s3_store.list("grp", PDF, scope="opg-dmc")
    hhg = s3_store.list("grp", PDF, scope="opg-hhg")
    root = s3_store.list("grp", PDF)

    assert len(dmc) == 1 and dmc[0].scope == "opg-dmc"
    assert len(hhg) == 1 and hhg[0].scope == "opg-hhg"
    assert len(root) == 1 and root[0].scope is None


# ── Validierung (die Helper sind shared — hier nur Smoke) ───────────────


def test_rejects_invalid_tenant(s3_store: S3AssetStorage) -> None:
    with pytest.raises(AssetStorageError) as exc:
        s3_store.put("../etc", PDF, "a.pdf", PDF_BYTES, "application/pdf")
    assert exc.value.http_status == 400


def test_rejects_wrong_content_type(s3_store: S3AssetStorage) -> None:
    with pytest.raises(AssetStorageError):
        s3_store.put("core", PDF, "a.pdf", PDF_BYTES, "image/png")


def test_rejects_pdf_without_magic(s3_store: S3AssetStorage) -> None:
    with pytest.raises(AssetStorageError):
        s3_store.put("core", PDF, "fake.pdf", b"not pdf", "application/pdf")


def test_csv_has_no_magic_check(s3_store: S3AssetStorage) -> None:
    ref = s3_store.put("core", CSV_RAW, "ok.csv", CSV_BYTES, "text/csv")
    assert ref.kind == "csv_raw"


def test_image_magic_works(s3_store: S3AssetStorage) -> None:
    ref = s3_store.put("core", IMAGE, "ok.png", PNG_BYTES, "image/png")
    assert ref.kind == "image"


# ── Tenant-Crossing ──────────────────────────────────────────────────────


def test_get_rejects_foreign_tenant(s3_store: S3AssetStorage) -> None:
    ref = s3_store.put("alpha", PDF, "a.pdf", PDF_BYTES, "application/pdf")
    with pytest.raises(AssetStorageError) as exc:
        s3_store.get("beta", ref)
    assert exc.value.http_status == 403


def test_list_tenant_isolation(s3_store: S3AssetStorage) -> None:
    s3_store.put("alpha", PDF, "a.pdf", PDF_BYTES, "application/pdf")
    s3_store.put("beta", PDF, "b.pdf", PDF_BYTES, "application/pdf")
    assert len(s3_store.list("alpha", PDF)) == 1
    assert len(s3_store.list("beta", PDF)) == 1


# ── Presigned URL ────────────────────────────────────────────────────────


def test_presigned_url_looks_sane(s3_store: S3AssetStorage) -> None:
    ref = s3_store.put("core", PDF, "a.pdf", PDF_BYTES, "application/pdf")
    url = s3_store.presigned_get_url("core", ref, expires_s=60)
    assert url.startswith("https://") or url.startswith("http://")
    assert ref.key.replace("/", "%2F") in url or ref.key in url
    assert "Signature=" in url or "X-Amz-Signature=" in url


# ── from_env ─────────────────────────────────────────────────────────────


def test_from_env_missing_bucket_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("TEST_S3_BUCKET", raising=False)
    with pytest.raises(AssetStorageError) as exc:
        S3AssetStorage.from_env("TEST_")
    assert exc.value.http_status == 500


def test_from_env_reads_prefix(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FOO_S3_BUCKET", "bkt")
    monkeypatch.setenv("FOO_S3_ENDPOINT", "https://example.invalid")
    monkeypatch.setenv("FOO_S3_REGION", "eu-west-1")
    monkeypatch.setenv("FOO_S3_ACCESS_KEY", "AKIA")
    monkeypatch.setenv("FOO_S3_SECRET_KEY", "secret")
    with mock_aws():
        store = S3AssetStorage.from_env("FOO_")
        assert store._bucket == "bkt"  # noqa: SLF001 — innerer Check ist ok im Test


# ── Foreign Objects im Bucket (nicht von uns) ────────────────────────────


def test_list_skips_objects_without_metadata(s3_store: S3AssetStorage) -> None:
    """Wenn jemand direkt ins Bucket hochlädt (ohne unsere Metadata),
    soll list() das Object überspringen — sonst rekonstruieren wir einen
    halben AssetRef.
    """
    # Regulärer Upload
    ref = s3_store.put("core", PDF, "a.pdf", PDF_BYTES, "application/pdf")
    # Foreign Upload ohne Metadata
    s3_store._client.put_object(  # noqa: SLF001
        Bucket=BUCKET,
        Key="core/pdf/2026/04/foreign.pdf",
        Body=b"%PDF-1.4",
        ContentType="application/pdf",
    )
    refs = s3_store.list("core", PDF)
    assert len(refs) == 1
    assert refs[0].key == ref.key
