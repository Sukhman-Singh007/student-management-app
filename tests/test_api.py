import os
os.environ["DATABASE_URL"] = "sqlite:///./test_students.db"

from fastapi.testclient import TestClient
from main import app
from database import Base, engine

client = TestClient(app)

def setup_module():
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)

def test_health():
    assert client.get("/health").status_code == 200

def test_student_crud():
    payload = {
        "student_number":"TEST001","first_name":"Test","last_name":"Student",
        "email":"test.student@example.edu","major":"Computer Science","gpa":3.75,"status":"Active"
    }
    created = client.post("/api/students", json=payload)
    assert created.status_code == 201
    sid = created.json()["id"]

    fetched = client.get(f"/api/students/{sid}")
    assert fetched.status_code == 200
    assert fetched.json()["student_number"] == "TEST001"

    updated = client.put(f"/api/students/{sid}", json={"gpa":3.9})
    assert updated.status_code == 200
    assert updated.json()["gpa"] == 3.9

    deleted = client.delete(f"/api/students/{sid}")
    assert deleted.status_code == 200
    assert client.get(f"/api/students/{sid}").status_code == 404

def test_validation():
    bad = {
        "student_number":"X","first_name":"","last_name":"Student",
        "email":"not-an-email","major":"C","gpa":5.0,"status":"Unknown"
    }
    assert client.post("/api/students", json=bad).status_code == 422

def test_search_treats_wildcards_literally():
    payload = {
        "student_number":"TEST002","first_name":"Ann","last_name":"Lee",
        "email":"ann.lee@example.edu","major":"Computer Science","gpa":3.5,"status":"Active"
    }
    created = client.post("/api/students", json=payload)
    assert created.status_code == 201
    sid = created.json()["id"]
    try:
        # "%" and "_" are LIKE wildcards — searching for them must
        # not match every student in the table.
        assert client.get("/api/students", params={"search": "%"}).json() == []
        assert client.get("/api/students", params={"search": "_"}).json() == []
        # A plain substring still finds the student.
        found = client.get("/api/students", params={"search": "ann.lee"}).json()
        assert any(s["student_number"] == "TEST002" for s in found)
    finally:
        client.delete(f"/api/students/{sid}")

def test_duplicate_email_is_case_insensitive():
    payload = {
        "student_number":"TEST020","first_name":"Case","last_name":"Test",
        "email":"Case.Test@example.edu","major":"Computer Science","gpa":3.5,"status":"Active"
    }
    created = client.post("/api/students", json=payload)
    assert created.status_code == 201
    sid = created.json()["id"]
    try:
        # Same mailbox, different casing — must be rejected as a duplicate.
        twin = dict(payload, student_number="TEST021", email="case.test@example.edu")
        assert client.post("/api/students", json=twin).status_code == 409
        # Updating another student to that email (any casing) is one too.
        other = dict(payload, student_number="TEST022", email="other@example.edu")
        other_created = client.post("/api/students", json=other)
        assert other_created.status_code == 201
        other_id = other_created.json()["id"]
        try:
            resp = client.put(f"/api/students/{other_id}",
                               json={"email": "CASE.TEST@EXAMPLE.EDU"})
            assert resp.status_code == 409
        finally:
            client.delete(f"/api/students/{other_id}")
    finally:
        client.delete(f"/api/students/{sid}")

def test_major_and_status_filters_are_case_insensitive():
    payload = {
        "student_number":"TEST030","first_name":"Filter","last_name":"Test",
        "email":"filter.test@example.edu","major":"Computer Science","gpa":3.5,"status":"Active"
    }
    created = client.post("/api/students", json=payload)
    assert created.status_code == 201
    sid = created.json()["id"]
    try:
        # Lowercase filter values must match the stored casing.
        found = client.get("/api/students", params={"major": "computer science"}).json()
        assert any(s["student_number"] == "TEST030" for s in found)
        found = client.get("/api/students", params={"status": "active"}).json()
        assert any(s["student_number"] == "TEST030" for s in found)
        # A filter that matches nothing still returns nothing.
        assert client.get("/api/students", params={"major": "Biology"}).json() == []
    finally:
        client.delete(f"/api/students/{sid}")

