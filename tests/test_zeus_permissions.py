"""Zeus rights of a class manager (« Gestionnaire ») without any cohort-level access: he adds courses to the cohort's
programme and edits those he added, programmes his class's sessions with a new course, opens a roll call now and
sees the roll calls he may take. Cohort-level rights are unchanged (admin, coach technique of the cohort)."""
from datetime import timedelta
from types import SimpleNamespace

import pytest

from app.models import Cohort, CohortCoach, ZeusAttendance, ZeusClass, ZeusClassCoach, ZeusClassMember, ZeusCourse, \
    ZeusSession
from app.services import settings_service, zeus_service
from app.utils import as_utc, utcnow
from tests.conftest import login, make_user
from tests.test_portal import portal_login
from tests.test_zeus import _student


@pytest.fixture()
def p(app, db, admin):
    """Cohort X, no course yet. Class Web: MANAGER (coach, manages it), HELPER (trade coach, teaches in it); ALPHA,
    BRAVO. Class Data: TRADEMGR (trade coach the admin made its manager); CHARLIE. REFERENT (coach) and TRADEREF
    (trade coach) have the whole cohort (CohortCoach). Cohort Y: nobody here."""
    zeus_service.set_enabled(True)
    settings_service.set_many({"timezone": "Europe/Paris", "zeus_birthday_scope": "off"})
    x, y = Cohort(name="2026-2027"), Cohort(name="2027-2028")
    db.session.add_all([x, y])
    a, b = _student(db, x, "ALPHA", "26DFS000001"), _student(db, x, "BRAVO", "26DFS000002")
    c = _student(db, x, "CHARLIE", "26DFS000003")
    m, helper = make_user("coach", "m@test.ci"), make_user("trade_coach", "h@test.ci")
    tm, r = make_user("trade_coach", "tm@test.ci"), make_user("coach", "r@test.ci")
    tr = make_user("trade_coach", "tr@test.ci")
    reception = make_user("reception", "desk@test.ci")
    web, data = ZeusClass(cohort=x, name="Web"), ZeusClass(cohort=x, name="Data")
    now = utcnow()
    db.session.add_all([
        web, data, CohortCoach(cohort=x, user=r, role="Coach référent"),
        CohortCoach(cohort=x, user=tr, role="Coach métier"),
        ZeusClassCoach(klass=web, user=m, is_manager=True, accepted_at=now),
        ZeusClassCoach(klass=web, user=helper, accepted_at=now),
        ZeusClassCoach(klass=data, user=tm, is_manager=True, accepted_at=now),
        *(ZeusClassMember(klass=k, enrollment=e, joined_at=now) for k, e in ((web, a), (web, b), (data, c)))])
    db.session.commit()
    return SimpleNamespace(admin=admin, x=x, y=y, a=a, b=b, c=c, m=m, helper=helper, tm=tm, r=r, tr=tr,
                           reception=reception, web=web, data=data, alpha=a.candidate.account)


def _as(client, user):
    client.post("/logout")
    if user.is_candidate:
        portal_login(client, user.email)
    else:
        login(client, user)


def _course(name):
    return ZeusCourse.query.filter_by(name=name).one()


def _call(client, cohort, klass=None, **extra):
    """« Faire l'appel maintenant »."""
    return client.post("/zeus/appels/maintenant",
                       data={"target": f"{cohort.id}/{klass.id if klass else ''}", "hours": "2", **extra})


# ---- the rules

def test_permission_rules(db, p):
    for user, add in ((p.admin, True), (p.r, True), (p.m, True), (p.tm, True), (p.helper, False), (p.tr, False),
                      (p.reception, False), (p.alpha, False)):
        assert zeus_service.can_add_course(user, p.x) is add, user.email
        assert zeus_service.can_add_course(user, p.y) is (user is p.admin), user.email  # another cohort
    assert not zeus_service.can_manage(p.tr, p.x)  # a coach métier of the cohort: still no cohort level

    # A manager invitation not accepted yet gives nothing.
    pending = make_user("coach", "pending@test.ci")
    db.session.add(ZeusClassCoach(klass=p.web, user=pending, is_manager=True))
    db.session.commit()
    assert not zeus_service.manages_a_class(pending, p.x) and not zeus_service.can_add_course(pending, p.x)

    mine = ZeusCourse(cohort=p.x, name="Python", created_by=p.m.id)
    other = ZeusCourse(cohort=p.x, name="SQL", created_by=p.admin.id)
    legacy = ZeusCourse(cohort=p.x, name="Agri")  # before 0044: no owner
    db.session.add_all([mine, other, legacy])
    db.session.commit()
    assert [zeus_service.can_edit_course(p.m, c) for c in (mine, other, legacy)] == [True, False, False]
    assert all(zeus_service.can_edit_course(u, c) for u in (p.admin, p.r) for c in (mine, other, legacy))
    assert not zeus_service.can_edit_course(p.helper, mine)

    # No longer a manager: no longer edits the course he added.
    link = next(c for c in p.web.coaches if c.user_id == p.m.id)
    link.is_manager = False
    db.session.commit()
    assert not zeus_service.can_edit_course(p.m, mine) and not zeus_service.can_add_course(p.m, p.x)


