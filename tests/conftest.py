import json
from collections.abc import Generator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings, get_settings
from app.database import Base, configure_session_factory, create_app_engine, get_db
from app.main import create_app
from app.middleware.authentication import verifier
from app.models.enums import UserRole, VehicleStatus
from app.models.user import User
from app.models.vehicle import Vehicle


@pytest.fixture()
def test_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_path = tmp_path / "test_fleet.db"
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    db_url = f"sqlite:///{db_path.as_posix()}"

    monkeypatch.setenv("ENV", "test")
    monkeypatch.setenv("DATABASE_URL", db_url)
    monkeypatch.setenv("DATA_DIR", str(data_dir))
    monkeypatch.setenv("MOCK_USER_EMAIL", "admin@example.com")
    monkeypatch.setenv("CF_ACCESS_TEAM_DOMAIN", "scu-test.cloudflareaccess.com")
    monkeypatch.setenv("CF_ACCESS_AUD", "test-aud-tag-123")
    monkeypatch.setenv("MAX_UPLOAD_SIZE", str(2 * 1024 * 1024))
    get_settings.cache_clear()
    verifier.clear_cache()

    eng = create_app_engine(db_url)
    configure_session_factory(eng)
    Base.metadata.create_all(bind=eng)
    TestingSessionLocal = sessionmaker(bind=eng, autoflush=False, autocommit=False, expire_on_commit=False)

    app = create_app()

    def override_get_db() -> Generator[Session, None, None]:
        db = TestingSessionLocal()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db

    yield {
        "app": app,
        "engine": eng,
        "SessionLocal": TestingSessionLocal,
        "db_path": db_path,
        "data_dir": data_dir,
    }

    app.dependency_overrides.clear()
    eng.dispose()
    get_settings.cache_clear()


@pytest.fixture()
def client(test_env) -> TestClient:
    return TestClient(test_env["app"])


@pytest.fixture()
def db_session(test_env) -> Generator[Session, None, None]:
    db = test_env["SessionLocal"]()
    try:
        yield db
    finally:
        db.close()


@pytest.fixture()
def seeded_data(db_session: Session) -> dict:
    admin = User(full_name="Admin SCU", email="admin@example.com", role=UserRole.ADMIN, is_active=True)
    vol_a = User(full_name="Volontario A", email="vol_a@example.com", role=UserRole.VOLUNTEER, is_active=True)
    vol_b = User(full_name="Volontario B", email="vol_b@example.com", role=UserRole.VOLUNTEER, is_active=True)
    vol_c = User(full_name="Volontario C", email="vol_c@example.com", role=UserRole.VOLUNTEER, is_active=True)
    db_session.add_all([admin, vol_a, vol_b, vol_c])
    db_session.flush()

    v1 = Vehicle(
        name="Panda SCU",
        make="Fiat",
        model="Panda",
        plate="AA111AA",
        current_odometer=50000,
        status=VehicleStatus.AVAILABLE,
    )
    v2 = Vehicle(
        name="Sandero SCU",
        make="Dacia",
        model="Sandero",
        plate="BB222BB",
        current_odometer=12000,
        status=VehicleStatus.AVAILABLE,
    )
    db_session.add_all([v1, v2])
    db_session.commit()
    return {
        "admin": admin,
        "vol_a": vol_a,
        "vol_b": vol_b,
        "vol_c": vol_c,
        "v1": v1,
        "v2": v2,
    }


def headers_for(email: str) -> dict[str, str]:
    return {"X-Mock-User-Email": email}
