"""Zeus student profile (presence, activity, path, the teaching staff's private notes) and the class page's follow-up
(presence column, CSV export): who sees what, the presence rule shared with « Mes présences », notes never shown to
the student."""
import codecs
import csv
import io
from datetime import timedelta
from types import SimpleNamespace

import pytest

from app.models import (AuditLog, Cohort, CohortCoach, Defense, Jury, JuryCandidate, Sas, ZeusAttendance, ZeusClass,
                        ZeusClassCoach, ZeusClassMember, ZeusCourse, ZeusNotification, ZeusSession, ZeusStudentNote)
from app.models.zeus import METHOD_MANUAL, METHOD_SELF
from app.services import audit_service, settings_service, zeus_service, zeus_student_service
from app.utils import utcnow
from tests.conftest import make_user
from tests.test_zeus import _student
from tests.test_zeus_permissions import _as

SECRET = "NOTE-PRIVEE-42 : progresse bien"


@pytest.fixture()
def w(app, db, admin):
    """Cohort X. Class Web: MANAGER (coach, manages it), HELPER (trade coach); ALPHA, BRAVO. Class Data: DATAMGR;
    CHARLIE. REFERENT (coach) and TRADEREF (trade coach) have the whole cohort; reception and residence at the desk.
    Everyone registered and in his class since a month ago; course Python in the programme."""
    zeus_service.set_enabled(True)
    settings_service.set_many({"timezone": "Europe/Paris", "zeus_birthday_scope": "off"})
    x = Cohort(name="2026-2027")
    db.session.add(x)
    a, b, c = (_student(db, x, name, f"26DFS00000{i}") for i, name in enumerate(("ALPHA", "BRAVO", "CHARLIE"), 1))
    m, helper = make_user("coach", "m@test.ci"), make_user("trade_coach", "h@test.ci")
    dm = make_user("coach", "dm@test.ci")
    r, tr = make_user("coach", "r@test.ci"), make_user("trade_coach", "tr@test.ci")
    reception, residence = make_user("reception", "desk@test.ci"), make_user("residence", "cite@test.ci")
    web, data = ZeusClass(cohort=x, name="Web"), ZeusClass(cohort=x, name="Data")
    month_ago = utcnow() - timedelta(days=30)
    for e in (a, b, c):
        e.validated_at = month_ago
    python = ZeusCourse(cohort=x, name="Python")
    db.session.add_all([
        web, data, python, CohortCoach(cohort=x, user=r, role="Coach référent"),
        CohortCoach(cohort=x, user=tr, role="Coach métier"),
        ZeusClassCoach(klass=web, user=m, is_manager=True, accepted_at=month_ago),
        ZeusClassCoach(klass=web, user=helper, accepted_at=month_ago),
        ZeusClassCoach(klass=data, user=dm, is_manager=True, accepted_at=month_ago),
        *(ZeusClassMember(klass=k, enrollment=e, joined_at=month_ago) for k, e in ((web, a), (web, b), (data, c)))])
    db.session.commit()
    return SimpleNamespace(admin=admin, x=x, a=a, b=b, c=c, m=m, helper=helper, dm=dm, r=r, tr=tr,
                           reception=reception, residence=residence, web=web, data=data, python=python,
                           alpha=a.candidate.account)


def _session(db, w, klass, days_ago: float, hours: int = 2) -> ZeusSession:
    """A session of Python that started `days_ago` days ago (negative: later); klass None = the whole cohort."""
    start = utcnow() - timedelta(days=days_ago)
    s = ZeusSession(course=w.python, klass=klass, starts_at=start, ends_at=start + timedelta(hours=hours))
    db.session.add(s)
    db.session.commit()
    return s


def _mark(db, s, e, method=METHOD_MANUAL):
    db.session.add(ZeusAttendance(session=s, enrollment=e, method=method))
    db.session.commit()


def _page(client, url) -> str:
    return client.get(url).get_data(as_text=True)


# ---- who opens the profile