# ---- courses

def test_class_manager_adds_and_edits_his_courses(client, db, p):
    _as(client, p.m)
    assert "Ajouter le cours" in client.get(f"/zeus/cohortes/{p.x.id}").get_data(as_text=True)
    client.post(f"/zeus/cohortes/{p.x.id}/cours", data={"name": "Python", "hours": "20"})
    python = _course("Python")
    assert (python.created_by, python.hours, python.cohort_id) == (p.m.id, 20, p.x.id)
    assert "Modifier le cours" in client.get(f"/zeus/cours/{python.id}").get_data(as_text=True)
    client.post(f"/zeus/cours/{python.id}", data={"name": "Python 1", "hours": "30"})
    db.session.expire_all()
    assert (python.name, python.hours) == ("Python 1", 30)

    _as(client, p.admin)
    client.post(f"/zeus/cohortes/{p.x.id}/cours", data={"name": "SQL"})
    sql = _course("SQL")
    _as(client, p.m)  # the admin's course: scheduled by every class, edited at cohort level only
    assert "Modifier le cours" not in client.get(f"/zeus/cours/{sql.id}").get_data(as_text=True)
    assert client.post(f"/zeus/cours/{sql.id}", data={"name": "X"}).status_code == 403

    _as(client, p.tm)  # a coach métier the admin made manager of a class
    client.post(f"/zeus/cohortes/{p.x.id}/cours", data={"name": "Agro"})
    assert _course("Agro").created_by == p.tm.id

    for user in (p.helper, p.tr):  # a plain coach of a class; a coach métier of the cohort
        _as(client, user)
        assert "Ajouter le cours" not in client.get(f"/zeus/cohortes/{p.x.id}").get_data(as_text=True)
        assert client.post(f"/zeus/cohortes/{p.x.id}/cours", data={"name": "Refus"}).status_code == 403
        assert client.post(f"/zeus/cours/{python.id}", data={"name": "Refus"}).status_code == 403

    _as(client, p.r)  # cohort level: every course
    client.post(f"/zeus/cours/{python.id}", data={"name": "Python avancé"})
    db.session.expire_all()
    assert python.name == "Python avancé"
    assert sorted(c.name for c in ZeusCourse.query) == ["Agro", "Python avancé", "SQL"]


# ---- calendar: a new course typed in the « Programmer » form

def test_calendar_programmes_with_a_new_course(client, db, p):
    _as(client, p.m)
    html = client.get(f"/zeus/calendrier?cohort={p.x.id}&programmer=1").get_data(as_text=True)
    assert 'name="new_course"' in html and "Aucun cours au programme : celui-ci y sera ajouté" in html
    assert "Ajoutez d'abord" not in html and "Programmer une séance" in html
    slot = {"cohort_id": p.x.id, "class_id": p.web.id, "starts_at": "2026-01-05T08:00", "ends_at": "2026-01-05T10:00"}
    client.post("/zeus/calendrier", data={**slot, "new_course": "Python"})
    python = _course("Python")
    s = ZeusSession.query.one()
    assert (python.created_by, s.course, s.klass) == (p.m.id, python, p.web)

    # Overlap: nothing saved, not even the new course; forced: both.
    html = client.post("/zeus/calendrier", data={**slot, "new_course": "Réseaux"}).get_data(as_text=True)
    assert "Conflit d'horaire" in html and 'value="Réseaux"' in html
    assert ZeusSession.query.count() == 1 and [c.name for c in ZeusCourse.query] == ["Python"]
    client.post("/zeus/calendrier", data={**slot, "new_course": "Réseaux", "force": "1"})
    assert ZeusSession.query.count() == 2 and _course("Réseaux").created_by == p.m.id

    # A typed name of the programme is that course (any case), never a duplicate.
    client.post("/zeus/calendrier", data={**slot, "starts_at": "2026-01-06T08:00", "ends_at": "2026-01-06T10:00",
                                          "course_id": python.id, "new_course": "python"})
    assert ZeusCourse.query.count() == 2 and ZeusSession.query.order_by(ZeusSession.id.desc()).first().course == python

    # Courses exist: chosen in the list, a new one still possible.
    html = client.get(f"/zeus/calendrier?cohort={p.x.id}&programmer=1").get_data(as_text=True)
    assert 'name="course_id"' in html and "ou nouveau cours" in html
    assert client.post("/zeus/calendrier", data={**slot, "class_id": p.data.id,
                                                 "new_course": "Refus"}).status_code == 403  # not his class


# ---- roll calls

