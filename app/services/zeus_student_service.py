"""Zeus student profile, for the teaching staff: presence, activity, path before the cohort (recruitment, SAS), the
staff's private notes; and the class page's follow-up (figures, presence column, CSV roster).

Who sees what (checked here, server side; the pages only hide what one cannot do):
* the profile (can_view_student): admin, reception, residence; a coach of the student's cohort (CohortCoach); a coach
  of one of the student's classes (joined or invited). Never the student (he has « Mes présences »).
* the notes (can_note): the same people but reception and residence. Never shown to the student. Edited by their
  author, deleted by their author or the admin; audit logged without the text.
* a class's follow-up (can_follow_class: presence column, links to the profiles, CSV export): admin, reception,
  residence, the cohort's coaches, the class's coaches.
Presence follows zeus_service.attendance_rows (the student's « Mes présences » shows the same figures)."""
from datetime import date, datetime, timedelta
from typing import NamedTuple

from sqlalchemy import func, or_, select
from sqlalchemy.orm import selectinload

from app.extensions import db
from app.models import (AuditLog, Enrollment, JuryCandidate, User, ZeusClass, ZeusClassMember, ZeusConversation,
                        ZeusCourse, ZeusNotification, ZeusSession, ZeusStudentNote)
from app.models.defense import DECISIONS
from app.models.user import ROLE_ADMIN, ROLE_RECEPTION, ROLE_RESIDENCE
from app.models.zeus import METHOD_MANUAL, METHOD_SCAN, METHOD_SELF
from app.services import attendance_service, audit_service, zeus_birthday_service, zeus_message_service, zeus_service
from app.services.candidate_service import BusinessError
from app.utils import as_utc, neutralize_formula, utcnow

NOTE_MAX_LENGTH = 2000
NOTE_BLIND_ROLES = (ROLE_RECEPTION, ROLE_RESIDENCE)  # open the profile, never the notes
ACTIVITY_LIMIT = 100
LOGIN_DAYS = 30        # « Connexions (30 jours) »
UPCOMING_DAYS, UPCOMING_MAX = 60, 5  # the class page's « Prochaines séances »
GOOD_RATE, FAIR_RATE = 80, 60        # presence badges: success from 80 %, warning from 60 %, danger below
ACTIVITY_KINDS = {"class": "Classes", "present": "Présences", "absent": "Absences", "notification": "Notifications",
                  "account": "Compte", "note": "Notes"}
MARK_LABELS = {METHOD_SCAN: "QR code de l'étudiant scanné par le coach", METHOD_SELF: "QR code de l'appel scanné",
               METHOD_MANUAL: "coché à l'appel"}
# The student's own account actions shown in his activity. Never zeus_message_sent: it would tell a coach about the
# student's private conversations with the other coaches. Logins are counted in the header instead.
ACCOUNT_ACTIONS = {"password_change": "Mot de passe changé", "profile_update": "Profil mis à jour",
                   "password_reset_request": "Demande de réinitialisation du mot de passe"}
CSV_COLUMNS = ["Matricule DFS", "Nom et prénoms", "Genre", "Email", "Téléphone", "Statut", "Membre depuis",
               "Séances passées", "Présences", "Absences", "Taux de présence (%)"]


# ---- access

def _cohort_coach(user, cohort) -> bool:
    """A coach the admin gave the whole cohort to (CohortCoach, coach technique or métier)."""
    return any(cc.user_id == user.id for cc in cohort.coaches)


def can_follow_class(user, klass: ZeusClass) -> bool:
    return (user.role in zeus_service.DESK_ROLES or _cohort_coach(user, klass.cohort)
            or zeus_service.can_teach_class(user, klass))


def can_note_class(user, klass: ZeusClass) -> bool:
    """Reads the notes of the class's students (their count on the class page)."""
    return user.role not in NOTE_BLIND_ROLES and can_follow_class(user, klass)


def memberships(enrollment: Enrollment) -> list[ZeusClassMember]:
    """The student's classes, joined or invited, in the order he was invited."""
    return db.session.scalars(select(ZeusClassMember).where(ZeusClassMember.enrollment_id == enrollment.id)
                              .options(selectinload(ZeusClassMember.klass)).order_by(ZeusClassMember.id)).all()