def test_profile_access(client, db, w):
    def status(user, e):
        _as(client, user)
        return client.get(f"/zeus/etudiants/{e.id}").status_code

    for user in (w.admin, w.r, w.tr, w.m, w.helper, w.reception, w.residence):
        assert status(user, w.a) == 200, user.email
    assert status(w.dm, w.a) == 404  # the manager of another class of the cohort
    assert status(w.m, w.c) == 404 and status(w.helper, w.c) == 404 and status(w.dm, w.c) == 200
    assert status(w.alpha, w.a) == 404  # the student himself: « Mes présences »

    invited = _student(db, w.x, "DELTA", "26DFS000004")
    db.session.add(ZeusClassMember(klass=w.web, enrollment=invited))  # invited, not joined yet
    pending = _student(db, w.x, "ECHO")  # eligible, not registered
    db.session.commit()
    assert status(w.m, invited) == 200
    assert status(w.admin, pending) == 404


def test_desk_sees_presence_never_notes(client, db, w):
    url = f"/zeus/etudiants/{w.a.id}"
    _as(client, w.m)
    client.post(url, data={"action": "note_add", "body": SECRET})
    for user in (w.reception, w.residence):
        _as(client, user)
        page = _page(client, url)
        assert 'id="presences"' in page and 'id="notes"' not in page and SECRET not in page
        assert client.post(url, data={"action": "note_add", "body": "x"}).status_code == 403
    assert ZeusStudentNote.query.count() == 1


# ---- private notes

def test_notes(client, db, w):
    url = f"/zeus/etudiants/{w.a.id}"
    _as(client, w.m)
    page = client.post(url, data={"action": "note_add", "body": f"  {SECRET}\r\nÀ suivre.  "},
                       follow_redirects=True).get_data(as_text=True)
    assert "jamais l&#39;étudiant" in page
    note = ZeusStudentNote.query.one()
    assert note.author_id == w.m.id and note.body == f"{SECRET}\nÀ suivre." and note.updated_at is None

    for user in (w.helper, w.r, w.tr, w.admin):  # the teaching staff and the admin read it
        _as(client, user)
        assert SECRET in _page(client, url), user.email

    _as(client, w.helper)  # not his note
    for action in ("note_edit", "note_delete"):
        assert client.post(url, data={"action": action, "note_id": note.id, "body": "x"}).status_code == 403
    assert "La note est vide." in client.post(url, data={"action": "note_add", "body": "  "},
                                              follow_redirects=True).get_data(as_text=True)
    too_long = "x" * (zeus_student_service.NOTE_MAX_LENGTH + 1)
    assert "Note trop longue" in client.post(url, data={"action": "note_add", "body": too_long},
                                             follow_redirects=True).get_data(as_text=True)
    assert client.post(url, data={"action": "unknown"}).status_code == 403
    assert ZeusStudentNote.query.count() == 1

    # A note of another student cannot be reached through this page.
    _as(client, w.dm)
    client.post(f"/zeus/etudiants/{w.c.id}", data={"action": "note_add", "body": "Sur CHARLIE"})
    other = ZeusStudentNote.query.filter_by(enrollment_id=w.c.id).one()
    _as(client, w.m)
    assert client.post(url, data={"action": "note_delete", "note_id": other.id}).status_code == 404

    # Its author edits it.
    client.post(url, data={"action": "note_edit", "note_id": note.id, "body": f"{SECRET} (modifiée)"})
    db.session.refresh(note)
    assert note.body == f"{SECRET} (modifiée)" and note.updated_at is not None
    assert "modifiée le" in _page(client, url)

    # Audit: who wrote on which student, never the text.
    logs = AuditLog.query.filter_by(action="zeus_student_note").all()
    assert [log.details["note"] for log in logs] == ["added", "added", "edited"]
    assert all(log.details["student"] for log in logs) and not any(SECRET in str(log.details) for log in logs)

    # The student never sees it.
    _as(client, w.alpha)
    for path in ("/zeus/", "/zeus/classes", "/zeus/appels", "/zeus/notifications", "/zeus/messages",
                 "/zeus/calendrier", f"/zeus/etudiants/{w.a.id}"):
        assert SECRET not in _page(client, path), path

    # The admin deletes any note; a coach who no longer follows the student loses his own.
    _as(client, w.admin)
    client.post(url, data={"action": "note_delete", "note_id": note.id})
    assert ZeusStudentNote.query.filter_by(enrollment_id=w.a.id).count() == 0
    assert not zeus_student_service.can_edit_note(w.m, other)