def test_update_rejects_explicit_nulls():
    # An explicit null in a partial update used to reach the database
    # and crash the endpoint with a 500 (None assigned to a NOT NULL
    # column, or .lower() called on None in the duplicate check).
    # Nulls are not valid values for any field, so they must be
    # rejected with a 422 like any other invalid input.
    payload = {
        "student_number":"TEST040","first_name":"Null","last_name":"Test",
        "email":"null.test@example.edu","major":"Computer Science","gpa":3.5,"status":"Active"
    }
    created = client.post("/api/students", json=payload)
    assert created.status_code == 201
    sid = created.json()["id"]
    try:
        for bad in ({"gpa": None}, {"email": None}, {"status": None},
                    {"major": None}, {"student_number": None},
                    {"first_name": None}, {"last_name": None}):
            assert client.put(f"/api/students/{sid}", json=bad).status_code == 422
        # A valid partial update still works after the change.
        updated = client.put(f"/api/students/{sid}", json={"gpa": 3.9})
        assert updated.status_code == 200
        assert updated.json()["gpa"] == 3.9
    finally:
        client.delete(f"/api/students/{sid}")

def test_majors_list_and_stats_group_by_case():
    # "Computer Science", "computer science" and "COMPUTER SCIENCE"
    # are one major: /api/majors used to list all three spellings
    # and /api/stats counted three majors for them.
    before = [m for m in client.get("/api/majors").json()
              if m.lower() == "computer science"]
    before_count = client.get("/api/stats").json()["majors"]
    created_ids = []
    for i, (number, major) in enumerate((
        ("TEST050", "Computer Science"),
        ("TEST051", "computer science"),
        ("TEST052", "COMPUTER SCIENCE"),
    )):
        resp = client.post("/api/students", json={
            "student_number": number, "first_name": "Major",
            "last_name": f"Test{i}", "email": f"major.test{i}@example.edu",
            "major": major, "gpa": 3.0, "status": "Active",
        })
        assert resp.status_code == 201
        created_ids.append(resp.json()["id"])
    try:
        after = [m for m in client.get("/api/majors").json()
                 if m.lower() == "computer science"]
        assert len(after) == len(before) + 1
        assert client.get("/api/stats").json()["majors"] == before_count + 1
    finally:
        for sid in created_ids:
            client.delete(f"/api/students/{sid}")

def test_status_is_normalized_on_write():
    # Reads already matched status case-insensitively, but writes
    # rejected anything but the exact capitalisation ("active" came
    # back 422). Lowercase, uppercase and padded spellings are now
    # stored in their canonical form.
    for i, (given, expected) in enumerate((
        ("active", "Active"), ("ACTIVE", "Active"),
        ("  inactive  ", "Inactive"), ("graduated", "Graduated"),
    )):
        resp = client.post("/api/students", json={
            "student_number": f"STAT0{i}", "first_name": "Status",
            "last_name": f"Test{i}",
            "email": f"status.test{i}@example.edu",
            "major": "Computer Science", "gpa": 3.0, "status": given,
        })
        assert resp.status_code == 201
        assert resp.json()["status"] == expected
        sid = resp.json()["id"]
        try:
            # The same normalisation applies to partial updates, and
            # an unrecognised value is still rejected.
            updated = client.put(f"/api/students/{sid}",
                                 json={"status": "GRADUATED"})
            assert updated.status_code == 200
            assert updated.json()["status"] == "Graduated"
            assert client.put(f"/api/students/{sid}",
                              json={"status": "Unknown"}).status_code == 422
        finally:
            client.delete(f"/api/students/{sid}")

def test_stats_active_count_is_case_insensitive():
    # /api/stats counted active students with an exact-match
    # comparison (status == "Active") while the list filter already
    # matched case-insensitively — so a row stored with a
    # non-canonical spelling ("active", "ACTIVE") was listed by the
    # filter but missing from the stats count. Writes now normalise
    # status to the canonical spelling, but legacy rows written
    # before that (or inserted directly) can still carry other
    # casings, so the count itself must not depend on casing.
    from database import SessionLocal
    from models import Student

    before = client.get("/api/stats").json()
    db = SessionLocal()
    legacy = [
        Student(student_number="LEG090", first_name="Legacy", last_name="A",
                email="legacy90@example.edu", major="Biology", gpa=3.0,
                status="active"),
        Student(student_number="LEG091", first_name="Legacy", last_name="B",
                email="legacy91@example.edu", major="Biology", gpa=3.0,
                status="ACTIVE"),
        Student(student_number="LEG092", first_name="Legacy", last_name="C",
                email="legacy92@example.edu", major="Biology", gpa=3.0,
                status="inactive"),
    ]
    db.add_all(legacy)
    db.commit()
    db.close()
    try:
        after = client.get("/api/stats").json()
        # Both active spellings count; the inactive one does not.
        assert after["total_students"] == before["total_students"] + 3
        assert after["active_students"] == before["active_students"] + 2
        # And the list filter agrees with the count.
        listed = client.get("/api/students", params={"status": "active"}).json()
        assert len([s for s in listed if s["student_number"] in ("LEG090", "LEG091")]) == 2
    finally:
        db = SessionLocal()
        db.query(Student).filter(Student.student_number.in_(("LEG090", "LEG091", "LEG092"))).delete(synchronize_session=False)
        db.commit()
        db.close()

