"""Zeus mode: who may enter, classes and invitations, courses, scheduled sessions, roll calls (DFS matricule).

Who may do what (checked here, server side; the pages only hide what one cannot do):
* cohort level (can_manage): the admin, or a coach technique the admin gave the cohort to. Creates classes, adds
  and edits every course, schedules for the whole cohort or any class, calls every session.
* class manager (« Gestionnaire », can_manage_class): runs his class (students, coaches invited, sessions, roll
  calls), adds courses to the cohort's programme and edits those he added, opens a roll call now.
* coach of a class (can_teach_class): calls the sessions of his class (and those he gives), writes to it.
* reception / residence: read every cohort; the student: his cohort, his classes, his attendance.
"""
from datetime import date, datetime, timedelta, timezone
from typing import NamedTuple
from zoneinfo import ZoneInfo

import segno
from flask import url_for
from markupsafe import Markup
from sqlalchemy import or_, select
from sqlalchemy.orm import selectinload
from werkzeug.datastructures import MultiDict

from app.extensions import db
from app.models import (Cohort, Enrollment, User, ZeusAttendance, ZeusClass, ZeusClassCoach, ZeusClassMember,
                        ZeusClassRole, ZeusCourse, ZeusNotification, ZeusSession)
from app.models.user import COACH_ROLES, ROLE_ADMIN, ROLE_COACH, ROLE_RECEPTION, ROLE_RESIDENCE
from app.models.zeus import METHOD_MANUAL, METHOD_SCAN, METHOD_SELF
from app.services import attendance_service, audit_service, settings_service
from app.services.campus_service import local_datetime
from app.services.candidate_service import BusinessError, decode_matricule
from app.utils import as_utc, utcnow

DESK_ROLES = (ROLE_ADMIN, ROLE_RECEPTION, ROLE_RESIDENCE)  # every cohort, read (desk: registrations)
WEEKDAYS = ("lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche")
MAX_SESSION_HOURS = 24
MAX_REPEAT = 20  # weekly copies of a new session, at most
CALL_HOURS, DEFAULT_CALL_HOURS = (1, 2, 3, 4, 7), 2  # « Faire l'appel maintenant »: the session's length (as the SAS)
MIN_YEAR, MAX_YEAR = 2000, 2100  # dates outside: today (no overflow on prev / next)


# ---- mode and access

def enabled() -> bool:
    return settings_service.get("zeus_mode") == "1"


def set_enabled(on: bool) -> None:
    settings_service.set_many({"zeus_mode": "1" if on else ""})
    audit_service.log("zeus_mode", details={"enabled": on})
    db.session.commit()


def student_enrollment(user) -> Enrollment | None:
    """The registered (DFS matricule) enrollment of a candidate account, else None."""
    e = user.candidate.enrollment if user.is_candidate and user.candidate else None
    return e if e and e.matricule else None


def can_enter(user) -> bool:
    """Zeus users: admin, reception, residence, the coaches of a cohort or of a class (an invitation to answer
    counts), the registered students."""
    if user.role in DESK_ROLES:
        return True
    if user.role in COACH_ROLES:
        return bool(user.cohort_roles or user.zeus_class_links)
    return student_enrollment(user) is not None


def lands_in_zeus(user) -> bool:
    """At login, when the admin has switched the mode on."""
    return enabled() and can_enter(user)


def stays_in_zeus(user) -> bool:
    """One login, one interface: every Zeus user but the admin always comes back to Zeus (the admin, once at login)."""
    return user.role != ROLE_ADMIN and lands_in_zeus(user)


def cohorts_for(user) -> list[Cohort]:
    if user.role in DESK_ROLES:
        return db.session.scalars(select(Cohort).order_by(Cohort.created_at.desc())).all()
    if user.role in COACH_ROLES:  # the cohorts the admin gave him, and those of the classes he teaches in
        cohorts = [cc.cohort for cc in user.cohort_roles]
        cohorts += [link.klass.cohort for link in user.zeus_class_links if link.accepted_at]
        return list(dict.fromkeys(cohorts))
    e = student_enrollment(user)
    return [e.cohort] if e else []


def can_see(user, cohort: Cohort) -> bool:
    return cohort in cohorts_for(user)


def can_manage(user, cohort: Cohort) -> bool:
    """Cohort level (create classes, courses, any session): the admin, or a coach technique of the cohort."""
    return user.role == ROLE_ADMIN or (user.role == ROLE_COACH and any(cc.user_id == user.id for cc in cohort.coaches))


def class_link(user, klass: ZeusClass) -> ZeusClassCoach | None:
    """The user's accepted place in the class's teaching staff."""
    return next((c for c in klass.coaches if c.user_id == user.id and c.accepted_at), None)


def can_manage_class(user, klass: ZeusClass) -> bool:
    """A SAS coach's powers on the class: students, sessions, roll calls, notifications; invites coaches.
    The admin, or a manager of the class (named by the admin; the coach who created it)."""
    link = class_link(user, klass)
    return user.role == ROLE_ADMIN or bool(link and link.is_manager)


def can_teach_class(user, klass: ZeusClass) -> bool:
    """Any coach of the class (roll calls of its sessions, notifications to it), managers included."""
    return can_manage_class(user, klass) or class_link(user, klass) is not None