# ---- presence

def test_presence_rule_shared_with_my_attendance(client, db, w):
    before = _session(db, w, w.web, 40)          # before ALPHA joined: not counted
    before_marked = _session(db, w, w.web, 35)   # before, but he was marked: counted
    _mark(db, before_marked, w.a)
    web1 = _session(db, w, w.web, 10)
    _mark(db, web1, w.a, METHOD_SELF)
    web2 = _session(db, w, w.web, 5)             # absent
    whole = _session(db, w, None, 3)             # whole cohort: absent
    _session(db, w, w.data, 2)                   # another class
    _session(db, w, w.web, -2)                   # not yet

    rows = zeus_service.attendance_rows(w.a)
    assert [s.id for s, _ in rows] == [whole.id, web2.id, web1.id, before_marked.id]
    assert before.id not in {s.id for s, _ in rows}
    p = zeus_student_service.presence(rows)
    assert (p.counted, p.present, p.absent, p.rate, p.badge) == (4, 2, 2, 50, "danger")
    assert p.hours == 8 and p.hours_absent == 4
    assert zeus_service.student_attendance(w.a) == [(s, mark is not None) for s, mark in rows]  # « Mes présences »

    summary = zeus_student_service.presence_summary(w.web)  # the class page, batched
    assert summary[w.a.id] == p
    assert (summary[w.b.id].counted, summary[w.b.id].rate) == (3, 0)  # web1, web2, whole

    _as(client, w.m)
    page = _page(client, f"/zeus/etudiants/{w.a.id}")
    assert "50 %" in page and "Absent(e)" in page and "QR code de l&#39;appel scanné" in page
    _as(client, w.alpha)
    page = _page(client, "/zeus/appels")
    assert page.count('class="status status-danger">Absent(e)') == 2


# ---- activity, messages, path

def test_activity_messages_and_path(client, db, w):
    s = _session(db, w, w.web, 5)
    _mark(db, s, w.a)
    _session(db, w, w.web, 3)
    db.session.add(ZeusNotification(cohort=w.x, enrollment=w.a, title="Convocation individuelle", created_by=w.m.id))
    sas = Sas(name="SAS 2026")
    defense = Defense(sas=sas, name="Soutenance")
    jury = Jury(defense=defense, name="Jury 1")
    db.session.add_all([sas, defense, jury])
    db.session.flush()
    w.a.candidate.sas, w.a.candidate.sas_class = sas, "B"
    db.session.add(JuryCandidate(jury=jury, defense_id=defense.id, candidate=w.a.candidate,
                                 sheet={"decision": "admitted"}))
    audit_service.log("password_change", w.alpha, user=w.alpha)
    db.session.commit()
    for coach, body in ((w.m, "Bonjour"), (w.helper, "Salut")):
        _as(client, coach)
        client.post(f"/zeus/messages/{w.web.id}/{w.a.id}/{coach.id}", data={"body": body})
    _as(client, w.alpha)  # his login is counted; his message never shows in the activity
    client.post(f"/zeus/messages/{w.web.id}/{w.a.id}/{w.m.id}", data={"body": "Merci"})

    _as(client, w.m)
    page = _page(client, f"/zeus/etudiants/{w.a.id}?classe={w.web.id}")
    for text in ("A rejoint la classe Web", "Présent(e) : Python", "Absent(e) : Python", "Mot de passe changé",
                 "Notification reçue : Convocation individuelle", "Inscrit(e) dans la cohorte 2026-2027",
                 "SAS 2026", "<dt>Décision de soutenance</dt><dd>Admis</dd>", "Classe Web"):
        assert text in page, text
    assert "Inscrit(e) dans la cohorte" in page
    events, total = zeus_student_service.activity(w.a, w.m, zeus_service.attendance_rows(w.a),
                                                  zeus_student_service.memberships(w.a), [])
    assert total == len(events) and not any("essage" in ev.text for ev in events)
    assert zeus_student_service.logins(w.a) >= 1

    # Messages: a coach, his own conversation only; the admin, every one of them.
    assert f"/zeus/messages/{w.web.id}/{w.a.id}/{w.m.id}" in page
    assert f"/zeus/messages/{w.web.id}/{w.a.id}/{w.helper.id}" not in page
    members = zeus_student_service.memberships(w.a)
    mine = zeus_student_service.message_links(w.a, w.m, members)
    assert [(link.coach.id, link.conversation is not None) for link in mine] == [(w.m.id, True)]
    review = zeus_student_service.message_links(w.a, w.admin, members)
    assert {link.coach.id for link in review} == {w.m.id, w.helper.id}
    assert zeus_student_service.message_links(w.b, w.m, zeus_student_service.memberships(w.b))[0].conversation is None


