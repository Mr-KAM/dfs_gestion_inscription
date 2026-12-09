"""Zeus mode: life of the training cohorts (classes, courses, scheduled sessions = calendar, roll calls).
Students are identified by their enrollment (DFS matricule), never by the SAS tables."""
from app.extensions import db
from app.utils import as_utc, utcnow

METHOD_SCAN, METHOD_MANUAL, METHOD_SELF = "scan", "manual", "self"  # self: the student scanned the coach's QR


class ZeusClassRole(db.Model):
    """A function a coach may hold in a class ("Formateur principal", "Assistant"...): catalogue kept by the admin."""
    __tablename__ = "zeus_class_roles"

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(80), unique=True, nullable=False)
    description = db.Column(db.String(255), default="")


class ZeusClass(db.Model):
    """Created by the admin or a coach technique of the cohort (then its manager); students join on invitation."""
    __tablename__ = "zeus_classes"

    id = db.Column(db.Integer, primary_key=True)
    cohort_id = db.Column(db.Integer, db.ForeignKey("cohorts.id", ondelete="CASCADE"), nullable=False, index=True)
    name = db.Column(db.String(80), nullable=False)
    description = db.Column(db.String(255), default="")
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)

    cohort = db.relationship("Cohort")
    members = db.relationship("ZeusClassMember", back_populates="klass", cascade="all, delete-orphan",
                              order_by="ZeusClassMember.id")
    coaches = db.relationship("ZeusClassCoach", back_populates="klass", cascade="all, delete-orphan",
                              order_by="ZeusClassCoach.id")

    __table_args__ = (db.UniqueConstraint("cohort_id", "name", name="uq_zeus_classes_cohort_name"),)

    @property
    def joined(self) -> list:
        return [m for m in self.members if m.joined_at]

    @property
    def staff(self) -> list:
        """Coaches who accepted (or were added by the admin), managers first."""
        return sorted((c for c in self.coaches if c.accepted_at), key=lambda c: not c.is_manager)

    @property
    def coach(self):
        """The main coach shown in the lists: the first manager."""
        return next((c.user for c in self.staff if c.is_manager), None)


class ZeusClassCoach(db.Model):
    """A coach of a class, with his function in it. The manager has a SAS coach's powers on the class (students,
    roll calls, notifications, sessions) and invites other coaches. accepted_at empty = invitation pending."""
    __tablename__ = "zeus_class_coaches"

    id = db.Column(db.Integer, primary_key=True)
    class_id = db.Column(db.Integer, db.ForeignKey("zeus_classes.id", ondelete="CASCADE"), nullable=False, index=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    role_id = db.Column(db.Integer, db.ForeignKey("zeus_class_roles.id", ondelete="SET NULL"))
    is_manager = db.Column(db.Boolean, nullable=False, default=False, server_default=db.false())
    invited_by = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"))
    invited_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)
    accepted_at = db.Column(db.DateTime(timezone=True))

    klass = db.relationship("ZeusClass", back_populates="coaches")
    user = db.relationship("User", foreign_keys=[user_id],
                           backref=db.backref("zeus_class_links", cascade="all, delete-orphan"))
    role = db.relationship("ZeusClassRole")
    inviter = db.relationship("User", foreign_keys=[invited_by])

    __table_args__ = (db.UniqueConstraint("class_id", "user_id", name="uq_zeus_class_coaches_class_user"),)

    @property
    def function(self) -> str:
        return self.role.name if self.role else ("Gestionnaire" if self.is_manager else "Coach")


class ZeusClassMember(db.Model):
    """An invitation (joined_at empty) or a member. Declining deletes the row."""
    __tablename__ = "zeus_class_members"

    id = db.Column(db.Integer, primary_key=True)
    class_id = db.Column(db.Integer, db.ForeignKey("zeus_classes.id", ondelete="CASCADE"), nullable=False, index=True)
    enrollment_id = db.Column(db.Integer, db.ForeignKey("cohort_enrollments.id", ondelete="CASCADE"), nullable=False,
                              index=True)
    invited_by = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"))
    invited_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)
    joined_at = db.Column(db.DateTime(timezone=True))

    klass = db.relationship("ZeusClass", back_populates="members")
    enrollment = db.relationship("Enrollment")

    __table_args__ = (db.UniqueConstraint("class_id", "enrollment_id", name="uq_zeus_class_members_class_enrollment"),)