def can_view_student(user, enrollment: Enrollment) -> bool:
    if not enrollment.matricule:
        return False
    if user.role in zeus_service.DESK_ROLES or _cohort_coach(user, enrollment.cohort):
        return True
    return any(zeus_service.can_teach_class(user, m.klass) for m in memberships(enrollment))


def can_note(user, enrollment: Enrollment) -> bool:
    return user.role not in NOTE_BLIND_ROLES and can_view_student(user, enrollment)


def can_edit_note(user, note: ZeusStudentNote) -> bool:
    """Its author, while he still follows the student."""
    return note.author_id == user.id and can_note(user, note.enrollment)


def can_delete_note(user, note: ZeusStudentNote) -> bool:
    return user.role == ROLE_ADMIN or can_edit_note(user, note)


# ---- presence

class Presence(NamedTuple):
    counted: int           # past sessions counted (zeus_service.attendance_rows)
    present: int
    hours: float           # their hours
    hours_present: float

    @property
    def absent(self) -> int:
        return self.counted - self.present

    @property
    def hours_absent(self) -> float:
        return round(self.hours - self.hours_present, 2)

    @property
    def rate(self) -> int | None:
        """Percentage of the sessions counted where he was present; None before any."""
        return round(100 * self.present / self.counted) if self.counted else None

    @property
    def badge(self) -> str:
        """status-* class of the rate."""
        if self.rate is None:
            return "info"
        return "success" if self.rate >= GOOD_RATE else "warning" if self.rate >= FAIR_RATE else "danger"


def presence(rows: list) -> Presence:
    """rows: zeus_service.attendance_rows (session, mark or None)."""
    return Presence(len(rows), sum(1 for _, m in rows if m), round(sum(s.hours for s, _ in rows), 2),
                    round(sum(s.hours for s, m in rows if m), 2))


def by_course(rows: list) -> list[tuple[ZeusCourse, Presence]]:
    groups: dict = {}
    for s, mark in rows:
        groups.setdefault(s.course, []).append((s, mark))
    return sorted(((course, presence(r)) for course, r in groups.items()), key=lambda x: x[0].name.casefold())


def presence_summary(klass: ZeusClass) -> dict[int, Presence]:
    """Every member's (joined or invited) presence, by enrollment id: on his whole timetable (all his classes and the
    cohort), as on his profile."""
    rows = zeus_service.attendance_by_enrollment([m.enrollment for m in klass.members])
    return {eid: presence(r) for eid, r in rows.items()}


# ---- activity

class Event(NamedTuple):
    when: datetime
    kind: str            # ACTIVITY_KINDS
    icon: str            # Bootstrap icon
    text: str
    detail: str = ""
    link: tuple | None = None   # (endpoint, url_for arguments), or ("#notes", None): the page's notes tab


def _session_detail(s: ZeusSession) -> str:
    where = f"classe {s.klass.name}" if s.klass else "toute la cohorte"
    return f"{zeus_service.slot_label(s.starts_at, s.ends_at)} · {where}"


def activity(enrollment: Enrollment, viewer, rows: list, members: list, notes: list) -> tuple[list[Event], int]:
    """The student's activity, most recent first: registration, classes, presence and absences, the notifications
    sent to him alone, his account actions (ACCOUNT_ACTIONS) and, for whoever reads them, the staff's notes.
    Returns (the ACTIVITY_LIMIT most recent, how many there are)."""
    events = []
    if enrollment.validated_at:
        events.append(Event(enrollment.validated_at, "class", "person-vcard",
                            f"Inscrit(e) dans la cohorte {enrollment.cohort.name}",
                            f"Matricule DFS {enrollment.matricule}"))
    for m in members:
        link = ("zeus.klass", {"class_id": m.class_id})
        events.append(Event(m.invited_at, "class", "envelope-paper", f"Invité(e) dans la classe {m.klass.name}",
                            link=link))
        if m.joined_at:
            events.append(Event(m.joined_at, "class", "people", f"A rejoint la classe {m.klass.name}", link=link))
    for s, mark in rows:
        link = ("zeus.session", {"session_id": s.id})
        if mark:  # dated by the session, not by the roll call (which may be taken later)
            events.append(Event(s.starts_at, "present", "person-check", f"Présent(e) : {s.course.name}",
                                f"{_session_detail(s)} · {MARK_LABELS.get(mark.method, mark.method)}", link))
        else:
            events.append(Event(s.starts_at, "absent", "person-x", f"Absent(e) : {s.course.name}",
                                _session_detail(s), link))
    for n in db.session.scalars(select(ZeusNotification).where(ZeusNotification.enrollment_id == enrollment.id)
                                .options(selectinload(ZeusNotification.author))):
        events.append(Event(n.created_at, "notification", "bell", f"Notification reçue : {n.title}",
                            f"de {n.author.display_name}" if n.author else ""))
    account = enrollment.candidate.account
    if account is not None:
        for a in db.session.scalars(select(AuditLog).where(AuditLog.user_id == account.id,
                                                           AuditLog.action.in_(list(ACCOUNT_ACTIONS)))):
            events.append(Event(a.created_at, "account", "person-gear", ACCOUNT_ACTIONS[a.action]))
    for note in notes:
        events.append(Event(note.created_at, "note", "journal-text",
                            f"Note de {note.author.display_name if note.author else 'un ancien membre du staff'}",
                            link=("#notes", None)))
    events.sort(key=lambda ev: as_utc(ev.when), reverse=True)
    return events[:ACTIVITY_LIMIT], len(events)


