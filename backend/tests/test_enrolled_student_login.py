import asyncio
import os
from unittest.mock import patch
from uuid import uuid4

import pytest
from beanie import init_beanie
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from motor.motor_asyncio import AsyncIOMotorClient
from minio import Minio

with patch.object(Minio, "bucket_exists", return_value=True):
    from app.api.v1 import auth, courses
from app.core.config import settings
from app.core.db.mongodb import MongoDB
from app.repositories.course import Course
from app.repositories.project import Project
from app.repositories.refresh_token import RefreshToken
from app.repositories.user import User
from app.services.auth_service import create_access_token, get_password_hash
from app.websocket.socketio_server import authenticate_socket


@pytest.fixture
async def login_db(monkeypatch):
    uri = os.getenv("COURSE_TEST_MONGODB_URI") or os.getenv("CHAT_TEST_MONGODB_URI")
    if not uri:
        pytest.skip("Student login integration requires test MongoDB")
    client = AsyncIOMotorClient(uri, serverSelectionTimeoutMS=3000)
    db = client[f"enrolled_login_{uuid4().hex}"]
    monkeypatch.setattr(MongoDB, "client", client)
    monkeypatch.setattr(settings, "MONGODB_DB_NAME", db.name)
    monkeypatch.setattr(settings, "STUDENT_NUMBER_LOGIN_ENABLED", True)
    try:
        await init_beanie(database=db, document_models=[User, Course, Project, RefreshToken])
        yield db
    finally:
        await client.drop_database(db.name)
        client.close()


async def test_sign_in_requires_selected_staff_role_or_an_imported_student(login_db, monkeypatch):
    password = "local-test-only-1122"
    password_hash = get_password_hash(password)
    for role in ("teacher", "admin", "student"):
        await User(username=role, email=f"{role}@sample.test", password_hash=password_hash, role=role).insert()
    teacher = await User.find_one(User.username == "teacher")
    first = await Course(name="First", semester="2026", teacher_id=str(teacher.id), invite_code="CLASS1").insert()
    second = await Course(name="Second", semester="2026", teacher_id=str(teacher.id), invite_code="CLASS2").insert()
    await User(
        username="Half enrolled", email="", password_hash="", role="student",
        student_number="ORPHAN-1", class_id=str(first.id),
    ).insert()
    app = FastAPI()
    app.include_router(auth.router)
    app.include_router(courses.router)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        async def staff_sign_in(account, role=None):
            return await client.post("/auth/login", json={
                "username": account, "password": password, **({"role": role} if role else {}),
            })

        async def student_sign_in(number):
            return await client.post("/auth/student-login", json={"student_number": number})

        def bearer(response):
            return {"Authorization": f"Bearer {response.json()['access_token']}"}

        teacher_response = await staff_sign_in("teacher", "teacher")
        admin_response = await staff_sign_in("admin", "admin")
        assert teacher_response.status_code == 200 and teacher_response.json()["user"]["role"] == "teacher"
        assert admin_response.status_code == 200 and admin_response.json()["user"]["role"] == "admin"
        assert (await staff_sign_in("teacher", "admin")).status_code == 401
        assert (await staff_sign_in("student")).status_code == 401
        assert (await student_sign_in("teacher")).status_code == 401
        assert (await student_sign_in("00123A")).status_code == 401
        assert (await student_sign_in("ORPHAN-1")).status_code == 401
        assert (await client.post("/auth/register", json={
            "username": "not-enrolled", "email": "not-enrolled@example.org", "password": password,
        })).status_code == 403

        async def import_rows(course, students, session=teacher_response):
            return await client.post(f"/courses/{course.id}/students/bulk-import", headers=bearer(session),
                                     json={"students": students})

        row = {"student_number": "００１２３a", "username": "Student A"}
        imported = await import_rows(first, [row, {**row, "student_number": "00123A"}])
        assert imported.status_code == 200, imported.text
        assert imported.json()["created_count"] == 1 and imported.json()["skipped_count"] == 1
        saved = await User.find_one(User.student_number == "00123A")
        assert saved.password_hash == "" and saved.email == "" and saved.class_id == str(first.id)
        conflict = await import_rows(second, [row])
        assert conflict.json()["failed_count"] == 1 and conflict.json()["results"][0]["user_id"] is None
        roster = await client.get(f"/courses/{first.id}/students", headers=bearer(teacher_response))
        assert [item["student_number"] for item in roster.json()["students"]] == ["00123A"]
        concurrent = await asyncio.gather(*(
            import_rows(course, [{"student_number": "00124", "username": "Student B"}])
            for course in (first, second)
        ))
        assert sorted(response.json()["created_count"] for response in concurrent) == [0, 1]
        assert await User.find({"student_number": "00124"}).count() == 1
        concurrently_enrolled = await User.find_one(User.student_number == "00124")
        for course in (first, second):
            latest = await Course.get(course.id)
            assert (str(concurrently_enrolled.id) in latest.students) == (str(course.id) == concurrently_enrolled.class_id)

        student = await student_sign_in(" 00123a ")
        assert student.status_code == 200 and student.json()["user"]["role"] == "student", student.text
        assert (await import_rows(first, [row], student)).status_code == 403
        assert await authenticate_socket({"token": student.json()["access_token"]}) == str(saved.id)
        assert (await client.get("/auth/me", headers=bearer(student))).status_code == 200
        legacy_token = create_access_token({"sub": str(saved.id)})
        assert (await client.get("/auth/me", headers={"Authorization": f"Bearer {legacy_token}"})).status_code == 401
        renewal_data = {"refresh_token": student.json()["refresh_token"]}
        renewal = await client.post("/auth/refresh", json=renewal_data)
        assert renewal.status_code == 200, renewal.text
        assert renewal.json()["refresh_token"] != renewal_data["refresh_token"]
        assert (await client.post("/auth/refresh", json=renewal_data)).status_code == 401

        removed = await client.delete(f"/courses/{first.id}/students/{saved.id}", headers=bearer(teacher_response))
        assert removed.status_code == 204
        assert (await student_sign_in("00123A")).status_code == 401
        assert (await client.get("/auth/me", headers=bearer(renewal))).status_code == 401
        assert (await client.post("/auth/refresh", json={"refresh_token": renewal.json()["refresh_token"]})).status_code == 401
        assert await authenticate_socket({"token": renewal.json()["access_token"]}) is None
        assert (await import_rows(second, [row])).json()["linked_count"] == 1
        assert (await client.get("/auth/me", headers=bearer(renewal))).status_code == 401
        assert (await student_sign_in("00123a")).status_code == 200

        monkeypatch.setattr(settings, "STUDENT_NUMBER_LOGIN_ENABLED", False)
        assert (await student_sign_in("00123A")).status_code == 403