class ZeusCourse(db.Model):
    """A course of the cohort's programme (shared by its classes), with its planned volume of hours. Added by the
    admin, a coach of the cohort or a manager of one of its classes (created_by: he edits the courses he added)."""
    __tablename__ = "zeus_courses"

    id = db.Column(db.Integer, primary_key=True)
    cohort_id = db.Column(db.Integer, db.ForeignKey("cohorts.id", ondelete="CASCADE"), nullable=False, index=True)
    name = db.Column(db.String(150), nullable=False)
    description = db.Column(db.String(255), default="")
    hours = db.Column(db.Integer, nullable=False, default=0)
    coach_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"))
    created_by = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"))

    cohort = db.relationship("Cohort")
    coach = db.relationship("User", foreign_keys=[coach_id])
    sessions = db.relationship("ZeusSession", back_populates="course", cascade="all, delete-orphan",
                               order_by="ZeusSession.starts_at")

    __table_args__ = (db.UniqueConstraint("cohort_id", "name", name="uq_zeus_courses_cohort_name"),)

    @property
    def scheduled_hours(self) -> float:
        return sum(s.hours for s in self.sessions)


class ZeusSession(db.Model):
    """A scheduled session of a course (the calendar), for one class or the whole cohort (class_id empty)."""
    __tablename__ = "zeus_sessions"

    id = db.Column(db.Integer, primary_key=True)
    course_id = db.Column(db.Integer, db.ForeignKey("zeus_courses.id", ondelete="CASCADE"), nullable=False, index=True)
    class_id = db.Column(db.Integer, db.ForeignKey("zeus_classes.id", ondelete="CASCADE"), index=True)
    starts_at = db.Column(db.DateTime(timezone=True), nullable=False, index=True)
    ends_at = db.Column(db.DateTime(timezone=True), nullable=False)
    room = db.Column(db.String(100), default="")
    coach_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"))
    created_by = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"))

    course = db.relationship("ZeusCourse", back_populates="sessions")
    klass = db.relationship("ZeusClass")
    coach = db.relationship("User", foreign_keys=[coach_id])
    marks = db.relationship("ZeusAttendance", back_populates="session", cascade="all, delete-orphan")

    __table_args__ = (db.CheckConstraint("ends_at > starts_at", name="ends_after_start"),)

    @property
    def hours(self) -> float:
        return round((as_utc(self.ends_at) - as_utc(self.starts_at)).total_seconds() / 3600, 2)

    @property
    def is_past(self) -> bool:
        return as_utc(self.ends_at) <= utcnow()

    @property
    def is_live(self) -> bool:
        return as_utc(self.starts_at) <= utcnow() < as_utc(self.ends_at)

    @property
    def expected(self) -> list:
        """Enrollments expected at the session: the class members, or every registered student of the cohort."""
        if self.klass:
            return [m.enrollment for m in self.klass.joined]
        return [e for e in self.course.cohort.enrollments if e.matricule]


class ZeusNotification(db.Model):
    """Message to a whole cohort, one of its classes (class_id) or one student (enrollment_id)."""
    __tablename__ = "zeus_notifications"

    id = db.Column(db.Integer, primary_key=True)
    cohort_id = db.Column(db.Integer, db.ForeignKey("cohorts.id", ondelete="CASCADE"), nullable=False, index=True)
    class_id = db.Column(db.Integer, db.ForeignKey("zeus_classes.id", ondelete="CASCADE"), index=True)
    enrollment_id = db.Column(db.Integer, db.ForeignKey("cohort_enrollments.id", ondelete="CASCADE"), index=True)
    title = db.Column(db.String(150), nullable=False)
    body = db.Column(db.Text, nullable=False, default="")
    created_by = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"))
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow, index=True)

    cohort = db.relationship("Cohort")
    klass = db.relationship("ZeusClass")
    enrollment = db.relationship("Enrollment")
    author = db.relationship("User")

    @property
    def target_label(self) -> str:
        if self.enrollment:
            return self.enrollment.candidate.full_name
        return f"Classe {self.klass.name}" if self.klass else f"Cohorte {self.cohort.name}"


class ZeusAttendance(db.Model):
    """Present at a session (absent = no row once the session is over)."""
    __tablename__ = "zeus_attendances"

    id = db.Column(db.Integer, primary_key=True)
    session_id = db.Column(db.Integer, db.ForeignKey("zeus_sessions.id", ondelete="CASCADE"), nullable=False,
                           index=True)
    enrollment_id = db.Column(db.Integer, db.ForeignKey("cohort_enrollments.id", ondelete="CASCADE"), nullable=False,
                              index=True)
    method = db.Column(db.String(10), nullable=False, default=METHOD_MANUAL)
    marked_by = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"))
    marked_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)

    session = db.relationship("ZeusSession", back_populates="marks")
    enrollment = db.relationship("Enrollment")

    __table_args__ = (
        db.UniqueConstraint("session_id", "enrollment_id", name="uq_zeus_attendances_session_enrollment"),
    )