def logins(enrollment: Enrollment) -> int:
    """The student's logins in the last LOGIN_DAYS days."""
    account = enrollment.candidate.account
    if account is None:
        return 0
    return db.session.scalar(select(func.count(AuditLog.id)).where(
        AuditLog.user_id == account.id, AuditLog.action == "login",
        AuditLog.created_at >= utcnow() - timedelta(days=LOGIN_DAYS))) or 0


def birthday(enrollment: Enrollment) -> date | None:
    """Shown as day and month only, like everywhere in Zeus; None when hidden by the student or birthdays are off."""
    c = enrollment.candidate
    if (c.birth_date is None or (c.account is not None and c.account.hide_birthday)
            or zeus_birthday_service.scope() == zeus_birthday_service.SCOPE_OFF):
        return None
    return c.birth_date


class MessageLink(NamedTuple):
    klass: ZeusClass
    coach: User
    conversation: ZeusConversation | None  # None: none yet, the coach may start it


def message_links(enrollment: Enrollment, viewer, members: list) -> list[MessageLink]:
    """The viewer's own conversations with the student (to open, or to start in a class they share); the admin:
    every conversation of the student (review). The other coaches' conversations are never listed."""
    stmt = (select(ZeusConversation).where(ZeusConversation.enrollment_id == enrollment.id)
            .options(selectinload(ZeusConversation.klass), selectinload(ZeusConversation.coach))
            .order_by(ZeusConversation.last_message_at.desc()))
    if viewer.role == ROLE_ADMIN:
        return [MessageLink(c.klass, c.coach, c) for c in db.session.scalars(stmt)]
    convs = {c.class_id: c for c in db.session.scalars(stmt.where(ZeusConversation.coach_id == viewer.id))}
    links = [MessageLink(m.klass, viewer, convs.pop(m.class_id, None)) for m in members
             if m.joined_at and zeus_message_service.on_team(m.klass, viewer)]
    links += [MessageLink(c.klass, viewer, c) for c in convs.values()
              if zeus_message_service.can_read(viewer, c.klass, enrollment, viewer)]
    return links


# ---- path before the cohort: recruitment and SAS (never the defense grades)

class Path(NamedTuple):
    candidate_matricule: str
    motivation_passed: bool
    technical_passed: bool
    sas: object               # Sas or None
    sas_class: str
    sas_admitted_at: datetime | None
    sas_absence_hours: int | None
    decision: str             # last defense decision (label), "" if none


def path(enrollment: Enrollment) -> Path:
    c = enrollment.candidate
    row = db.session.scalar(select(JuryCandidate).where(JuryCandidate.candidate_id == c.id)
                            .order_by(JuryCandidate.defense_id.desc()).limit(1))
    decision = (row.sheet or {}).get("decision") if row else None
    return Path(c.matricule, c.motivation_passed, c.technical_passed, c.sas, c.sas_class or "", c.sas_admitted_at,
                attendance_service.absence_hours(c) if c.sas_id else None, DECISIONS.get(decision, ""))


# ---- private notes of the teaching staff