def can_schedule(user, cohort: Cohort, klass: ZeusClass | None = None) -> bool:
    """Programme a session: for the whole cohort (cohort level), or for a class one manages."""
    return can_manage(user, cohort) or (klass is not None and can_manage_class(user, klass))


def schedulable(user, cohort: Cohort) -> tuple[list[ZeusClass], bool]:
    """Where the user may programme sessions in the cohort: (the classes, the whole cohort too?)."""
    full = can_manage(user, cohort)
    return [k for k in classes_of(cohort) if full or can_manage_class(user, k)], full


def can_call(user, session: ZeusSession) -> bool:
    """Roll call: cohort level, the coach giving the session, or a coach of the session's class."""
    return (can_manage(user, session.course.cohort) or session.coach_id == user.id
            or (session.klass is not None and can_teach_class(user, session.klass)))


def manages_a_class(user, cohort: Cohort) -> bool:
    """The admin, or an accepted manager of one of the cohort's classes."""
    return user.role == ROLE_ADMIN or any(link.is_manager and link.accepted_at and link.klass.cohort_id == cohort.id
                                          for link in user.zeus_class_links)


def can_add_course(user, cohort: Cohort) -> bool:
    """Add a course to the cohort's programme (shared by its classes): cohort level, or a manager of one of its
    classes (he schedules his class's sessions, each of a course of the programme)."""
    return can_manage(user, cohort) or manages_a_class(user, cohort)


def can_edit_course(user, course: ZeusCourse) -> bool:
    """Cohort level: every course of the programme. A class manager: the courses he added, while he still manages
    one of the cohort's classes."""
    return can_manage(user, course.cohort) or (course.created_by == user.id and manages_a_class(user, course.cohort))


def roll_call_sessions(user, start: datetime, end: datetime) -> list[ZeusSession]:
    """The « Appels » list: a coach (technique or métier), the sessions he may call; the admin and the desk, every
    session of their cohorts."""
    sessions = sessions_for(user, start, end)
    if user.role in COACH_ROLES:
        sessions = [s for s in sessions if can_call(user, s)]
    return sessions


class CallTarget(NamedTuple):
    """Where « Faire l'appel maintenant » may open a session: the classes (and the whole cohort?) one schedules for,
    the courses to choose from, and whether a new course may be typed."""
    cohort: Cohort
    classes: list
    full: bool
    courses: list
    can_add_course: bool


def call_targets(user, klass: ZeusClass | None = None) -> list[CallTarget]:
    """The cohorts where the user may open a roll call now (he schedules there: schedulable); klass: that class
    only (its page)."""
    targets = []
    for cohort in ([klass.cohort] if klass is not None else cohorts_for(user)):
        classes, full = schedulable(user, cohort)
        if klass is not None:
            classes, full = [k for k in classes if k.id == klass.id], False
        if classes or full:
            targets.append(CallTarget(cohort, classes, full, courses_of(cohort), can_add_course(user, cohort)))
    return targets


def cohort_coaches(cohort: Cohort) -> list[User]:
    """The cohort's coaches and its classes' coaches (course / session coach choices)."""
    users = [cc.user for cc in cohort.coaches]
    users += [c.user for k in classes_of(cohort) for c in k.staff]
    return list(dict.fromkeys(users))


# ---- classes and invitations

def create_class(cohort: Cohort, name: str, user) -> ZeusClass:
    name = name.strip()[:80]
    if not name:
        raise BusinessError("Indiquez le nom de la classe.")
    if any(k.name == name for k in classes_of(cohort)):
        raise BusinessError(f"La classe « {name} » existe déjà dans cette cohorte.")
    klass = ZeusClass(cohort=cohort, name=name)
    db.session.add(klass)
    if user.role in COACH_ROLES:  # the coach who creates it manages it
        db.session.add(ZeusClassCoach(klass=klass, user=user, is_manager=True, invited_by=user.id, accepted_at=utcnow()))
    db.session.flush()
    audit_service.log("zeus_update", klass, {"class": name, "cohort": cohort.name})
    db.session.commit()
    return klass


def update_class(klass: ZeusClass, form) -> None:
    """Admin: name and description."""
    name = form.get("name", "").strip()[:80]
    if not name:
        raise BusinessError("Indiquez le nom de la classe.")
    if any(k.name == name and k.id != klass.id for k in classes_of(klass.cohort)):
        raise BusinessError(f"La classe « {name} » existe déjà dans cette cohorte.")
    audit_service.log("zeus_update", klass, {"class_renamed": [klass.name, name]})
    klass.name, klass.description = name, form.get("description", "").strip()[:255]
    db.session.commit()


def delete_class(klass: ZeusClass) -> None:
    """Admin. Its sessions go with it; refused once a roll call was taken in one of them (attendance history)."""
    sessions = db.session.scalars(select(ZeusSession).where(ZeusSession.class_id == klass.id)).all()
    if any(s.marks for s in sessions):
        raise BusinessError(f"Suppression impossible : des appels ont été faits dans les séances de « {klass.name} ». "
                            "Retirez plutôt ses étudiants.")
    audit_service.log("zeus_update", klass.cohort, {"class_deleted": klass.name, "sessions": len(sessions)})
    db.session.delete(klass)
    db.session.commit()


# ---- teaching staff of a class, and the catalogue of class roles