def test_quick_roll_call(client, db, p):
    _as(client, p.m)
    html = client.get("/zeus/appels").get_data(as_text=True)
    assert "Aucune séance sur la période : faites l&#39;appel maintenant" in html
    assert 'action="/zeus/appels/maintenant"' in html and f'value="{p.x.id}/{p.web.id}"' in html
    assert f'value="{p.x.id}/{p.data.id}"' not in html and f'value="{p.x.id}/"' not in html  # his class only

    response = _call(client, p.x, p.web, new_course="Python", room="B12")
    s = ZeusSession.query.one()
    assert response.status_code == 302 and response.headers["Location"].endswith(f"/zeus/seances/{s.id}")
    assert (s.klass, s.course.name, s.coach, s.room, s.is_live) == (p.web, "Python", p.m, "B12", True)
    assert as_utc(s.ends_at) - as_utc(s.starts_at) == timedelta(hours=2)
    assert _course("Python").created_by == p.m.id

    # Running: the same session, no duplicate. Then the roll call itself.
    page = client.post("/zeus/appels/maintenant", data={"target": f"{p.x.id}/{p.web.id}", "course_id": s.course_id},
                       follow_redirects=True).get_data(as_text=True)
    assert "Une séance est en cours : Python" in page and ZeusSession.query.count() == 1
    client.post(f"/zeus/seances/{s.id}", data={"present": [p.a.id]})
    assert [m.enrollment_id for m in ZeusAttendance.query] == [p.a.id]
    html = client.get("/zeus/appels").get_data(as_text=True)
    assert "En cours" in html and "1 / 2" in html

    # Not his class, the whole cohort, another cohort, a forged target.
    assert _call(client, p.x, p.data, course_id=s.course_id).status_code == 403
    assert _call(client, p.x, course_id=s.course_id).status_code == 403
    assert _call(client, p.y, course_id=s.course_id).status_code == 404
    assert client.post("/zeus/appels/maintenant", data={"target": f"{p.x.id}/999"}).status_code == 403
    assert ZeusSession.query.count() == 1

    # Cohort level: the whole cohort too; an overlap never blocks a roll call, it is told.
    _as(client, p.admin)
    page = client.post("/zeus/appels/maintenant", data={"target": f"{p.x.id}/", "course_id": s.course_id},
                       follow_redirects=True).get_data(as_text=True)
    whole = ZeusSession.query.filter(ZeusSession.class_id.is_(None)).one()
    assert "chevauchement" in page and "mêmes étudiants" in page and whole.coach is None


def test_who_sees_and_opens_roll_calls(client, db, p):
    python = ZeusCourse(cohort=p.x, name="Python")
    now = utcnow()
    web_s = ZeusSession(course=python, klass=p.web, starts_at=now - timedelta(minutes=30),
                        ends_at=now + timedelta(hours=1))
    data_s = ZeusSession(course=python, klass=p.data, starts_at=now - timedelta(days=1),
                         ends_at=now - timedelta(days=1) + timedelta(hours=2))
    db.session.add_all([python, web_s, data_s])
    db.session.commit()

    def rows(user):
        _as(client, user)
        html = client.get("/zeus/appels").get_data(as_text=True)
        return {s.id for s in (web_s, data_s) if f"/zeus/seances/{s.id}" in html}, html

    # A plain coach of Web (coach métier): his class's sessions (he is not their coach), no « appel maintenant ».
    seen, html = rows(p.helper)
    assert seen == {web_s.id} and 'action="/zeus/appels/maintenant"' not in html
    assert client.post("/zeus/appels/maintenant", data={"target": f"{p.x.id}/{p.web.id}",
                                                        "course_id": python.id}).status_code == 403
    seen, html = rows(p.tm)  # coach métier, manager of Data
    assert seen == {data_s.id} and f'value="{p.x.id}/{p.data.id}"' in html
    assert rows(p.m)[0] == {web_s.id}
    for user in (p.r, p.reception, p.admin):  # cohort level, the desk (read only), the admin: everything
        seen, html = rows(user)
        assert seen == {web_s.id, data_s.id}
        assert ('action="/zeus/appels/maintenant"' in html) is (user is not p.reception)

    # A coach with nothing to call: told who programmes.
    db.session.delete(web_s)
    db.session.commit()
    seen, html = rows(p.helper)
    assert not seen and "dès que leur gestionnaire les aura programmées" in html

    # A student keeps his attendance page and cannot open a roll call.
    _as(client, p.alpha)
    assert "Mes présences" in client.get("/zeus/appels").get_data(as_text=True)
    assert client.post("/zeus/appels/maintenant", data={"target": f"{p.x.id}/{p.web.id}",
                                                        "course_id": python.id}).status_code == 403


def test_class_page_shortcuts(client, p):
    _as(client, p.m)
    html = client.get(f"/zeus/classes/{p.web.id}").get_data(as_text=True)
    assert 'data-bs-target="#quick-call"' in html and "Programmer une séance" in html
    assert f'value="{p.x.id}/{p.web.id}"' in html and f'value="{p.x.id}/"' not in html
    _as(client, p.admin)  # on a class page: that class only, even at cohort level
    html = client.get(f"/zeus/classes/{p.web.id}").get_data(as_text=True)
    assert f'value="{p.x.id}/{p.web.id}"' in html and f'value="{p.x.id}/"' not in html
    _as(client, p.helper)
    html = client.get(f"/zeus/classes/{p.web.id}").get_data(as_text=True)
    assert 'data-bs-target="#quick-call"' not in html and "Programmer une séance" not in html
