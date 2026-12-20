from datetime import datetime
from typing import Optional
from pydantic import NaiveDatetime
from sqlalchemy import Column, LargeBinary, Text, UniqueConstraint, text
from sqlmodel import SQLModel, Field

class User(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    email: str = Field(unique=True, index=True)
    handle: str = Field(unique=True, index=True)
    name: str = ""
    student_id: str = Field(default="", index=True)   # admin-only
    faculty: str = ""     # department or major as the person typed it (kept as it is; see departments.py)
    faculty_orig: str = ""   # the free text before the first department link (never changed afterwards)
    dept_id: str = ""        # linked department: unit id, "c:<college>" or "" (departments.py)
    dept_track: str = ""     # IBP track, only with dept_id "thc-ibp"
    dept_status: str = ""    # "" / ok / review / other / kept
    dept_src: str = ""       # user / admin / migration
    degree: str = ""         # students: "" (not set yet), bachelor, master or phd (departments.DEGREES)
    hours: int = 4
    verified: bool = False
    bio: str = ""
    skills: str = ""      # comma-separated lowercase tags
    interests: str = ""   # comma-separated topics they care about (e.g. machine learning, startups); used for "For you"
    roles_wanted: str = ""   # comma-separated roles they want on a team (e.g. frontend developer, designer)
    contact: str = ""     # "other" contact (email, phone...); private, shown only after an accepted application
    line: str = ""        # private contacts, same rule as above
    instagram: str = ""
    discord: str = ""
    linkedin: str = ""    # public professional links (full https URLs)
    github: str = ""
    website: str = ""
    behance: str = ""
    scholar: str = ""
    is_admin: bool = False
    is_faculty: bool = False   # verified NTHU professor / advisor (staff email + found on an NTHU page, or approved by an admin)
    role: str = "student"      # student / faculty (chosen at sign-up)
    faculty_status: str = ""   # "" / pending / verified / rejected / more_info / suspended (only admins and the automatic check change it)
    faculty_url: str = ""      # official NTHU page that lists them
    faculty_note: str = ""     # result of the last automatic check
    faculty_match: str = ""    # what the automatic check found on that page: comma list of email,name,title,dept
    faculty_reason: str = ""   # the admin's message for a rejection or a request for more information (shown to them)
    faculty_evidence: str = "" # their note for the reviewer (private: admins only)
    faculty_applied_at: Optional[NaiveDatetime] = None
    faculty_reviewed_at: Optional[NaiveDatetime] = None
    faculty_reviewed_by: Optional[int] = None
    title: str = ""            # Professor, Associate Professor, ...
    research: str = ""         # professors: research interests, comma-separated (public)
    lab_name: str = ""         # professors: lab or research group name (public)
    lab_url: str = ""          # professors: lab website (public, https)
    orcid: str = ""            # professors: ORCID link (public); Google Scholar uses the "scholar" field
    email_pref: str = "off"    # notification emails: off / daily (one digest a day) / instant
    project_alerts: str = Field(default="weekly", sa_column_kwargs={"server_default": "weekly"})
    faculty_checked_at: Optional[NaiveDatetime] = None   # autoverify.py: last periodic re-check of a verified professor
    faculty_recheck_misses: int = 0                       # consecutive re-checks where the official source no longer listed them
    mfa_secret: str = ""        # sealed TOTP secret (mfa.py); "" = no authenticator set up
    mfa_on: bool = False
    mfa_last_step: int = 0      # the last accepted 30-second step (a code is accepted once: no replay)
    mfa_recovery: str = ""      # JSON list of salted SHA-256 hashes of unused recovery codes (the codes themselves are shown once, never stored)
    mfa_fails: int = 0          # wrong codes in a row; MFA_LOCK_AFTER of them lock code entry for MFA_LOCK_MIN minutes
    mfa_locked_until: Optional[NaiveDatetime] = None
    school_email: str = ""      # a second, university address a student confirmed with a code (account email stays as it is)
    school_email_ok: bool = False
    school_email_at: Optional[NaiveDatetime] = None   # new projects that match their skills (alerts.py): off / instant / weekly
    lang: str = ""             # interface language chosen in the profile menu: en / zh ("" = not chosen yet)
    competitions: str = ""    # one per line: competitions they entered (public)
    past_projects: str = ""   # one per line: projects they built (public)
    awards: str = ""          # one per line: awards and honours (public)
    password_hash: str = ""   # salted scrypt hash; "" for accounts made before passwords (they set one through a link)
    email_verified: bool = False
    checklist_from: Optional[NaiveDatetime] = None   # practice reset: the Getting started list only counts projects and positions posted after this
    avatar_v: int = 0          # 0 = no photo; otherwise bumped on every upload so browsers fetch the new one
    banned: bool = False
    student_status: str = Field(default="", sa_column_kwargs={"server_default": ""})   # student verification: "" (never started) / pending / needs_review / action_required / verified / rejected / expired / revoked (studentverify.py)
    verify_expires_at: Optional[NaiveDatetime] = None   # when a document-verified student badge runs out (renewal rule per institution)
    open_to_join: bool = Field(default=False, sa_column_kwargs={"server_default": text("false")})   # listed in Find teammates (verified students only)
    origin: str = Field(default="real", sa_column_kwargs={"server_default": "real"})   # real / seed (sample content we posted) / demo (presentation accounts): only real counts in impact numbers
    verified_at: NaiveDatetime = Field(default_factory=datetime.utcnow)
    created: NaiveDatetime = Field(default_factory=datetime.utcnow)

class FacultyAudit(SQLModel, table=True):   # admin-only: every change to a professor's verification, never edited or deleted
    id: Optional[int] = Field(default=None, primary_key=True)
    user_id: int = Field(index=True)
    actor_id: Optional[int] = None   # None = the automatic check, otherwise the person (the applicant or an admin)
    action: str                      # applied / resubmitted / email_verified / auto_check / approved / rejected / more_info / suspended / reinstated
    status_from: str = ""
    status_to: str = ""
    reason: str = ""
    created: NaiveDatetime = Field(default_factory=datetime.utcnow)

class SignupLog(SQLModel, table=True):   # admin-only audit trail
    id: Optional[int] = Field(default=None, primary_key=True)
    email: str
    ip: str
    allowed: bool
    at: NaiveDatetime = Field(default_factory=datetime.utcnow)

class Competition(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    title: str
    url: str = Field(unique=True)
    source: str = ""
    deadline: str = ""
    needs_review: bool = True
    category: str = "Other"
    description: str = ""
    verified_at: Optional[NaiveDatetime] = None   # when an admin last checked it against the official site
    online: bool = False          # can be entered entirely online (shown under the "Online" filter)
    online_checked: bool = False  # the scraper has looked at the page for this

PROJECT_KINDS = ["Competition", "Startup", "Research", "Side project", "Club or event", "Other"]

class Project(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    owner_id: int = Field(foreign_key="user.id")
    title: str
    description: str = ""
    competition_id: Optional[int] = Field(default=None, foreign_key="competition.id")
    kind: str = ""        # one of PROJECT_KINDS; "" on old rows (shown as Competition or Side project)
    category: str = ""    # Startup: one of guide.STARTUP_CATEGORIES; Research: one of guide.RESEARCH_FIELDS
    stage: str = ""       # Startup only: Idea / Prototype / Early users / Revenue
    tagline: str = ""     # Startup pitch (used on the project page and the one-pager)
    problem: str = ""
    audience: str = ""    # who has the problem
    solution: str = ""
    objectives: str = ""  # Research only: research objectives, methodology and expected outcomes
    methodology: str = ""
    outcomes: str = ""
    progress: str = ""    # what the team has done so far, one item per line
    needs: str = ""       # what the team needs (people, help)
    metrics: str = ""     # up to 3 lines "12 | stall owners interviewed"
    tags: str = ""        # "Website:blue,Robotics:orange" (name:colour), at most 6
    event_name: str = ""  # Competition not on the site's list, or the club / event name
    links: str = ""       # JSON list of {label, url, team}: repo, Trello, timeline...; team=True means only the team sees it
    hours_per_week: int = 4
    deadline: str = ""
    status: str = "open"      # open / closed / completed (the lead marked it done; see Contribution)
    origin: str = Field(default="real", sa_column_kwargs={"server_default": "real"})      # real / seed / demo, as on User; set from a reviewed id list, never from the title
    # Research projects only (see eligibility.py): "student" = student-led, open to students of every university;
    # "advisor" = professor-led, only students of institution_id may join; "review" = an older record nobody has
    # classified yet (open, listed for admins). Chosen explicitly on the form, never inferred from the owner or title.
    research_mode: str = Field(default="", sa_column_kwargs={"server_default": ""})
    institution_id: Optional[int] = Field(default=None, foreign_key="institution.id")
    created: NaiveDatetime = Field(default_factory=datetime.utcnow)
    completed_at: Optional[NaiveDatetime] = None
    wrapup_at: Optional[NaiveDatetime] = None   # journey.py: "every milestone is done, record the outcome" prompt sent

class Role(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    project_id: int = Field(foreign_key="project.id")
    name: str
    skills: str = ""          # must-have skills (tags, used for matching)
    nice_skills: str = Field(default="", sa_column_kwargs={"server_default": ""})     # nice-to-have skills (tags): only break ties, never make up for a missing must-have
    filled: bool = False
    advisor: bool = False     # a seat for a professor or mentor; accepted advisors can leave remarks
    about: str = ""           # what this person will do
    must: str = ""            # requirements, one per line
    nice: str = ""            # nice to have, one per line
    years: int = 0            # minimum years of experience (0 = none asked)
    years_in: str = ""        # ... in what, e.g. "Rust"
    beginner: Optional[bool] = False   # "No prior experience required": beginners are welcome (older rows: NULL = no)

class Application(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    role_id: int = Field(foreign_key="role.id")
    user_id: int = Field(foreign_key="user.id")
    message: str = ""
    status: str = "pending"   # pending / accepted / rejected / closed (seat filled by someone else) / withdrawn / expired (no answer in 14 days, lifecycle.py)
    at: NaiveDatetime = Field(default_factory=datetime.utcnow)
    decided_at: Optional[NaiveDatetime] = None    # when the lead accepted or rejected it (response history)
    reminded_at: Optional[NaiveDatetime] = None   # lifecycle.py: the 3-day reminder to the lead went out
    warned_at: Optional[NaiveDatetime] = None     # lifecycle.py: the "expires in 2 days" warning went out
    expired_at: Optional[NaiveDatetime] = None    # lifecycle.py: expired (never a rejection)

class Report(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    reporter_id: int
    target_user_id: int
    reason: str
    kind: str = "user"       # user / post / comment
    target_id: int = 0
    resolved: bool = False
    at: NaiveDatetime = Field(default_factory=datetime.utcnow)

class Post(SQLModel, table=True):       # Discuss: a thread
    id: Optional[int] = Field(default=None, primary_key=True)
    author_id: int = Field(foreign_key="user.id", index=True)
    topic: str = "General"
    title: str
    body: str = ""
    hidden: bool = False
    project_id: Optional[int] = Field(default=None, index=True)   # optional: a public discussion about this project
    created: NaiveDatetime = Field(default_factory=datetime.utcnow)

class Comment(SQLModel, table=True):    # Discuss: a reply (parent_id = another comment, or empty for top level)
    id: Optional[int] = Field(default=None, primary_key=True)
    post_id: int = Field(foreign_key="post.id", index=True)
    author_id: int = Field(foreign_key="user.id", index=True)
    parent_id: Optional[int] = None
    body: str
    hidden: bool = False
    created: NaiveDatetime = Field(default_factory=datetime.utcnow)

class Vote(SQLModel, table=True):       # +1 / -1, one per user per post or comment
    id: Optional[int] = Field(default=None, primary_key=True)
    user_id: int = Field(index=True)
    kind: str                           # "post" or "comment"
    target_id: int = Field(index=True)
    value: int

class SourcePage(SQLModel, table=True):   # announcement pages the scraper scans, managed from the admin page
    id: Optional[int] = Field(default=None, primary_key=True)
    url: str = Field(unique=True)
    active: bool = True

class ScrapeSeen(SQLModel, table=True):   # competition pages the scraper already opened (kept or skipped), so each is fetched once
    id: Optional[int] = Field(default=None, primary_key=True)
    url: str = Field(unique=True)
    kept: bool = False
    at: NaiveDatetime = Field(default_factory=datetime.utcnow)

class ScrapeLog(SQLModel, table=True):    # health of each scraper source
    id: Optional[int] = Field(default=None, primary_key=True)
    source: str
    count: int = 0
    error: str = ""
    at: NaiveDatetime = Field(default_factory=datetime.utcnow)

FEEDBACK_CATEGORIES = ["Research direction", "Methodology", "Technical", "Literature review", "General"]
FEEDBACK_PRIORITIES = ["High", "Normal", "Low"]

class Remark(SQLModel, table=True):     # research supervision: a feedback thread on a project, or a reply in one
    id: Optional[int] = Field(default=None, primary_key=True)
    project_id: int = Field(foreign_key="project.id", index=True)
    author_id: int = Field(foreign_key="user.id")
    body: str
    public: bool = False      # False: only the team, advisors and admins see it (only advisor feedback can be public)
    kind: str = "feedback"    # feedback (advisor starts it) / request (team asks for feedback) / reply
    parent_id: Optional[int] = Field(default=None, index=True)   # the thread a reply belongs to
    category: str = "General" # one of FEEDBACK_CATEGORIES (threads only)
    priority: str = "Normal"  # one of FEEDBACK_PRIORITIES (threads only)
    status: str = "open"      # legacy two-value status, kept in step with `state` (open / resolved)
    state: str = "open"       # feedback: open / in_progress / submitted / resolved / reopened · questions: open / resolved
    doc_id: Optional[int] = Field(default=None, index=True)       # feedback written on a research document...
    version_id: Optional[int] = Field(default=None, index=True)   # ...and on this exact version of it
    anchor: str = ""          # where in the document: a page, section or quoted words
    fixed_in_version_id: Optional[int] = None                     # the version the team says fixes it
    resolved_by: int = 0
    resolved_at: Optional[NaiveDatetime] = None
    deleted_at: Optional[NaiveDatetime] = None                    # soft delete: the thread and others' replies stay
    resources: str = ""       # suggested papers and links, one per line
    last_at: NaiveDatetime = Field(default_factory=datetime.utcnow)   # threads: time of the newest message
    last_by: int = 0          # threads: who wrote the newest message
    created: NaiveDatetime = Field(default_factory=datetime.utcnow)

class Milestone(SQLModel, table=True):  # research progress: a step the team plans, ticked off when done
    id: Optional[int] = Field(default=None, primary_key=True)
    project_id: int = Field(foreign_key="project.id", index=True)
    title: str
    due: str = ""             # YYYY-MM-DD or empty
    done: bool = False
    done_at: Optional[NaiveDatetime] = None
    created_by: int = 0
    created: NaiveDatetime = Field(default_factory=datetime.utcnow)
    owner_id: int = 0                             # who on the team owns it (0: nobody named)
    soon_at: Optional[NaiveDatetime] = None       # "due in 2 days" reminder sent (journey.py)
    late_at: Optional[NaiveDatetime] = None       # overdue notice sent

class Opening(SQLModel, table=True):    # a research position a professor offers to undergraduates
    id: Optional[int] = Field(default=None, primary_key=True)
    owner_id: int = Field(foreign_key="user.id", index=True)
    title: str
    description: str = ""
    skills: str = ""          # comma-separated
    requirements: str = ""    # one per line
    hours: str = ""           # e.g. "8-10"
    positions: int = 1
    deadline: str = ""        # YYYY-MM-DD or empty
    process: str = ""         # how to apply and what happens next
    status: str = "open"      # open / closed
    institution_id: Optional[int] = Field(default=None, foreign_key="institution.id")   # the professor's university for this position: only its students may apply
    created: NaiveDatetime = Field(default_factory=datetime.utcnow)

class OpeningApp(SQLModel, table=True): # a student's application for a research position
    id: Optional[int] = Field(default=None, primary_key=True)
    opening_id: int = Field(foreign_key="opening.id", index=True)
    user_id: int = Field(foreign_key="user.id", index=True)
    message: str = ""
    status: str = "pending"   # pending / accepted / rejected / closed (positions filled) / withdrawn / expired
    at: NaiveDatetime = Field(default_factory=datetime.utcnow)
    decided_at: Optional[NaiveDatetime] = None
    reminded_at: Optional[NaiveDatetime] = None
    warned_at: Optional[NaiveDatetime] = None
    expired_at: Optional[NaiveDatetime] = None

class Program(SQLModel, table=True):    # funding and incubation programs on /funding, editable by admins
    id: Optional[int] = Field(default=None, primary_key=True)
    key: str = Field(unique=True)
    name: str
    org: str = ""
    url: str = ""
    for_kind: str = "Startup"   # Startup / Research / Any
    amount: str = ""
    who: str = ""
    next_deadline: str = ""     # YYYY-MM-DD once the call is announced
    deadline_note: str = ""     # shown when there is no date yet
    min_members: int = 0
    needs_advisor: bool = False
    categories: str = ""        # comma-separated project categories it suits; empty = any
    self_checks: str = ""       # "|"-separated things the team must check themselves
    sort: int = 0
    active: bool = True
    verified_at: Optional[NaiveDatetime] = None   # when an admin last checked it against the official call
    checked_at: Optional[NaiveDatetime] = None    # when the daily check last opened the official page
    check_status: str = ""    # "" / ok / changed / unreachable
    check_note: str = ""
    page_hash: str = ""       # to notice when the official page changes
    deadline_source: str = "" # "" / auto (read from the official page) / admin (typed by an admin; the check never overwrites it)

class Avatar(SQLModel, table=True):     # profile photo: a small square WebP, kept in the database so it survives redeploys
    user_id: int = Field(foreign_key="user.id", primary_key=True)
    data: bytes = Field(sa_column=Column(LargeBinary, nullable=False))

class AuthToken(SQLModel, table=True):  # one-time links: email verification and password reset (only a hash is stored)
    id: Optional[int] = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="user.id", index=True)
    kind: str                 # verify / reset
    token_hash: str = Field(unique=True, index=True)
    expires: NaiveDatetime
    used: bool = False


REMARK_STATES = ["open", "in_progress", "submitted", "resolved", "reopened"]

class RemarkEvent(SQLModel, table=True):     # every status change of a feedback thread: who, when, why, which version
    id: Optional[int] = Field(default=None, primary_key=True)
    remark_id: int = Field(index=True)
    actor_id: int = 0
    from_state: str = ""
    to_state: str = ""
    version_id: Optional[int] = None
    note: str = ""
    created: NaiveDatetime = Field(default_factory=datetime.utcnow)

class Notification(SQLModel, table=True):    # the bell: one row per person per event
    id: Optional[int] = Field(default=None, primary_key=True)
    user_id: int = Field(index=True)
    kind: str = ""
    project_id: Optional[int] = Field(default=None, index=True)
    link: str = ""            # a page on this site (never a file)
    text: str = ""
    read_at: Optional[NaiveDatetime] = None
    emailed_at: Optional[NaiveDatetime] = None
    created: NaiveDatetime = Field(default_factory=datetime.utcnow)

DOC_KINDS = ["Proposal", "Literature review", "Dataset", "Presentation", "Paper", "Other"]
DOC_VISIBILITY = ["team", "public", "private"]

class ResearchDoc(SQLModel, table=True):     # a research document of a project; its files are DocVersions
    __tablename__ = "research_doc"
    id: Optional[int] = Field(default=None, primary_key=True)
    project_id: int = Field(foreign_key="project.id", index=True)
    created_by: int = Field(foreign_key="user.id")
    title: str
    kind: str = "Other"
    visibility: str = "team"  # private (only the uploader) / team (team + advisors) / public (anyone logged in)
    public_version_id: Optional[int] = None   # the ONE version outsiders may open when public
    archived: bool = False
    created: NaiveDatetime = Field(default_factory=datetime.utcnow)

class DocVersion(SQLModel, table=True):      # one uploaded file; never replaced or edited
    __tablename__ = "doc_version"
    __table_args__ = (UniqueConstraint("doc_id", "number", name="uq_doc_version_number"),)
    id: Optional[int] = Field(default=None, primary_key=True)
    doc_id: int = Field(foreign_key="research_doc.id", index=True)
    number: int
    uploaded_by: int = Field(foreign_key="user.id")
    storage_key: str
    filename: str
    mime: str
    ext: str = ""
    size_bytes: int = 0
    sha256: str = ""
    note: str = ""            # "What changed"
    text_excerpt: str = Field(default="", sa_column=Column(Text, default=""))   # extracted text for the compare view
    superseded: bool = False
    deleted_at: Optional[NaiveDatetime] = None
    created: NaiveDatetime = Field(default_factory=datetime.utcnow)

class ReviewRequest(SQLModel, table=True):   # "please review v2", sent to every accepted advisor
    __tablename__ = "review_request"
    id: Optional[int] = Field(default=None, primary_key=True)
    doc_id: int = Field(index=True)
    version_id: int = Field(index=True)
    requested_by: int = 0
    message: str = ""
    status: str = "waiting"   # waiting / done / withdrawn
    done_by: int = 0
    created: NaiveDatetime = Field(default_factory=datetime.utcnow)
    closed_at: Optional[NaiveDatetime] = None

class VersionAddresses(SQLModel, table=True):  # "v2 addresses remark 14", with the student's note
    __tablename__ = "version_addresses"
    id: Optional[int] = Field(default=None, primary_key=True)
    version_id: int = Field(index=True)
    remark_id: int = Field(index=True)
    note: str = ""

class SavedItem(SQLModel, table=True):       # a bookmark: a competition or project someone saved for later
    __tablename__ = "saved_item"
    __table_args__ = (UniqueConstraint("user_id", "kind", "item_id", name="uq_saved_item"),)
    id: Optional[int] = Field(default=None, primary_key=True)
    user_id: int = Field(index=True)
    kind: str                 # competition / project / program
    item_id: int
    status: str = ""          # application tracking for opportunities: "" / planning / applied / accepted / not_selected
    created: NaiveDatetime = Field(default_factory=datetime.utcnow)


class Contribution(SQLModel, table=True):   # one person's part in a completed project: written by the lead, confirmed by the person
    __table_args__ = (UniqueConstraint("project_id", "user_id", name="uq_contribution_project_user"),)
    id: Optional[int] = Field(default=None, primary_key=True)
    project_id: int = Field(foreign_key="project.id", index=True)
    user_id: int = Field(foreign_key="user.id", index=True)
    role_name: str = ""        # the seat they held ("Project lead" for the lead)
    skills: str = ""           # the seat's skills when the project was completed
    note: str = ""             # the lead's short description of what they did
    is_lead: bool = False
    lead_status: str = "confirmed"   # confirmed / not_included (the lead says they did not take part)
    member_status: str = "pending"   # pending / confirmed / disputed (the person's answer)
    member_note: str = ""      # why they disagree
    admin_status: str = ""     # "" / verified (an admin checked the evidence) / upheld_member / upheld_lead (a dispute decided)
    joined_at: Optional[NaiveDatetime] = None
    decided_by: int = 0
    decided_at: Optional[NaiveDatetime] = None
    created: NaiveDatetime = Field(default_factory=datetime.utcnow)

class Endorsement(SQLModel, table=True):   # a teammate vouches for one strength after a completed project; never negative, never a score
    __table_args__ = (UniqueConstraint("project_id", "from_id", "to_id", "tag", name="uq_endorsement"),)
    id: Optional[int] = Field(default=None, primary_key=True)
    project_id: int = Field(foreign_key="project.id", index=True)
    from_id: int = Field(foreign_key="user.id", index=True)
    to_id: int = Field(foreign_key="user.id", index=True)
    tag: str                   # "q:reliable" (a fixed quality) or "s:python" (a skill from their seat)
    created: NaiveDatetime = Field(default_factory=datetime.utcnow)


class Invitation(SQLModel, table=True):   # a project lead invites a student to one open seat (see invites.py)
    __table_args__ = (UniqueConstraint("role_id", "user_id", name="uq_invitation_seat_person"),)   # once per person per seat, ever
    id: Optional[int] = Field(default=None, primary_key=True)
    role_id: int = Field(foreign_key="role.id", index=True)
    project_id: int = Field(foreign_key="project.id", index=True)
    user_id: int = Field(foreign_key="user.id", index=True)     # who is invited
    from_id: int = Field(foreign_key="user.id", index=True)     # who invited (the lead or an admin)
    message: str = ""
    status: str = "pending"    # pending / accepted / declined / closed (seat filled or project closed) / withdrawn
    at: NaiveDatetime = Field(default_factory=datetime.utcnow)
    decided_at: Optional[NaiveDatetime] = None

class CandidateDismiss(SQLModel, table=True):   # a lead's "not now" on a suggested teammate: kept off that project's list
    __tablename__ = "candidate_dismiss"
    __table_args__ = (UniqueConstraint("project_id", "user_id", name="uq_candidate_dismiss"),)
    id: Optional[int] = Field(default=None, primary_key=True)
    project_id: int = Field(foreign_key="project.id", index=True)
    user_id: int = Field(foreign_key="user.id", index=True)
    by_id: int = Field(foreign_key="user.id")
    at: NaiveDatetime = Field(default_factory=datetime.utcnow)

class Block(SQLModel, table=True):   # blocker never sees invitations, applications or candidates involving blocked (both ways)
    __table_args__ = (UniqueConstraint("blocker_id", "blocked_id", name="uq_block_pair"),)
    id: Optional[int] = Field(default=None, primary_key=True)
    blocker_id: int = Field(foreign_key="user.id", index=True)
    blocked_id: int = Field(foreign_key="user.id", index=True)
    at: NaiveDatetime = Field(default_factory=datetime.utcnow)


class StudentVerification(SQLModel, table=True):   # one uploaded proof of enrollment and its review (studentverify.py)
    id: Optional[int] = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="user.id", index=True)
    doc_type: str = ""          # student_card / enrollment_certificate / status_document / other
    storage_key: str = ""       # private bucket key; never shown in a page, email or URL; "" once deleted
    mime: str = ""
    size: int = 0
    state: str = "needs_review"   # needs_review / action_required / verified / rejected / revoked (decision on THIS document)
    reason: str = ""            # what the student is told (never who reviewed)
    reviewer_id: Optional[int] = None
    submitted_at: NaiveDatetime = Field(default_factory=datetime.utcnow)
    decided_at: Optional[NaiveDatetime] = None
    delete_after: Optional[NaiveDatetime] = None   # the original file is removed after this (14 days after approval, 30 after rejection)
    deleted_at: Optional[NaiveDatetime] = None
    auto_check: str = ""        # JSON from idcheck.check(): verdict + each check (no document text is kept)
    outcome: str = ""           # autoverify.py decision: pass / flag / reject ("" = decided before the engine existed)
    risk: int = 0               # 0-100 fraud-risk score (probabilistic signals only; never a reason to reject)
    signals: str = ""           # JSON: the deterministic reasons and risk signals behind the outcome
    phash: str = ""             # perceptual hash (64-bit dHash, hex) of the document image, for near-duplicate detection
    sha256: str = ""            # exact file hash
    appeal: str = ""            # the student's appeal text after an automatic rejection

class VerificationEvent(SQLModel, table=True):   # append-only log: every upload, view, decision and deletion
    id: Optional[int] = Field(default=None, primary_key=True)
    user_id: int = Field(index=True)              # whose verification
    request_id: Optional[int] = Field(default=None, index=True)
    actor_id: Optional[int] = None                # who did it (the student, an admin, or None for the daily job)
    action: str                                   # submitted / viewed / approved / rejected / action_required / revoked / expired / deleted
    note: str = ""
    at: NaiveDatetime = Field(default_factory=datetime.utcnow)


# ---------- multi-university foundation (academics.py) ----------
class Institution(SQLModel, table=True):   # a recognized Taiwanese higher-education institution (MOE directory)
    id: Optional[int] = Field(default=None, primary_key=True)
    moe_code: str = Field(index=True, unique=True)   # the Ministry of Education school code, e.g. "0002"
    name_zh: str
    name_en: str = ""          # filled only from the school's own official English name; "" = not checked yet
    en_source: str = ""        # where name_en was confirmed
    public: bool = True
    system: str = ""           # general / technological / teachers (MOE 體系別)
    city: str = ""
    website: str = ""
    source_url: str = ""       # the official dataset this row came from
    source_year: str = ""      # MOE academic year of that dataset, e.g. "115"
    checked_at: Optional[NaiveDatetime] = None
    active: bool = True
    renewal_mmdd: str = ""     # when student badges renew each year (MM-DD); "" = the site default
    catalog: str = ""          # "nthu" when a reviewed department catalog exists (departments.json); "" = departments typed by students
    en_status: str = ""        # "verified" / "needs_review" (kept as published, casing or wording looks odd) / "" not checked
    aliases: str = ""          # space-separated search abbreviations, only from a source (e.g. the school's own web domain: NTU)
    directory_url: str = ""    # the school's own list of departments, when it was found
    intl_url: str = ""         # the school's own international admissions page, when it was found

class InstitutionDomain(SQLModel, table=True):   # email domains confirmed from the institution's own pages (never "any .edu.tw")
    id: Optional[int] = Field(default=None, primary_key=True)
    institution_id: int = Field(foreign_key="institution.id", index=True)
    domain: str = Field(index=True)
    audience: str = "both"     # student / staff / both
    source_url: str = ""
    active: bool = Field(default=True, sa_column_kwargs={"server_default": text("true")})   # an admin can switch a domain off; rows are never deleted
    added_by: Optional[int] = None   # None = loaded from a reviewed data file; otherwise the admin who added it
    note: str = ""
    created: Optional[NaiveDatetime] = Field(default_factory=datetime.utcnow)

class StudentIdRule(SQLModel, table=True):   # a documented student-number format; no rule = manual review, never rejection
    id: Optional[int] = Field(default=None, primary_key=True)
    institution_id: int = Field(foreign_key="institution.id", index=True)
    degree: str = ""           # "" = every degree level
    pattern: str               # a full-match regular expression
    example: str = ""
    source_url: str = ""

class AcademicUnit(SQLModel, table=True):   # an official department, graduate institute or degree programme of one institution
    id: Optional[int] = Field(default=None, primary_key=True)
    institution_id: int = Field(foreign_key="institution.id", index=True)
    unit_code: str = Field(index=True)   # the MOE unit code (系所代碼); unique within an institution
    college_zh: str = ""       # college or faculty as the MOE list names it
    college_en: str = ""
    name_zh: str
    name_en: str = ""          # English name; where it came from is en_status + en_source
    en_status: str = ""        # "verified" (school's own English page or an MOE list), "team" (checked by the team),
                               # "translated" (our translation, data/sources/units_en/glossary.tsv), "needs_review", "" (none)
    en_source: str = ""
    kind: str = "department"   # department / institute / program / other
    source_url: str = ""
    source_year: str = ""
    active: bool = True        # never deleted: a unit missing from a newer list is only marked inactive by a person


class DataVersion(SQLModel, table=True):   # which versioned data update has run on this database (academics.refresh_units)
    key: str = Field(primary_key=True)
    version: str = ""
    applied_at: NaiveDatetime = Field(default_factory=datetime.utcnow)
    summary: str = ""          # counts logged at the time, for admins


class Affiliation(SQLModel, table=True):   # a person's academic home; past ones are kept with current = False
    id: Optional[int] = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="user.id", index=True)
    institution_id: int = Field(foreign_key="institution.id", index=True)
    unit_key: str = ""         # NTHU department id from departments.json (e.g. "eecs-cs"), or "moe:<unit code>" for an official unit of another school; "" = typed
    unit_text: str = ""        # department as the person typed it (schools without a reviewed catalog)
    degree: str = ""           # bachelor / master / phd ("" for staff)
    student_id: str = ""       # exactly as typed (only trimmed)
    sid_norm: str = Field(default="", index=True)   # upper-case, no spaces: uniqueness is per institution
    kind: str = "student"      # student / professor / researcher
    current: bool = True
    review: str = ""           # "" ok / "id_format" no documented rule for this school / "unit" department typed, not checked
    created: NaiveDatetime = Field(default_factory=datetime.utcnow)

class Embedding(SQLModel, table=True):   # MiniLM vectors for matching (semantic.py): seats, profiles, skill names. Derived data only:
    # it can be emptied at any time and rebuilt with `python -m app.semantic backfill --apply`; nothing else depends on it.
    id: Optional[int] = Field(default=None, primary_key=True)
    kind: str = Field(index=True)       # "user" | "role" | "skill"
    ref: str = Field(index=True)        # user id, role id, or the canonical skill name
    model: str = ""                     # encoder.MODEL_ID: vectors of another model are ignored, never mixed
    text_hash: str = ""                 # sha1 of the text that was encoded: a changed profile or seat is never matched on an old vector
    vec: bytes = Field(sa_column=Column(LargeBinary, nullable=False))   # 384 float32, L2-normalised
    updated: NaiveDatetime = Field(default_factory=datetime.utcnow)


class DomainEvent(SQLModel, table=True):   # admin-only, append-only: every change to the reviewed university email domains
    id: Optional[int] = Field(default=None, primary_key=True)
    institution_id: int = Field(index=True)
    domain: str
    action: str                      # added / disabled / enabled / audience
    actor_id: Optional[int] = None
    note: str = ""
    created: NaiveDatetime = Field(default_factory=datetime.utcnow)


class ProjectAlert(SQLModel, table=True):   # alerts.py: one row per person per project they were told about (never twice)
    __tablename__ = "project_alert"
    __table_args__ = (UniqueConstraint("user_id", "project_id", name="uq_project_alert"),)
    id: Optional[int] = Field(default=None, primary_key=True)
    user_id: int = Field(index=True)
    project_id: int = Field(index=True)
    role_id: Optional[int] = None    # the seat whose must-have skills they cover
    mode: str = "instant"            # instant / weekly
    sent_at: Optional[NaiveDatetime] = None   # weekly: when the digest went out
    created: NaiveDatetime = Field(default_factory=datetime.utcnow)


class TeamTask(SQLModel, table=True):   # workspace.py: the team's shared checklist (team, advisors and admins only)
    __tablename__ = "team_task"
    id: Optional[int] = Field(default=None, primary_key=True)
    project_id: int = Field(foreign_key="project.id", index=True)
    title: str
    done: bool = False
    created_by: int = 0
    done_by: int = 0
    done_at: Optional[NaiveDatetime] = None
    created: NaiveDatetime = Field(default_factory=datetime.utcnow)


class SiteSetting(SQLModel, table=True):   # small admin switches (e.g. hide_examples)
    __tablename__ = "site_setting"
    key: str = Field(primary_key=True)
    value: str = ""
    updated_by: Optional[int] = None
    updated: NaiveDatetime = Field(default_factory=datetime.utcnow)


class VerifyProfile(SQLModel, table=True):   # autoverify.py: one university's verification configuration (the "university intelligence" registry)
    __tablename__ = "verify_profile"
    institution_id: int = Field(primary_key=True)
    student_methods: str = "document"   # comma list of what this university supports: document, email, qr, sso
    doc_keywords: str = ""     # JSON {doc_type: [words that this university's official template always prints]}; "" = not configured
    qr_hosts: str = ""         # newline list of reviewed hosts that official QR codes on its documents point to
    sso: str = "none"          # none / planned / live (only "live" after a tested integration)
    faculty_dirs: str = ""     # newline list of reviewed official faculty-directory URLs (must be on its reviewed domains)
    auto_student: bool = True  # kill switch: automatic approval of student documents for this university
    auto_prof: bool = True     # kill switch: automatic approval of professors for this university
    audit_rate: int = 10       # % of automatic approvals sampled for a post-approval audit (more when uncorroborated)
    paused_reason: str = ""
    paused_at: Optional[NaiveDatetime] = None
    sources: str = ""          # where each setting was confirmed (links)
    validated_at: Optional[NaiveDatetime] = None   # when an admin last reviewed this profile
    health: str = ""           # JSON: last health check of its integrations (faculty directories, QR hosts)
    health_at: Optional[NaiveDatetime] = None
    updated_by: Optional[int] = None


class VerifyCase(SQLModel, table=True):   # autoverify.py: the admin exception queue besides flagged documents
    __tablename__ = "verify_case"
    id: Optional[int] = Field(default=None, primary_key=True)
    kind: str = Field(index=True)    # audit / appeal / prof_recheck / integration / paused / duplicate / fraud
    user_id: Optional[int] = Field(default=None, index=True)
    institution_id: Optional[int] = None
    ref_id: Optional[int] = None     # StudentVerification id, when it is about one document
    reasons: str = ""                # JSON list of plain-language reasons shown to admins
    status: str = Field(default="open", index=True)   # open / closed
    outcome: str = ""                # audit: confirmed / overturned; appeal: upheld / overturned; others: resolved
    note: str = ""
    created: NaiveDatetime = Field(default_factory=datetime.utcnow)
    closed_at: Optional[NaiveDatetime] = None
    closed_by: Optional[int] = None