# ---- class page and CSV export

def test_class_export(client, db, w):
    w.b.candidate.full_name = "=1+1 BRAVO"  # formula injection
    delta = _student(db, w.x, "DELTA", "26DFS000004")
    db.session.add(ZeusClassMember(klass=w.web, enrollment=delta))  # invited
    db.session.commit()
    _mark(db, _session(db, w, w.web, 3), w.a)
    url = f"/zeus/classes/{w.web.id}/etudiants.csv"

    _as(client, w.m)
    r = client.get(url)
    assert r.status_code == 200 and r.mimetype == "text/csv"
    assert "classe_Web_2026-2027.csv" in r.headers["Content-Disposition"]
    assert r.data.startswith(codecs.BOM_UTF8)
    rows = list(csv.reader(io.StringIO(r.data.decode("utf-8-sig")), delimiter=";"))
    assert rows[0] == zeus_student_service.CSV_COLUMNS
    by_name = {row[1]: row for row in rows[1:]}
    alpha = by_name["ALPHA"]
    assert alpha[0] == "26DFS000001" and alpha[3] == "ALPHA@test.ci" and alpha[5] == "Membre" and alpha[6]
    assert alpha[7:] == ["1", "1", "0", "100"]
    assert by_name["'=1+1 BRAVO"][7:] == ["1", "0", "1", "0"]
    assert rows[-1][1] == "DELTA" and rows[-1][5:] == ["Invité", "", "0", "0", "0", ""]
    log = AuditLog.query.filter_by(action="export").one()
    assert log.details == {"kind": "zeus_class_students", "format": "csv", "rows": 3}

    for user, code in ((w.helper, 200), (w.r, 200), (w.tr, 200), (w.reception, 200), (w.admin, 200),
                       (w.dm, 404), (w.alpha, 404)):
        _as(client, user)
        assert client.get(url).status_code == code, user.email


def test_class_page_follow_up(client, db, w):
    _mark(db, _session(db, w, w.web, 3), w.a)
    _session(db, w, None, -1)  # tomorrow, whole cohort
    _as(client, w.m)
    client.post(f"/zeus/etudiants/{w.a.id}", data={"action": "note_add", "body": SECRET})

    page = _page(client, f"/zeus/classes/{w.web.id}")
    for text in (f"/zeus/etudiants/{w.a.id}?classe={w.web.id}", "<th>Présence</th>", "Exporter (CSV)",
                 'data-filter-text="#class-students"', "Prochaines séances", "Présence de la classe",
                 "1 note(s) de l'équipe", "100 %"):
        assert text in page, text
    assert SECRET not in page

    _as(client, w.reception)  # follows the class, never the notes
    page = _page(client, f"/zeus/classes/{w.web.id}")
    assert f"/zeus/etudiants/{w.a.id}" in page and "note(s) de l'équipe" not in page

    _as(client, w.dm)  # a coach of another class of the cohort: the class page as before
    page = _page(client, f"/zeus/classes/{w.web.id}")
    assert "/zeus/etudiants/" not in page and "Exporter (CSV)" not in page and "<th>Présence</th>" not in page
    assert "Prochaines séances" in page