def class_roles() -> list[ZeusClassRole]:
    return db.session.scalars(select(ZeusClassRole).order_by(ZeusClassRole.name)).all()


def save_class_role(form, role: ZeusClassRole | None = None) -> ZeusClassRole:
    name = form.get("name", "").strip()[:80]
    if not name:
        raise BusinessError("Indiquez le nom du rôle.")
    if db.session.scalar(select(ZeusClassRole.id).where(ZeusClassRole.name == name,
                                                        ZeusClassRole.id != (role.id if role else 0))):
        raise BusinessError(f"Le rôle « {name} » existe déjà.")
    role = role or ZeusClassRole()
    role.name, role.description = name, form.get("description", "").strip()[:255]
    db.session.add(role)
    db.session.flush()
    audit_service.log("zeus_update", role, {"class_role": name})
    db.session.commit()
    return role


def delete_class_role(role: ZeusClassRole) -> None:
    """The coaches holding it keep their place in the class, without function (FK SET NULL)."""
    audit_service.log("zeus_update", details={"class_role_deleted": role.name})
    db.session.delete(role)
    db.session.commit()


def coach_choices(klass: ZeusClass) -> list[User]:
    """Active coaches (technique or métier) not yet in the class's staff or invited to it."""
    taken = {c.user_id for c in klass.coaches}
    return [u for u in db.session.scalars(select(User).where(User.role.in_(COACH_ROLES), User.active)
                                          .order_by(User.full_name)) if u.id not in taken]


def _class_role(role_id) -> ZeusClassRole | None:
    if not role_id:
        return None
    role = db.session.get(ZeusClassRole, role_id)
    if role is None:
        raise BusinessError("Rôle de classe inconnu.")
    return role


def add_coach(klass: ZeusClass, form, user) -> ZeusClassCoach:
    """Admin: added at once (no invitation), possibly as manager. A class manager: invites (he answers in Zeus),
    never as manager."""
    coach = next((u for u in coach_choices(klass) if u.id == form.get("user_id", type=int)), None)
    if coach is None:
        raise BusinessError("Choisissez un coach actif qui n'est pas encore dans la classe.")
    by_admin = user.role == ROLE_ADMIN
    link = ZeusClassCoach(klass=klass, user=coach, role=_class_role(form.get("role_id", type=int)),
                          is_manager=by_admin and form.get("is_manager") == "1", invited_by=user.id,
                          accepted_at=utcnow() if by_admin else None)
    db.session.add(link)
    audit_service.log("zeus_update", klass, {"coach_added" if by_admin else "coach_invited": coach.email,
                                             "function": link.function, "manager": link.is_manager})
    db.session.commit()
    return link


def update_coach(link: ZeusClassCoach, form, user) -> None:
    """Function (admin, or a manager for a non-manager coach); manager or not: admin only."""
    link.role = _class_role(form.get("role_id", type=int))
    if user.role == ROLE_ADMIN:
        link.is_manager = form.get("is_manager") == "1"
    audit_service.log("zeus_update", link.klass, {"coach": link.user.email, "function": link.function,
                                                  "manager": link.is_manager})
    db.session.commit()


def remove_coach(link: ZeusClassCoach) -> None:
    audit_service.log("zeus_update", link.klass, {"coach_removed": link.user.email})
    db.session.delete(link)
    db.session.commit()


def coach_invitations_for(user) -> list[ZeusClassCoach]:
    return [link for link in user.zeus_class_links if not link.accepted_at]


def answer_coach(link: ZeusClassCoach, accept: bool) -> None:
    audit_service.log("zeus_update", link.klass, {"coach_answer": "accepted" if accept else "declined",
                                                  "coach": link.user.email})
    if accept:
        link.accepted_at = utcnow()
    else:
        db.session.delete(link)
    db.session.commit()


def classes_of(cohort: Cohort) -> list[ZeusClass]:
    return db.session.scalars(select(ZeusClass).where(ZeusClass.cohort_id == cohort.id).order_by(ZeusClass.name)).all()


def invitable(klass: ZeusClass) -> list[Enrollment]:
    """Registered students of the cohort, not yet invited to / member of the class."""
    taken = {m.enrollment_id for m in klass.members}
    return sorted((e for e in klass.cohort.enrollments if e.matricule and e.id not in taken),
                  key=lambda e: e.candidate.full_name)


def invite(klass: ZeusClass, enrollment_ids: list[int], user) -> int:
    """Only ids from invitable(): a forged form cannot invite a student of another cohort."""
    chosen = [e for e in invitable(klass) if e.id in set(enrollment_ids)]
    for e in chosen:
        db.session.add(ZeusClassMember(klass=klass, enrollment=e, invited_by=user.id))
    audit_service.log("zeus_update", klass, {"invited": [e.matricule for e in chosen]})
    db.session.commit()
    return len(chosen)


def invitations_for(enrollment: Enrollment) -> list[ZeusClassMember]:
    return db.session.scalars(select(ZeusClassMember).where(ZeusClassMember.enrollment_id == enrollment.id,
                                                            ZeusClassMember.joined_at.is_(None))).all()


def classes_for_student(enrollment: Enrollment) -> list[ZeusClass]:
    return [m.klass for m in db.session.scalars(select(ZeusClassMember).where(
        ZeusClassMember.enrollment_id == enrollment.id, ZeusClassMember.joined_at.is_not(None)))]