def test_concurrent_duplicate_create_returns_409_not_500():
    # Two creates with the same email arriving at once used to slip
    # past the duplicate pre-check together: the second insert hit
    # the database unique constraint and the endpoint answered 500
    # instead of 409. The unique constraint is the backstop, so a
    # failed insert must be reported as a duplicate, not a crash.
    import threading

    payload = {
        "student_number": "TEST080", "first_name": "Race",
        "last_name": "Test", "email": "race.test@example.edu",
        "major": "Computer Science", "gpa": 3.0, "status": "Active",
    }
    barrier = threading.Barrier(8)
    statuses = []

    def create():
        barrier.wait()
        statuses.append(client.post("/api/students", json=payload).status_code)

    threads = [threading.Thread(target=create) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    try:
        # Exactly one create wins; every other is a duplicate — and
        # none of them is a 500.
        assert statuses.count(201) == 1
        assert all(s in (201, 409) for s in statuses)
    finally:
        for s in client.get("/api/students", params={"search": "race.test"}).json():
            client.delete(f"/api/students/{s['id']}")

def test_whitespace_is_trimmed_on_create_and_filter():
    # A major typed with leading/trailing spaces used to be stored
    # padded ("  Data Science  "), so the major filter — which
    # compares the exact string — could never find that student.
    payload = {
        "student_number":"  TEST060  ","first_name":"  Padded  ","last_name":"Test",
        "email":"padded.test@example.edu","major":"  Data Science  ","gpa":3.5,"status":"Active"
    }
    created = client.post("/api/students", json=payload)
    assert created.status_code == 201
    sid = created.json()["id"]
    try:
        assert created.json()["student_number"] == "TEST060"
        assert created.json()["first_name"] == "Padded"
        assert created.json()["major"] == "Data Science"
        # The filter finds it with a plain value and with a padded one.
        for value in ("data science", "  DATA SCIENCE  "):
            found = client.get("/api/students", params={"major": value}).json()
            assert any(s["student_number"] == "TEST060" for s in found)
        # An update trims too.
        updated = client.put(f"/api/students/{sid}", json={"major": "  Biology  "})
        assert updated.status_code == 200
        assert updated.json()["major"] == "Biology"
    finally:
        client.delete(f"/api/students/{sid}")

def test_duplicate_student_number_is_case_insensitive():
    # "TEST070" and "test070" are the same student number — the
    # duplicate check used to compare numbers case-sensitively, so
    # both could be created (same class as the email fix).
    payload = {
        "student_number":"TEST070","first_name":"Number","last_name":"Test",
        "email":"number.test@example.edu","major":"Computer Science","gpa":3.5,"status":"Active"
    }
    created = client.post("/api/students", json=payload)
    assert created.status_code == 201
    sid = created.json()["id"]
    try:
        twin = dict(payload, student_number="test070", email="other@example.edu")
        assert client.post("/api/students", json=twin).status_code == 409
        # Updating another student to that number (any casing) is one too.
        other = dict(payload, student_number="TEST071", email="other2@example.edu")
        other_created = client.post("/api/students", json=other)
        assert other_created.status_code == 201
        other_id = other_created.json()["id"]
        try:
            resp = client.put(f"/api/students/{other_id}",
                              json={"student_number": "test070"})
            assert resp.status_code == 409
        finally:
            client.delete(f"/api/students/{other_id}")
    finally:
        client.delete(f"/api/students/{sid}")

def test_list_pagination():
    created_ids = []
    for i, number in enumerate(("TEST010", "TEST011", "TEST012")):
        resp = client.post("/api/students", json={
            "student_number": number, "first_name": "Page",
            "last_name": f"Test{i}",
            "email": f"page.test{i}@example.edu",
            "major": "Computer Science", "gpa": 3.0, "status": "Active",
        })
        assert resp.status_code == 201
        created_ids.append(resp.json()["id"])
    try:
        # The three new students are the newest, so the first two
        # pages (limit 2) cover all three without overlap.
        page1 = client.get("/api/students", params={"limit": 2, "offset": 0}).json()
        page2 = client.get("/api/students", params={"limit": 2, "offset": 2}).json()
        assert len(page1) == 2
        ids1 = {s["id"] for s in page1}
        ids2 = {s["id"] for s in page2}
        assert not ids1 & ids2
        assert set(created_ids) <= ids1 | ids2
        # Out-of-range values are rejected.
        assert client.get("/api/students", params={"limit": 0}).status_code == 422
        assert client.get("/api/students", params={"limit": 101}).status_code == 422
        assert client.get("/api/students", params={"offset": -1}).status_code == 422
    finally:
        for sid in created_ids:
            client.delete(f"/api/students/{sid}")

def test_boolean_gpa_is_rejected():
    # JSON true/false are not numbers, but Pydantic coerces bool to
    # float (bool subclasses int), so {"gpa": true} used to be
    # accepted and stored as a 1.0 GPA — and {"gpa": false} on
    # update overwrote a real GPA with 0.0. Booleans must be
    # rejected with a 422 on both create and update.
    base = {
        "student_number": "TEST204", "first_name": "Bool",
        "last_name": "Test", "email": "bool.test@example.edu",
        "major": "Computer Science", "status": "Active",
    }
    for value in (True, False):
        resp = client.post("/api/students", json=dict(base, gpa=value))
        assert resp.status_code == 422, (value, resp.status_code, resp.text[:200])
    # Nothing was stored.
    numbers = {s["student_number"] for s in client.get("/api/students").json()}
    assert "TEST204" not in numbers
    # A plain integer GPA still works (3 -> 3.0), and a boolean
    # update is rejected without touching the stored GPA.
    created = client.post("/api/students", json=dict(base, gpa=3))
    assert created.status_code == 201
    assert created.json()["gpa"] == 3.0
    sid = created.json()["id"]
    try:
        for value in (True, False):
            resp = client.put(f"/api/students/{sid}", json={"gpa": value})
            assert resp.status_code == 422, (value, resp.status_code, resp.text[:200])
        assert client.get(f"/api/students/{sid}").json()["gpa"] == 3.0
    finally:
        client.delete(f"/api/students/{sid}")

def test_non_finite_gpa_returns_422():
    # NaN and Infinity are not valid JSON numbers, but Python's json
    # parser accepts them, so they reach validation — which correctly
    # rejects them (gpa must be <= 4.0). The 422 error payload echoes
    # the rejected value, and a NaN/Infinity in that payload cannot be
    # rendered as JSON, so the request used to answer 500 instead of
    # 422. The custom validation handler renders them as strings.
    for i, (raw, rendered) in enumerate((
        ("NaN", "nan"), ("Infinity", "inf"), ("-Infinity", "-inf"),
    )):
        body = (
            '{"student_number":"TEST2%02d","first_name":"Test","last_name":"Student",'
            '"email":"nonfinite%d@example.edu","major":"Computer Science",'
            '"gpa":%s,"status":"Active"}' % (i, i, raw)
        )
        resp = client.post(
            "/api/students", content=body,
            headers={"Content-Type": "application/json"},
        )
        assert resp.status_code == 422, (raw, resp.status_code, resp.text[:200])
        assert rendered in resp.text
    # Nothing was stored: the list must not contain the rejected rows.
    numbers = {s["student_number"] for s in client.get("/api/students").json()}
    assert not numbers & {"TEST200", "TEST201", "TEST202"}

def test_non_finite_gpa_on_update_returns_422():
    payload = {
        "student_number": "TEST203", "first_name": "Test",
        "last_name": "Student", "email": "nonfinite3@example.edu",
        "major": "Computer Science", "gpa": 3.5, "status": "Active",
    }
    created = client.post("/api/students", json=payload)
    assert created.status_code == 201
    sid = created.json()["id"]
    try:
        resp = client.put(
            f"/api/students/{sid}", content='{"gpa": NaN}',
            headers={"Content-Type": "application/json"},
        )
        assert resp.status_code == 422, (resp.status_code, resp.text[:200])
        # The stored GPA is unchanged.
        assert client.get(f"/api/students/{sid}").json()["gpa"] == 3.5
    finally:
        client.delete(f"/api/students/{sid}")