def notes_for(enrollment: Enrollment) -> list[ZeusStudentNote]:
    return db.session.scalars(select(ZeusStudentNote).where(ZeusStudentNote.enrollment_id == enrollment.id)
                              .options(selectinload(ZeusStudentNote.author))
                              .order_by(ZeusStudentNote.created_at.desc(), ZeusStudentNote.id.desc())).all()


def note_counts(enrollment_ids: list[int]) -> dict[int, int]:
    if not enrollment_ids:
        return {}
    return dict(db.session.execute(select(ZeusStudentNote.enrollment_id, func.count(ZeusStudentNote.id))
                                   .where(ZeusStudentNote.enrollment_id.in_(enrollment_ids))
                                   .group_by(ZeusStudentNote.enrollment_id)).all())


def _body(body: str) -> str:
    body = (body or "").replace("\r\n", "\n").strip()
    if not body:
        raise BusinessError("La note est vide.")
    if len(body) > NOTE_MAX_LENGTH:
        raise BusinessError(f"Note trop longue : {NOTE_MAX_LENGTH} caractères au maximum.")
    return body


def _audit(note: ZeusStudentNote, what: str) -> None:
    """Never the text: who wrote on which student, and when."""
    audit_service.log("zeus_student_note", note, {"note": what, "student": note.enrollment.matricule})


def add_note(enrollment: Enrollment, body: str, user) -> ZeusStudentNote:
    note = ZeusStudentNote(enrollment=enrollment, author_id=user.id, body=_body(body))
    db.session.add(note)
    db.session.flush()
    _audit(note, "added")
    db.session.commit()
    return note


def update_note(note: ZeusStudentNote, body: str) -> None:
    note.body, note.updated_at = _body(body), utcnow()
    _audit(note, "edited")
    db.session.commit()


def delete_note(note: ZeusStudentNote) -> None:
    _audit(note, "deleted")
    db.session.delete(note)
    db.session.commit()


# ---- the class page: figures and the CSV roster

class ClassOverview(NamedTuple):
    joined: int
    invited: int
    sessions_done: int       # past sessions of the class and of the whole cohort
    rate: int | None         # the joined members' presence together (followers only)
    upcoming: list           # the next sessions (the one running now included)


def class_overview(klass: ZeusClass, viewer, summary: dict[int, Presence]) -> ClassOverview:
    joined = [m for m in klass.members if m.joined_at]
    now = utcnow()
    done = db.session.scalar(select(func.count(ZeusSession.id)).join(ZeusCourse).where(
        ZeusCourse.cohort_id == klass.cohort_id, ZeusSession.ends_at <= now,
        or_(ZeusSession.class_id == klass.id, ZeusSession.class_id.is_(None)))) or 0
    figures = [summary[m.enrollment_id] for m in joined if m.enrollment_id in summary]
    counted = sum(p.counted for p in figures)
    rate = round(100 * sum(p.present for p in figures) / counted) if counted else None
    upcoming = zeus_service.sessions_for(viewer, now, now + timedelta(days=UPCOMING_DAYS), klass=klass, overlap=True)
    return ClassOverview(len(joined), len(klass.members) - len(joined), done, rate, upcoming[:UPCOMING_MAX])


def _local_date(value) -> str:
    return as_utc(value).astimezone(zeus_service.school_tz()).strftime("%d/%m/%Y") if value else ""


def export_rows(klass: ZeusClass) -> list[list]:
    """The CSV roster (CSV_COLUMNS): members then invited students, by name; text neutralized (formula injection).
    Audit logged (« Export »), committed."""
    summary = presence_summary(klass)
    members = sorted(klass.members, key=lambda m: (m.joined_at is None, m.enrollment.candidate.full_name.casefold()))
    rows = []
    for m in members:
        c, p = m.enrollment.candidate, summary.get(m.enrollment_id, Presence(0, 0, 0, 0))
        rows.append([neutralize_formula(v) for v in (
            m.enrollment.matricule, c.full_name, c.gender or "", c.email or "", c.phone or "",
            "Membre" if m.joined_at else "Invité", _local_date(m.joined_at), p.counted, p.present, p.absent,
            "" if p.rate is None else p.rate)])
    audit_service.log("export", klass, {"kind": "zeus_class_students", "format": "csv", "rows": len(rows)})
    db.session.commit()
    return rows