def answer(member: ZeusClassMember, accept: bool) -> None:
    audit_service.log("zeus_update", member.klass, {"answer": "accepted" if accept else "declined",
                                                    "student": member.enrollment.matricule})
    if accept:
        member.joined_at = utcnow()
    else:
        db.session.delete(member)
    db.session.commit()


def remove_member(member: ZeusClassMember) -> None:
    audit_service.log("zeus_update", member.klass, {"removed": member.enrollment.matricule})
    db.session.delete(member)
    db.session.commit()


# ---- courses and sessions (calendar)

def _coach_id(cohort: Cohort, form) -> int | None:
    coach_id = form.get("coach_id", type=int)
    if coach_id and coach_id not in {u.id for u in cohort_coaches(cohort)}:
        raise BusinessError("Choisissez un coach de la cohorte.")
    return coach_id


def _course(cohort: Cohort, form, course: ZeusCourse | None = None, user=None) -> ZeusCourse:
    """A course checked and flushed, not committed (a new one may come with the sessions using it). user: who
    adds it (its owner: a class manager edits the courses he added)."""
    name = form.get("name", "").strip()[:150]
    if not name:
        raise BusinessError("Indiquez le nom du cours.")
    if db.session.scalar(select(ZeusCourse.id).where(ZeusCourse.cohort_id == cohort.id, ZeusCourse.name == name,
                                                     ZeusCourse.id != (course.id if course else 0))):
        raise BusinessError(f"Le cours « {name} » existe déjà dans cette cohorte.")
    course = course or ZeusCourse(cohort=cohort, created_by=user.id if user else None)
    course.name, course.description = name, form.get("description", "").strip()[:255]
    course.hours = max(0, min(form.get("hours", 0, type=int) or 0, 2000))
    course.coach_id = _coach_id(cohort, form)
    db.session.add(course)
    db.session.flush()
    audit_service.log("zeus_update", course, {"course": name, "hours": course.hours})
    return course


def save_course(cohort: Cohort, form, course: ZeusCourse | None = None, user=None) -> ZeusCourse:
    course = _course(cohort, form, course, user)
    db.session.commit()
    return course


def _form_course(cohort: Cohort, form, user) -> ZeusCourse:
    """The course of a new session: chosen in the programme, or typed in « nouveau cours » (the programme's course
    of that name, else added to it, if the user may: can_add_course)."""
    name = (form.get("new_course") or "").strip()[:150]
    courses = courses_of(cohort)
    if not name:
        course = next((c for c in courses if c.id == form.get("course_id", type=int)), None)
        if course is None:
            raise BusinessError("Choisissez un cours de la cohorte.")
        return course
    same = next((c for c in courses if c.name.casefold() == name.casefold()), None)
    if same is not None:
        return same
    if not can_add_course(user, cohort):
        raise BusinessError("Seuls l'administrateur, les coachs de la cohorte et les gestionnaires de ses classes "
                            "ajoutent des cours au programme.")
    return _course(cohort, MultiDict({"name": name}), user=user)


def courses_of(cohort: Cohort) -> list[ZeusCourse]:
    return db.session.scalars(select(ZeusCourse).where(ZeusCourse.cohort_id == cohort.id)
                              .order_by(ZeusCourse.name)).all()


def school_tz() -> ZoneInfo:
    return ZoneInfo(settings_service.get("timezone") or "UTC")


def form_class(cohort: Cohort, form) -> ZeusClass | None:
    """The class chosen in a session form, among the cohort's (None: whole cohort, or an unknown id)."""
    raw = (form.get("class_id") or "").strip()
    return next((k for k in classes_of(cohort) if str(k.id) == raw), None) if raw else None


def _session_fields(cohort: Cohort, form, course: ZeusCourse | None = None) -> dict:
    """The fields of a session form, checked (create and edit share them). Times in UTC. course: already resolved
    (a new session: _form_course)."""
    course = course or next((c for c in courses_of(cohort) if c.id == form.get("course_id", type=int)), None)
    if course is None:
        raise BusinessError("Choisissez un cours de la cohorte.")
    klass = form_class(cohort, form)
    if klass is None and (form.get("class_id") or "").strip():
        raise BusinessError("Choisissez une classe de la cohorte.")
    starts, ends = local_datetime(form.get("starts_at", "")), local_datetime(form.get("ends_at", ""))
    if not starts or not ends or ends <= starts:
        raise BusinessError("Indiquez le début et la fin de la séance (la fin après le début).")
    if ends - starts > timedelta(hours=MAX_SESSION_HOURS):
        raise BusinessError(f"Une séance dure au plus {MAX_SESSION_HOURS} heures.")
    coach_id = _coach_id(cohort, form) or course.coach_id
    return {"course": course, "klass": klass, "starts": starts, "ends": ends,
            "room": form.get("room", "").strip()[:100], "coach": db.session.get(User, coach_id) if coach_id else None}


def slot_label(starts: datetime, ends: datetime, weekday: bool = True) -> str:
    """« mardi 24/11/2026, 08:00–12:00 » in the school's time zone."""
    tz = school_tz()
    s, e = as_utc(starts).astimezone(tz), as_utc(ends).astimezone(tz)
    end = e.strftime("%H:%M") if e.date() == s.date() else e.strftime("%d/%m %H:%M")
    return (f"{WEEKDAYS[s.weekday()]} " if weekday else "") + f"{s:%d/%m/%Y}, {s:%H:%M}–{end}"