class ZeusConversation(db.Model):
    """Class messaging: the private one-to-one conversation of a student with one coach of one of his classes. The
    other coaches never see it; the admin reviews it, read-only (each review is audit logged). Created with its first
    message. Access is derived from the class at read time: a coach removed from the class loses it."""
    __tablename__ = "zeus_conversations"

    id = db.Column(db.Integer, primary_key=True)
    class_id = db.Column(db.Integer, db.ForeignKey("zeus_classes.id", ondelete="CASCADE"), nullable=False, index=True)
    enrollment_id = db.Column(db.Integer, db.ForeignKey("cohort_enrollments.id", ondelete="CASCADE"), nullable=False,
                              index=True)
    coach_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)
    last_message_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow, index=True)
    # The student wrote last: the coach owes an answer (his badge, "À répondre" filter).
    awaiting_reply = db.Column(db.Boolean, nullable=False, default=False, server_default=db.false())

    klass = db.relationship("ZeusClass")
    enrollment = db.relationship("Enrollment")
    coach = db.relationship("User")
    messages = db.relationship("ZeusMessage", back_populates="conversation", cascade="all, delete-orphan",
                               order_by="ZeusMessage.id")
    reads = db.relationship("ZeusConversationRead", back_populates="conversation", cascade="all, delete-orphan")

    __table_args__ = (
        db.UniqueConstraint("class_id", "enrollment_id", "coach_id",
                            name="uq_zeus_conversations_class_enrollment_coach"),
    )


class ZeusMessage(db.Model):
    """Plain text (links made clickable on display). Never edited nor deleted: the conversation is the record."""
    __tablename__ = "zeus_messages"

    id = db.Column(db.Integer, primary_key=True)
    conversation_id = db.Column(db.Integer, db.ForeignKey("zeus_conversations.id", ondelete="CASCADE"),
                                nullable=False, index=True)
    author_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"))
    body = db.Column(db.Text, nullable=False)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)

    conversation = db.relationship("ZeusConversation", back_populates="messages")
    author = db.relationship("User")


class ZeusConversationRead(db.Model):
    """Where one reader stopped in a conversation: unread = a message after last_read_at."""
    __tablename__ = "zeus_conversation_reads"

    id = db.Column(db.Integer, primary_key=True)
    conversation_id = db.Column(db.Integer, db.ForeignKey("zeus_conversations.id", ondelete="CASCADE"),
                                nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    last_read_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)

    conversation = db.relationship("ZeusConversation", back_populates="reads")

    __table_args__ = (
        db.UniqueConstraint("conversation_id", "user_id", name="uq_zeus_conversation_reads_conversation_user"),
    )


class ZeusBirthdayWish(db.Model):
    """A short birthday wish, seen by its recipient and its author only. One per author and birthday; deleted by the
    recipient, or purged after a month (zeus_birthday_service)."""
    __tablename__ = "zeus_birthday_wishes"

    id = db.Column(db.Integer, primary_key=True)
    recipient_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    author_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    birthday = db.Column(db.Date, nullable=False)  # the occurrence celebrated (this year's date)
    body = db.Column(db.String(280), nullable=False)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow, index=True)

    recipient = db.relationship("User", foreign_keys=[recipient_id])
    author = db.relationship("User", foreign_keys=[author_id])

    __table_args__ = (
        db.UniqueConstraint("recipient_id", "author_id", "birthday",
                            name="uq_zeus_birthday_wishes_recipient_author_birthday"),
    )


class ZeusStudentNote(db.Model):
    """A coach's private note on a student: read by the teaching staff (zeus_student_service.can_note), never by the
    student. Edited by its author; deleted by its author or the admin. Plain text (links made clickable on display)."""
    __tablename__ = "zeus_student_notes"

    id = db.Column(db.Integer, primary_key=True)
    enrollment_id = db.Column(db.Integer, db.ForeignKey("cohort_enrollments.id", ondelete="CASCADE"), nullable=False,
                              index=True)
    author_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"))
    body = db.Column(db.Text, nullable=False)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow, index=True)
    updated_at = db.Column(db.DateTime(timezone=True))  # empty: never edited

    enrollment = db.relationship("Enrollment")
    author = db.relationship("User")
