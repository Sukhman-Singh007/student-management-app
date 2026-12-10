from contextlib import asynccontextmanager
from pathlib import Path
import math
import time

from fastapi import FastAPI, Depends, HTTPException, Request, Query
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session
from sqlalchemy import or_, func
from sqlalchemy.exc import IntegrityError

from database import Base, engine, get_db
from models import Student
from schemas import StudentCreate, StudentUpdate, StudentOut

BASE_DIR = Path(__file__).resolve().parent

@asynccontextmanager
async def lifespan(app: FastAPI):
    Base.metadata.create_all(bind=engine)
    yield

app = FastAPI(
    title="Student Management Web Application",
    description="Full-stack student records application by Sukhman Singh",
    version="1.0.0",
    lifespan=lifespan,
)

app.mount("/static", StaticFiles(directory=BASE_DIR / "static"), name="static")
templates = Jinja2Templates(directory=BASE_DIR / "templates")

def _sanitize_non_finite(value):
    # FastAPI's 422 error payload echoes the rejected input value, and a
    # NaN/Infinity in that payload cannot be rendered as JSON (Starlette
    # encodes with allow_nan=False), so a request like {"gpa": NaN} —
    # which validation correctly rejects — used to answer 500 instead
    # of 422. Render non-finite floats as their name instead.
    # The payload can also carry non-serializable values: a custom
    # validator's ValueError lands in the error's "ctx" ({"error":
    # ValueError(...)}), which json.dumps cannot render either — the
    # same 500 instead of 422. Anything that is not plain JSON data
    # is rendered as its string form.
    if isinstance(value, float) and not math.isfinite(value):
        return repr(value)
    if isinstance(value, dict):
        return {key: _sanitize_non_finite(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_sanitize_non_finite(item) for item in value]
    if isinstance(value, (str, int, bool)) or value is None:
        return value
    return str(value)

@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    return JSONResponse(status_code=422, content={"detail": _sanitize_non_finite(exc.errors())})

@app.get("/", response_class=HTMLResponse)
def dashboard(request: Request):
    return templates.TemplateResponse("index.html", {"request": request})

@app.get("/health")
def health():
    return {"status": "ok"}

@app.get("/api/students", response_model=list[StudentOut])
def list_students(
    search: str | None = Query(default=None, max_length=100),
    major: str | None = Query(default=None, max_length=100),
    status: str | None = Query(default=None, max_length=30),
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
):
    # Trim filter values the same way stored values are trimmed, or
    # a filter typed with surrounding spaces would match nothing.
    search = search.strip() if search else None
    major = major.strip() if major else None
    status = status.strip() if status else None
    query = db.query(Student)
    if search:
        # Escape LIKE wildcards in the user's text, or a search for
        # "%" would match every student and "_" any single character.
        escaped = (
            search.replace("\\", "\\\\")
            .replace("%", "\\%")
            .replace("_", "\\_")
        )
        pattern = f"%{escaped}%"
        query = query.filter(
            or_(
                Student.first_name.ilike(pattern, escape="\\"),
                Student.last_name.ilike(pattern, escape="\\"),
                Student.email.ilike(pattern, escape="\\"),
                Student.student_number.ilike(pattern, escape="\\"),
            )
        )
    if major:
        # Match case-insensitively: filtering by "computer science"
        # should find students stored as "Computer Science".
        query = query.filter(func.lower(Student.major) == major.lower())
    if status:
        query = query.filter(func.lower(Student.status) == status.lower())
    return query.order_by(Student.id.desc()).offset(offset).limit(limit).all()

@app.get("/api/students/{student_id}", response_model=StudentOut)
def get_student(student_id: int, db: Session = Depends(get_db)):
    student = db.get(Student, student_id)
    if not student:
        raise HTTPException(status_code=404, detail="Student not found")
    return student

@app.post("/api/students", response_model=StudentOut, status_code=201)
def create_student(payload: StudentCreate, db: Session = Depends(get_db)):
    # Email and student-number comparisons are case-insensitive:
    # "Alice@unt.edu" and "alice@unt.edu" are the same mailbox, and
    # "UNT10001" and "unt10001" are the same student number, so the
    # second create must be rejected instead of silently making a
    # duplicate.
    duplicate = db.query(Student).filter(
        or_(func.lower(Student.email) == payload.email.lower(),
            func.lower(Student.student_number) == payload.student_number.lower())
    ).first()
    if duplicate:
        raise HTTPException(status_code=409, detail="Email or student number already exists")
    student = Student(**payload.model_dump())
    db.add(student)
    try:
        db.commit()
        db.refresh(student)
        return student
    except IntegrityError:
        # Two creates with the same email or student number can pass
        # the duplicate check together; the database unique constraint
        # is the backstop, so a failed insert is a duplicate (409),
        # not a server error.
        db.rollback()
        raise HTTPException(status_code=409, detail="Email or student number already exists")
    except Exception:
        db.rollback()
        raise HTTPException(status_code=500, detail="Unable to save student record")

@app.put("/api/students/{student_id}", response_model=StudentOut)
def update_student(student_id: int, payload: StudentUpdate, db: Session = Depends(get_db)):
    student = db.get(Student, student_id)
    if not student:
        raise HTTPException(status_code=404, detail="Student not found")

    updates = payload.model_dump(exclude_unset=True)
    if "email" in updates or "student_number" in updates:
        email = updates.get("email", student.email)
        number = updates.get("student_number", student.student_number)
        duplicate = db.query(Student).filter(
            Student.id != student_id,
            or_(func.lower(Student.email) == email.lower(),
                func.lower(Student.student_number) == number.lower()),
        ).first()
        if duplicate:
            raise HTTPException(status_code=409, detail="Email or student number already exists")

    for key, value in updates.items():
        setattr(student, key, value)

    try:
        db.commit()
        db.refresh(student)
        return student
    except IntegrityError:
        # Same race as create: two updates racing to the same email
        # or student number — the loser hits the unique constraint
        # and is a duplicate (409), not a server error.
        db.rollback()
        raise HTTPException(status_code=409, detail="Email or student number already exists")
    except Exception:
        db.rollback()
        raise HTTPException(status_code=500, detail="Unable to update student record")

@app.delete("/api/students/{student_id}")
def delete_student(student_id: int, db: Session = Depends(get_db)):
    student = db.get(Student, student_id)
    if not student:
        raise HTTPException(status_code=404, detail="Student not found")
    try:
        db.delete(student)
        db.commit()
        return {"message": "Student deleted successfully"}
    except Exception:
        db.rollback()
        raise HTTPException(status_code=500, detail="Unable to delete student record")

@app.get("/api/stats")
def stats(db: Session = Depends(get_db)):
    total = db.query(func.count(Student.id)).scalar() or 0
    # Match case-insensitively, like the list filter: rows stored
    # with a non-canonical spelling ("active", "ACTIVE" — e.g. legacy
    # rows written before status was normalised on write) are active
    # students too, and the exact-match comparison missed them.
    active = db.query(func.count(Student.id)).filter(func.lower(Student.status) == "active").scalar() or 0
    avg_gpa = db.query(func.avg(Student.gpa)).scalar()
    # Majors are counted case-insensitively: "Computer Science" and
    # "computer science" are one major, just as the list filter
    # already treats them as one.
    majors = db.query(func.count(func.distinct(func.lower(Student.major)))).scalar() or 0
    return {
        "total_students": total,
        "active_students": active,
        "average_gpa": round(float(avg_gpa), 2) if avg_gpa is not None else 0,
        "majors": majors,
    }

@app.get("/api/majors")
def majors(db: Session = Depends(get_db)):
    # Group case-insensitively: "Computer Science" and
    # "computer science" are the same major, so list it once
    # (under its alphabetically-first stored spelling).
    rows = (
        db.query(func.min(Student.major))
        .group_by(func.lower(Student.major))
        .order_by(func.lower(Student.major))
        .all()
    )
    return [row[0] for row in rows]

@app.get("/api/benchmark")
def benchmark(db: Session = Depends(get_db)):
    start = time.perf_counter()
    count = db.query(func.count(Student.id)).scalar() or 0
    elapsed_ms = (time.perf_counter() - start) * 1000
    return {"records": count, "query_time_ms": round(elapsed_ms, 3)}