def session_conflicts(user, slots: list[tuple[datetime, datetime]], cohort: Cohort, klass: ZeusClass | None,
                      coach: User | None, room: str, exclude_id: int | None = None) -> list[str]:
    """Sessions overlapping one of the slots (back-to-back is fine) with the same students (same class, or either
    for the whole cohort), the same coach or the same room (any cohort). A session of a cohort the user cannot see
    is never named."""
    if not slots:
        return []
    lo, hi = min(s for s, _ in slots), max(e for _, e in slots)
    rows = db.session.scalars(select(ZeusSession).where(
        ZeusSession.starts_at < hi.astimezone(timezone.utc), ZeusSession.ends_at > lo.astimezone(timezone.utc))
        .options(selectinload(ZeusSession.course), selectinload(ZeusSession.klass), selectinload(ZeusSession.coach))
        .order_by(ZeusSession.starts_at)).all()
    room_key = (room or "").strip().casefold()
    visible = {c.id for c in cohorts_for(user)}
    found = []
    for other in rows:
        start, end = as_utc(other.starts_at), as_utc(other.ends_at)
        if other.id == exclude_id or not any(start < b and end > a for a, b in slots):
            continue
        reasons = []
        if other.course.cohort_id == cohort.id and (klass is None or other.class_id in (None, klass.id)):
            reasons.append("mêmes étudiants")
        if coach is not None and other.coach_id == coach.id:
            reasons.append(f"même coach ({coach.display_name})")
        if room_key and (other.room or "").strip().casefold() == room_key:
            reasons.append(f"même salle ({other.room.strip()})")
        if reasons:
            what = (f"{other.course.name} ({'classe ' + other.klass.name if other.klass else 'toute la cohorte'})"
                    if other.course.cohort_id in visible else "Une séance d'une autre cohorte")
            found.append(f"{what}, {slot_label(start, end)} : {', '.join(reasons)}.")
    return found


def _describe(starts, ends, klass, room, coach) -> str:
    parts = [slot_label(starts, ends), f"classe {klass.name}" if klass else "toute la cohorte"]
    parts += [f"salle {room}"] if room else []
    parts += [coach.display_name] if coach else []
    return " · ".join(parts)


def _notify(session: ZeusSession, kind: str, user, before: str | None = None, series: list | None = None,
            klass: ZeusClass | None | bool = False) -> ZeusNotification:
    """In-app notification of a schedule change to the session's class (or whole cohort); klass: another audience
    (the former class of a moved session). Scheduling rights cover writing to that audience."""
    title = {"created": "Séance programmée", "updated": "Séance modifiée", "deleted": "Séance annulée"}[kind]
    audience = session.klass if klass is False else klass
    now = _describe(session.starts_at, session.ends_at, session.klass, session.room, session.coach)
    if series and len(series) > 1:
        tz = school_tz()
        first, last = (as_utc(s.starts_at).astimezone(tz) for s in (series[0], series[-1]))
        end = as_utc(series[0].ends_at).astimezone(tz)
        lines = [f"Chaque {WEEKDAYS[first.weekday()]}, {first:%H:%M}–{end:%H:%M}, du {first:%d/%m} au "
                 f"{last:%d/%m/%Y} ({len(series)} séances)."]
        lines += [f"Classe {session.klass.name}" if session.klass else "Toute la cohorte"]
        lines += [f"Salle {session.room}"] if session.room else []
        lines += [f"Coach : {session.coach.display_name}"] if session.coach else []
    elif kind == "updated":
        lines = [f"Avant : {before}", f"Maintenant : {now}"]
    else:
        lines = [now]
    n = ZeusNotification(cohort=session.course.cohort, klass=audience, title=f"{title} : {session.course.name}"[:150],
                         body="\n".join(lines), created_by=user.id)
    db.session.add(n)
    db.session.flush()
    audit_service.log("zeus_update", n, {"notification": n.title, "to": n.target_label})
    return n


def create_sessions(cohort: Cohort, form, user, notify: bool = False,
                    force: bool = False) -> tuple[list[ZeusSession], list[str]]:
    """A session, and `repeat` weekly copies (same local time, DST-safe), of a course of the programme or of a new
    one (new_course). Overlaps with other sessions: nothing is saved unless forced (not even the new course);
    returns (the sessions saved, the conflicts)."""
    f = _session_fields(cohort, form, _form_course(cohort, form, user))
    repeat = max(0, min(form.get("repeat", 0, type=int) or 0, MAX_REPEAT))
    tz = school_tz()
    local_start, local_end = f["starts"].astimezone(tz), f["ends"].astimezone(tz)
    slots = [((local_start + timedelta(weeks=n)).astimezone(timezone.utc),
              (local_end + timedelta(weeks=n)).astimezone(timezone.utc)) for n in range(repeat + 1)]
    conflicts = session_conflicts(user, slots, cohort, f["klass"], f["coach"], f["room"])
    if conflicts and not force:
        db.session.rollback()
        return [], conflicts
    sessions = [ZeusSession(course=f["course"], klass=f["klass"], starts_at=a, ends_at=b, room=f["room"],
                            coach=f["coach"], created_by=user.id) for a, b in slots]
    db.session.add_all(sessions)
    db.session.flush()
    for s in sessions:
        details = {"course": f["course"].name, "starts_at": s.starts_at.isoformat()}
        if conflicts:
            details["forced"] = conflicts[:5]
        audit_service.log("zeus_update", s, details)
    if notify:
        _notify(sessions[0], "created", user, series=sessions)
    db.session.commit()
    return sessions, conflicts


def start_call(cohort: Cohort, klass: ZeusClass | None, form, user) -> tuple[ZeusSession, bool, list[str]]:
    """« Faire l'appel maintenant » (the caller schedules for the class: can_schedule). The session running now for
    the class (or the whole cohort) that he may call, else a new one from now for `hours` hours, of a course of the
    programme or a new one. Overlaps never block it: they are returned, and audit logged as forced.
    Returns (the session, created, the conflicts)."""
    now = utcnow()
    running = db.session.scalars(select(ZeusSession).join(ZeusCourse).where(
        ZeusCourse.cohort_id == cohort.id, ZeusSession.starts_at <= now, ZeusSession.ends_at > now,
        or_(ZeusSession.class_id.is_(None), ZeusSession.class_id == (klass.id if klass else None)))
        .order_by(ZeusSession.starts_at)).all()
    running.sort(key=lambda s: s.class_id is None)  # the class's own session first
    for s in running:
        if can_call(user, s):
            return s, False, []
    hours = form.get("hours", type=int)
    hours = hours if hours in CALL_HOURS else DEFAULT_CALL_HOURS
    start = datetime.now(school_tz()).replace(second=0, microsecond=0)
    data = MultiDict({
        "course_id": form.get("course_id", ""), "new_course": form.get("new_course", ""),
        "class_id": str(klass.id) if klass else "", "room": form.get("room", ""),
        "starts_at": start.strftime("%Y-%m-%dT%H:%M"),
        "ends_at": (start + timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M"),
        "coach_id": str(user.id) if user in cohort_coaches(cohort) else ""})
    sessions, conflicts = create_sessions(cohort, data, user, force=True)
    return sessions[0], True, conflicts


def update_session(session: ZeusSession, form, user, notify: bool = False, force: bool = False) -> list[str]:
    """Course, class, times, coach, room. The class stays once a roll call was taken. Overlaps: nothing is saved
    unless forced. A class change notifies the former audience too."""
    cohort = session.course.cohort
    f = _session_fields(cohort, form)
    if session.marks and f["klass"] != session.klass:
        raise BusinessError("Un appel a déjà été fait : la séance ne peut plus changer de classe.")
    conflicts = session_conflicts(user, [(f["starts"], f["ends"])], cohort, f["klass"], f["coach"], f["room"],
                                  exclude_id=session.id)
    if conflicts and not force:
        return conflicts
    before = _describe(session.starts_at, session.ends_at, session.klass, session.room, session.coach)
    old_klass = session.klass
    session.course, session.klass, session.coach = f["course"], f["klass"], f["coach"]
    session.starts_at, session.ends_at, session.room = f["starts"], f["ends"], f["room"]
    after = _describe(session.starts_at, session.ends_at, session.klass, session.room, session.coach)
    details = {"course": session.course.name, "before": before, "after": after}
    if conflicts:
        details["forced"] = conflicts[:5]
    audit_service.log("zeus_update", session, details)
    if notify and before != after:
        _notify(session, "updated", user, before=before)
        if old_klass != session.klass:
            _notify(session, "updated", user, before=before, klass=old_klass)
    db.session.commit()
    return conflicts


def delete_session(session: ZeusSession, user, notify: bool = False) -> None:
    if notify:  # before the delete: the notification names the course and the class
        _notify(session, "deleted", user)
    audit_service.log("zeus_update", session.course, {"session_deleted": as_utc(session.starts_at).isoformat()})
    db.session.delete(session)
    db.session.commit()


def week_overview(user, week: datetime) -> dict:
    """The Zeus home's sessions of the week: today's first, the rest of the week, then the past ones; with the
    sessions of today the user may call (a "Faire l'appel" shortcut)."""
    tz = week.tzinfo
    today = datetime.now(tz).date()
    sessions = sessions_for(user, week, week + timedelta(days=7))
    day = {s.id: as_utc(s.starts_at).astimezone(tz).date() for s in sessions}
    todays = [s for s in sessions if day[s.id] == today]
    return {"today": todays, "later": [s for s in sessions if day[s.id] > today],
            "past": [s for s in sessions if day[s.id] < today],
            "callable": {s.id for s in todays if can_call(user, s)}}


def parse_day(value: str | None, default: date) -> date:
    """A YYYY-MM-DD date of the URL; the default when missing, invalid or out of 2000-2100."""
    try:
        day = date.fromisoformat((value or "")[:10])
    except ValueError:
        return default
    return day if MIN_YEAR <= day.year <= MAX_YEAR else default


def week_start(value: str | None) -> datetime:
    """Monday 00:00 (school time zone) of the week of `value` (YYYY-MM-DD), this week by default."""
    tz = school_tz()
    day = parse_day(value, datetime.now(tz).date())
    day -= timedelta(days=day.weekday())
    return datetime(day.year, day.month, day.day, tzinfo=tz)


def sessions_for(user, start: datetime, end: datetime, cohort: Cohort | None = None, klass: ZeusClass | None = None,
                 coach_id: int | None = None, overlap: bool = False,
                 cohorts: list[Cohort] | None = None) -> list[ZeusSession]:
    """The sessions starting in [start, end) the user may see (overlap: the sessions crossing it): his cohorts; a
    student, those of his classes or the cohort. klass: that class's sessions and its cohort's whole-cohort ones;
    coach_id: the sessions he gives. cohorts: cohorts_for(user), when the caller already has it."""
    cohorts = [c for c in (cohorts_for(user) if cohorts is None else cohorts) if cohort is None or c.id == cohort.id]
    if not cohorts:
        return []
    start, end = start.astimezone(timezone.utc), end.astimezone(timezone.utc)
    stmt = select(ZeusSession).join(ZeusCourse).where(ZeusCourse.cohort_id.in_([c.id for c in cohorts]))
    if overlap:
        stmt = stmt.where(ZeusSession.starts_at < end, ZeusSession.ends_at > start)
    else:
        stmt = stmt.where(ZeusSession.starts_at >= start, ZeusSession.starts_at < end)
    if klass is not None:
        stmt = stmt.where(ZeusCourse.cohort_id == klass.cohort_id,
                          or_(ZeusSession.class_id == klass.id, ZeusSession.class_id.is_(None)))
    if coach_id:
        stmt = stmt.where(ZeusSession.coach_id == coach_id)
    rows = db.session.scalars(stmt.options(
        selectinload(ZeusSession.course).selectinload(ZeusCourse.cohort), selectinload(ZeusSession.klass),
        selectinload(ZeusSession.coach)).order_by(ZeusSession.starts_at, ZeusSession.id)).all()
    e = student_enrollment(user)
    if e:
        mine = {k.id for k in classes_for_student(e)}
        rows = [s for s in rows if s.class_id is None or s.class_id in mine]
    return rows


# ---- notifications

def can_notify(user, cohort: Cohort) -> bool:
    """Admin, reception, or a coach (technique or métier) the admin gave access to the cohort."""
    return user.role in (ROLE_ADMIN, ROLE_RECEPTION) or any(cc.user_id == user.id for cc in cohort.coaches)


def notification_targets(user) -> list[tuple[Cohort, list[ZeusClass], bool]]:
    """(cohort, classes he may write to, whole cohort and its students too?) for the send form."""
    targets = []
    for cohort in cohorts_for(user):
        full = can_notify(user, cohort)
        classes = [k for k in classes_of(cohort) if full or can_teach_class(user, k)]
        if full or classes:
            targets.append((cohort, classes, full))
    return targets


def send_notification(cohort: Cohort, target: str, form, user) -> ZeusNotification:
    """target: "cohort", "class:<id>" (a class of the cohort) or "student:<id>" (a registered student of it)."""
    title = form.get("title", "").strip()[:150]
    if not title:
        raise BusinessError("Le titre est obligatoire.")
    kind, _, target_id = target.partition(":")
    n = ZeusNotification(cohort=cohort, title=title, body=form.get("body", "").strip()[:5000], created_by=user.id)
    if kind == "class":
        n.klass = next((k for k in classes_of(cohort) if str(k.id) == target_id), None)
        if n.klass is None:
            raise BusinessError("Choisissez une classe de la cohorte.")
    elif kind == "student":
        n.enrollment = next((e for e in cohort.enrollments if e.matricule and str(e.id) == target_id), None)
        if n.enrollment is None:
            raise BusinessError("Choisissez un étudiant inscrit de la cohorte.")
    if not (can_notify(user, cohort) or (n.klass is not None and can_teach_class(user, n.klass))):
        raise BusinessError("Vous ne pouvez écrire qu'aux classes dont vous êtes coach.")
    db.session.add(n)
    db.session.flush()
    audit_service.log("zeus_update", n, {"notification": title, "to": n.target_label})
    db.session.commit()
    return n


def notifications_for(user, limit: int | None = None) -> list[ZeusNotification]:
    """Student: his cohort's, his classes' and his own. Staff: everything sent in their cohorts."""
    cohorts = cohorts_for(user)
    if not cohorts:
        return []
    stmt = select(ZeusNotification).where(ZeusNotification.cohort_id.in_([c.id for c in cohorts]))
    e = student_enrollment(user)
    if e:
        stmt = stmt.where(or_(
            ZeusNotification.enrollment_id == e.id,
            ZeusNotification.enrollment_id.is_(None) & (ZeusNotification.class_id.is_(None) | ZeusNotification.class_id
                                                        .in_([k.id for k in classes_for_student(e)]))))
    stmt = stmt.order_by(ZeusNotification.created_at.desc(), ZeusNotification.id.desc())
    return db.session.scalars(stmt.limit(limit) if limit else stmt).all()


def delete_notification(n: ZeusNotification) -> None:
    audit_service.log("zeus_update", n.cohort, {"notification_deleted": n.title})
    db.session.delete(n)
    db.session.commit()


# ---- roll calls

def save_roll_call(session: ZeusSession, present_ids: set[int], user) -> int:
    """Manual roll call: ticked = present, unticked = absent (its mark is removed). Returns the present count."""
    expected = {e.id: e for e in session.expected}
    marks = {m.enrollment_id: m for m in session.marks}
    for eid, mark in marks.items():
        if eid in expected and eid not in present_ids:
            db.session.delete(mark)
    for eid in present_ids & expected.keys() - marks.keys():
        db.session.add(ZeusAttendance(session=session, enrollment=expected[eid], method=METHOD_MANUAL,
                                      marked_by=user.id))
    present = len(present_ids & expected.keys())
    audit_service.log("zeus_attendance", session, {"present": present, "expected": len(expected)})
    db.session.commit()
    return present


def scan(session: ZeusSession, token: str, user) -> tuple[Enrollment, bool]:
    """The student's DFS QR code (Zeus space) scanned by the coach: (enrollment, newly marked)."""
    matricule = decode_matricule(token)
    e = next((e for e in session.expected if e.matricule == matricule), None)
    if e is None:
        raise BusinessError(f"{matricule} : étudiant non attendu à cette séance (autre classe ou cohorte).")
    if any(m.enrollment_id == e.id for m in session.marks):
        return e, False
    db.session.add(ZeusAttendance(session=session, enrollment=e, method=METHOD_SCAN, marked_by=user.id))
    audit_service.log("zeus_attendance", session, {"scanned": matricule})
    db.session.commit()
    return e, True


def call_qr(session: ZeusSession) -> Markup:
    """Roll call launched by the coach: the rotating QR code (1 min) the students scan from their Zeus space."""
    url = url_for("zeus.roll_calls", code=attendance_service.current_code(session, "zeus"), _external=True)
    return Markup(segno.make(url, error="m").svg_inline(border=4, dark="#000", light="#fff", omitsize=True))


def self_mark(enrollment: Enrollment, code: str, user) -> tuple[ZeusSession, bool]:
    """The student scanned the coach's QR code: marked present under his DFS matricule (enrollment)."""
    # ponytail: no open / closed state, the code expires after 2 minutes: only those in the room can scan it.
    s = db.session.get(ZeusSession, attendance_service.session_id_from_code(code, "zeus"))
    if s is None:
        raise BusinessError("Cette séance n'existe plus.")
    if enrollment not in s.expected:
        raise BusinessError(f"{enrollment.matricule} : vous n'êtes pas attendu(e) à cette séance.")
    if any(m.enrollment_id == enrollment.id for m in s.marks):
        return s, False
    db.session.add(ZeusAttendance(session=s, enrollment=enrollment, method=METHOD_SELF, marked_by=user.id))
    audit_service.log("zeus_attendance", s, {"self": enrollment.matricule})
    db.session.commit()
    return s, True


AttendanceRows = list[tuple[ZeusSession, ZeusAttendance | None]]


def attendance_by_enrollment(enrollments: list[Enrollment]) -> dict[int, AttendanceRows]:
    """Each student's past sessions counted for his presence, most recent first, with his mark (None: absent): the
    whole-cohort sessions and those of the classes he joined. A mark always counts; without one, a session counts
    once it ended after he joined (the class, or the cohort for a whole-cohort session): no absence before joining.
    Whoever looks (the student, his coaches) gets the same rows. Three queries for any number of students."""
    if not enrollments:
        return {}
    ids = [e.id for e in enrollments]
    joined: dict[int, dict[int, datetime]] = {}
    for m in db.session.scalars(select(ZeusClassMember).where(ZeusClassMember.enrollment_id.in_(ids),
                                                              ZeusClassMember.joined_at.is_not(None))):
        joined.setdefault(m.enrollment_id, {})[m.class_id] = as_utc(m.joined_at)
    sessions = db.session.scalars(select(ZeusSession).join(ZeusCourse).where(
        ZeusCourse.cohort_id.in_({e.cohort_id for e in enrollments}), ZeusSession.ends_at <= utcnow(),
        or_(ZeusSession.class_id.is_(None), ZeusSession.class_id.in_({k for c in joined.values() for k in c})))
        .options(selectinload(ZeusSession.course), selectinload(ZeusSession.klass), selectinload(ZeusSession.coach))
        .order_by(ZeusSession.starts_at.desc(), ZeusSession.id.desc())).all()
    marks = {(m.enrollment_id, m.session_id): m for m in db.session.scalars(select(ZeusAttendance).where(
        ZeusAttendance.enrollment_id.in_(ids)))}
    result = {}
    for e in enrollments:
        classes, registered, rows = joined.get(e.id, {}), as_utc(e.validated_at), []
        for s in sessions:
            if s.course.cohort_id != e.cohort_id or (s.class_id is not None and s.class_id not in classes):
                continue
            mark, since = marks.get((e.id, s.id)), classes[s.class_id] if s.class_id else registered
            if mark or since is None or as_utc(s.ends_at) > since:
                rows.append((s, mark))
        result[e.id] = rows
    return result


def attendance_rows(enrollment: Enrollment) -> AttendanceRows:
    """One student's attendance_by_enrollment: his profile, « Mes présences »."""
    return attendance_by_enrollment([enrollment])[enrollment.id]


def student_attendance(enrollment: Enrollment) -> list[tuple[ZeusSession, bool]]:
    """« Mes présences »: attendance_rows, present / absent."""
    return [(s, mark is not None) for s, mark in attendance_rows(enrollment)]
