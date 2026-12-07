"""客流周刊停刊交接 — the cessation/handover layer on top of privacydesk.

This module is the *handover* story for the reading-room engine.  It does not
replace the privacy accounting or the published-table machinery; it composes
them into the operations a weekly that stops publication actually needs.

Scenario glossary (Chinese ops vocabulary -> this module)
---------------------------------------------------------
客流周刊 / 已预订栏目   : the retirement application's booked columns
                         (``ColumnRequest``) and the claimable manifest
                         (``ColumnManifest``) built from what is really published.
统计台                  : the existing ``QueryDesk`` + ``CheckinCatalog``.
已承认的发布            : a release persisted in the ledger (``QueryDesk`` only
                         exposes ``existing_table`` for committed tables).
约定时段的实际切片      : cells of a published table; ``PublishedTable.compose``
                         is the single capability probe and raises
                         ``TableDoesNotSupport`` for a slice the table never had.
同一发布重取            : composing a slice or re-delivering an exhibit traces to
                         the same ``release_id`` / fingerprint and costs no new
                         spend.  The material is born once, so a handover never
                         generates a second copy ("物料并未生成两份").
供稿处                  : ``SupplyOffice`` — accepts the retirement application
                         and issues the manifest + sealed ``HandoverPackage``.
退休线路 / 旧号         : ``RetirementLine`` with number ``OLD_LINE_NO``; the
                         line is frozen at noon but its number stays the query
                         endpoint for the real transition arrangement.
订户刊号                : ``Subscriber.no`` (e.g. ``KH-1001``); every migration
                         record is keyed and queried by this number.
接刊馆 / 接刊处         : ``ReceivingVenue`` + ``IntakeDesk``.  Intake acts
                         *only* against a ``HandoverPackage`` ("只凭交接领件")
                         and audits, per order:
                           1. the continuous sold-issue period
                              (``Subscriber.issues`` — every sold 期次),
                           2. the region license (home or 跨区/cross-region),
                           3. the remaining column quota (可接栏目名额).
真实号码                : ``ReceivingVenue.receive_no`` and the account the
                         venue allocates in its own registry; migrated orders
                         land there, never at a placeholder.
不能双送                : migration is idempotent per 刊号 and the handover-day
                         first draft is recorded once per migrated order.
不能默默砍掉已售期次    : every ``SoldIssue`` ends in exactly one terminal
                         disposition — venue handover, old-line reprise of an
                         existing slice, or a recorded credit/refund note.
交接日中午              : ``HANDOVER_NOON`` — the freeze and confirmation cutoff.
首次交稿                : ``FirstSubmission`` — the handover-day first draft,
                         performed by the venue's authorised actor and backed by
                         a real re-composed exhibit of the same publication.

Strategy chosen (one of the two offered)
-----------------------------------------
**Freeze-and-lock (按期冻结旧线路 + 先锁少数已选定栏目).**  At ``HANDOVER_NOON``
the old line freezes and a small set of manifest-backed columns is locked, so
the afternoon run is ordinary and finishes.  Subscribers that confirmed a
receiving venue before the deadline are migrated through the full audit.  The
few subscribers still unconfirmed are *not* guessed into a venue: their sold
obligations open as ``pending`` records and are resolved by explicit
``adjudicate_*`` judgments (reprise from the same publication, credit for a
slice that was never published, or a fully-audited later assignment to a
venue).  The brief dual-station window that would accept late confirmations
automatically is deliberately not run; the controlled adjudication channel is
what keeps the residual real obligations handled.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

from .core import Exhibit
from .query_desk import QueryDesk, TableDoesNotSupport

Slot = Tuple[int, str]

#: The handover day and the noon freeze / confirmation cutoff.
HANDOVER_DATE = "2026-12-07"
HANDOVER_NOON = f"{HANDOVER_DATE}T12:00"
#: The ordinary afternoon stable run and the handover-day first draft.
AFTERNOON_RUN = f"{HANDOVER_DATE}T14:30"
#: The retired line's number — the 旧号 subscribers keep querying.
OLD_LINE_NO = "KLZ-WEEKLY-01"

# Record statuses.
STATUS_PENDING = "pending_confirmation"
STATUS_MIGRATED = "migrated"
STATUS_REFUSED = "refused"
STATUS_ADJUDICATED = "adjudicated"

# Issue disposition states (every sold issue reaches one terminal state).
ISSUE_VENUE_HANDOVER = "venue_handover"          # slice exists; venue delivers via same publication
ISSUE_OLD_REPRISE = "old_line_reprise"           # adjudicated: old endpoint re-fetches the same slice
ISSUE_CREDIT = "credit_note"                     # no published slice: refund/credit obligation recorded
ISSUE_AWAITING = "awaiting_confirmation"
ISSUE_BLOCKED = "blocked"


class HandoverError(Exception):
    """Base class for handover-domain failures."""


class UnknownSubscriber(HandoverError):
    """No subscriber with the given 刊号 on the retired line."""


class NotAuthorized(HandoverError):
    """The actor is not the authorised side for that order/action."""


class IntakeRefused(HandoverError):
    """A venue audit rejected an order; ``reasons`` lists every failed check."""

    def __init__(self, subscriber_no: str, reasons: List[str]):
        self.subscriber_no = subscriber_no
        self.reasons = list(reasons)
        super().__init__(
            f"intake refused for {subscriber_no!r}: " + "; ".join(self.reasons)
        )


class QuotaExceeded(IntakeRefused):
    """The venue has used its 可接栏目名额 for new distinct columns."""


class LicenseMissing(IntakeRefused):
    """The venue holds no valid home/cross license for the subscriber region."""


# ---------------------------------------------------------------------------
# Domain records
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class RegionLicense:
    """A regional publishing license.  ``kind`` is ``home`` or ``cross``
    (the latter is the 跨区许可 that can be revoked independently)."""

    license_id: str
    venue_code: str
    region: str
    kind: str  # "home" | "cross"
    valid: bool = True


@dataclass(frozen=True)
class SoldIssue:
    """One already-sold 期次: the edition (``period``/``issue_no``), the
    booked column and the exact table cells (slices) that issue needs."""

    issue_no: str
    period: int
    column_id: str
    slots: Tuple[Slot, ...]

    def __post_init__(self) -> None:
        object.__setattr__(self, "slots", tuple(tuple(s) for s in self.slots))


@dataclass
class Subscriber:
    """A subscriber of the retired line, keyed by its 订户刊号 ``no``."""

    no: str
    name: str
    region: str
    issues: Tuple[SoldIssue, ...]
    confirmed_venue: Optional[str] = None
    confirmed_at: Optional[str] = None

    def confirmed_before(self, cutoff: str) -> bool:
        return (
            self.confirmed_venue is not None
            and self.confirmed_at is not None
            and self.confirmed_at <= cutoff
        )


@dataclass(frozen=True)
class ColumnRequest:
    """One booked column on the retirement application: which admitted table
    backs it and which slices (tuples of cells) the bookings promise."""

    column_id: str
    title: str
    release_key: str
    requested_slices: Tuple[Tuple[Slot, ...], ...]

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "requested_slices",
            tuple(tuple(tuple(s) for s in sl) for sl in self.requested_slices),
        )


@dataclass(frozen=True)
class HandoverApplication:
    """The retirement line's handover application to the 供稿处."""

    application_id: str
    line_no: str
    submitted_at: str
    columns: Tuple[ColumnRequest, ...]

    def column(self, column_id: str) -> Optional[ColumnRequest]:
        for col in self.columns:
            if col.column_id == column_id:
                return col
        return None


@dataclass(frozen=True)
class ClaimableSlice:
    """A requested slice that a real admitted table actually contains.

    ``exhibit`` is the public-only composed material; its ``lineage`` is the
    base release, so the handover can always re-fetch the identical material
    instead of producing a second copy.
    """

    column_id: str
    slots: Tuple[Slot, ...]
    exhibit: Exhibit

    @property
    def release_id(self) -> str:
        return self.exhibit.lineage


@dataclass
class ClaimableColumn:
    """One column of the 可领取栏目清单: the slices that really exist and the
    requested slices the table rejected (out of its published coverage)."""

    column_id: str
    title: str
    release_key: str
    release_id: Optional[str]
    slices: List[ClaimableSlice] = field(default_factory=list)
    rejected: List[Tuple[Tuple[Slot, ...], str]] = field(default_factory=list)

    @property
    def claimable(self) -> bool:
        return bool(self.slices)

    @property
    def rejected_slots(self) -> List[Tuple[Slot, ...]]:
        return [slots for slots, _reason in self.rejected]

    def slice_for(self, slots: Sequence[Slot]) -> Optional[ClaimableSlice]:
        wanted = tuple(tuple(s) for s in slots)
        for piece in self.slices:
            if piece.slots == wanted:
                return piece
        return None


@dataclass
class ColumnManifest:
    """The claimable column list issued by the SupplyOffice."""

    application_id: str
    line_no: str
    generated_at: str
    columns: List[ClaimableColumn]

    def column(self, column_id: str) -> Optional[ClaimableColumn]:
        for col in self.columns:
            if col.column_id == column_id:
                return col
        return None

    def require_column(self, column_id: str) -> ClaimableColumn:
        col = self.column(column_id)
        if col is None:
            raise HandoverError(f"manifest has no column {column_id!r}")
        return col


@dataclass(frozen=True)
class HandoverPackage:
    """The sealed handover piece an intake venue may act on.  Intake has no
    other path to migrate an order ("只凭交接领件")."""

    package_id: str
    application: HandoverApplication
    manifest: ColumnManifest
    locked_columns: Tuple[str, ...]
    deadline: str = HANDOVER_NOON

    def locks(self, column_id: str) -> bool:
        return column_id in self.locked_columns


@dataclass
class CreditNote:
    """A recorded obligation to refund/credit a sold issue whose slice was
    never actually published.  The sold issue is never dropped."""

    note_id: str
    subscriber_no: str
    issue_no: str
    column_id: str
    reason: str
    issued_at: str


@dataclass
class IssueDisposition:
    issue_no: str
    period: int
    column_id: str
    slots: Tuple[Slot, ...]
    state: str
    release_id: Optional[str] = None
    exhibit_id: Optional[str] = None
    note: str = ""


@dataclass
class FirstSubmission:
    """Evidence that the handover-day first draft was actually completed, by
    the authorised side, from a real publication."""

    subscriber_no: str
    venue_code: str
    actor: str
    at: str
    issue_no: str
    column_id: str
    release_id: str
    exhibit_id: str
    public_value: int
    fingerprint: str
    material: str = "same-publication-reprise"


@dataclass
class MigrationRecord:
    """The authoritative transition arrangement for one 刊号, kept at the
    retired line's old number."""

    subscriber_no: str
    old_line_no: str
    status: str
    region: str
    issues: List[IssueDisposition]
    created_at: str
    venue_code: Optional[str] = None
    destination_number: Optional[str] = None
    channel: str = "ordinary"  # "ordinary" | "adjudication"
    reasons: List[str] = field(default_factory=list)
    first_submission: Optional[FirstSubmission] = None
    history: List[dict] = field(default_factory=list)

    def issue(self, issue_no: str) -> Optional[IssueDisposition]:
        for item in self.issues:
            if item.issue_no == issue_no:
                return item
        return None

    def all_issues_accounted(self) -> bool:
        terminal = {
            ISSUE_VENUE_HANDOVER,
            ISSUE_OLD_REPRISE,
            ISSUE_CREDIT,
        }
        return all(item.state in terminal for item in self.issues)


class TransitionRegistry:
    """Append-audited, 刊号-keyed migration records living at the old line."""

    def __init__(self, line_no: str = OLD_LINE_NO):
        self.line_no = line_no
        self._records: Dict[str, MigrationRecord] = {}
        self.credit_notes: List[CreditNote] = []
        self.events: List[dict] = []
        self._credit_seq = 0

    def log(self, event: str, **fields) -> dict:
        entry = {"event": event, **fields}
        self.events.append(entry)
        return entry

    def put(self, record: MigrationRecord) -> None:
        self._records[record.subscriber_no] = record

    def get(self, subscriber_no: str) -> Optional[MigrationRecord]:
        return self._records.get(subscriber_no)

    def transition_for(self, subscriber_no: str) -> MigrationRecord:
        record = self._records.get(subscriber_no)
        if record is None:
            raise UnknownSubscriber(
                f"no migration record for 刊号 {subscriber_no!r} on old line "
                f"{self.line_no!r}"
            )
        return record

    def all_records(self) -> List[MigrationRecord]:
        return [self._records[k] for k in sorted(self._records)]

    def add_credit_note(self, subscriber_no: str, issue: SoldIssue,
                        reason: str, at: str) -> CreditNote:
        self._credit_seq += 1
        note = CreditNote(
            note_id=f"CN-{self._credit_seq:03d}",
            subscriber_no=subscriber_no,
            issue_no=issue.issue_no,
            column_id=issue.column_id,
            reason=reason,
            issued_at=at,
        )
        self.credit_notes.append(note)
        self.log("credit-note", note_id=note.note_id,
                 subscriber_no=subscriber_no, issue_no=issue.issue_no)
        return note

    def lookup_text(self, subscriber_no: str) -> str:
        """The answer a subscriber gets at the old number."""
        rec = self.transition_for(subscriber_no)
        lines = [
            f"旧号 {self.line_no} 过渡查询 · 订户刊号 {rec.subscriber_no} "
            f"({rec.region}): 状态={rec.status}"
        ]
        if rec.venue_code:
            lines.append(
                f"  接刊馆={rec.venue_code} 真实号码={rec.destination_number}"
                f"（渠道={rec.channel}）"
            )
        if rec.reasons:
            lines.append("  审核意见: " + "; ".join(rec.reasons))
        for item in rec.issues:
            extra = f" -> {item.release_id}" if item.release_id else ""
            lines.append(
                f"  期次 {item.issue_no} [{item.column_id}] {item.state}{extra}"
            )
        if rec.first_submission is not None:
            fs = rec.first_submission
            lines.append(
                f"  交接日首次交稿: {fs.at} by {fs.actor}（{fs.venue_code}）"
                f" 期次 {fs.issue_no} 物料={fs.exhibit_id}"
            )
        else:
            lines.append("  交接日首次交稿: 尚未完成")
        return "\n".join(lines)


class RetirementLine:
    """The retired subscription line (旧号).  It is frozen at the deadline but
    retains the transition registry so subscribers can still look up the real
    arrangement at the old number."""

    def __init__(self, line_no: str = OLD_LINE_NO):
        self.line_no = line_no
        self.registry = TransitionRegistry(line_no)
        self.subscribers: Dict[str, Subscriber] = {}
        self.frozen_at: Optional[str] = None

    def add_subscriber(self, subscriber: Subscriber) -> None:
        if subscriber.no in self.subscribers:
            raise ValueError(f"duplicate 刊号 {subscriber.no!r}")
        self.subscribers[subscriber.no] = subscriber

    def freeze(self, at: str = HANDOVER_NOON) -> None:
        if self.frozen_at is not None:
            raise HandoverError("old line is already frozen")
        self.frozen_at = at
        self.registry.log("line-frozen", line_no=self.line_no, at=at)

    def transition_for(self, subscriber_no: str) -> MigrationRecord:
        return self.registry.transition_for(subscriber_no)

    def lookup(self, subscriber_no: str) -> str:
        return self.registry.lookup_text(subscriber_no)


# ---------------------------------------------------------------------------
# 供稿处 — builds the claimable manifest from admitted publications
# ---------------------------------------------------------------------------


class SupplyOffice:
    """Accepts the retirement application and turns it into a claimable
    column list using only publications the stats desk has actually admitted
    (committed ledger records) and the tables' real slice cells."""

    def __init__(self, desk: QueryDesk, office_id: str = "supply-desk"):
        self.desk = desk
        self.office_id = office_id

    def build_manifest(self, application: HandoverApplication,
                       generated_at: str = HANDOVER_NOON) -> ColumnManifest:
        columns: List[ClaimableColumn] = []
        for req in application.columns:
            table = self.desk.existing_table(req.release_key)
            if table is None:
                # No admitted publication backs this column: nothing is
                # claimable and every promised slice is rejected, never faked.
                rejected = [
                    (tuple(sl), f"no admitted published table for key {req.release_key!r}")
                    for sl in req.requested_slices
                ]
                columns.append(ClaimableColumn(
                    column_id=req.column_id, title=req.title,
                    release_key=req.release_key, release_id=None,
                    slices=[], rejected=rejected,
                ))
                continue

            slices: List[ClaimableSlice] = []
            rejected: List[Tuple[Tuple[Slot, ...], str]] = []
            for wanted in req.requested_slices:
                try:
                    exhibit = table.compose(list(wanted))
                except TableDoesNotSupport as exc:
                    # The existing table's own out-of-range refusal, reused.
                    rejected.append((tuple(wanted), str(exc)))
                else:
                    slices.append(ClaimableSlice(
                        column_id=req.column_id, slots=tuple(wanted), exhibit=exhibit,
                    ))
            columns.append(ClaimableColumn(
                column_id=req.column_id, title=req.title,
                release_key=req.release_key,
                release_id=table.record.release_id,
                slices=slices, rejected=rejected,
            ))
        manifest = ColumnManifest(
            application_id=application.application_id,
            line_no=application.line_no, generated_at=generated_at, columns=columns,
        )
        return manifest

    def package(self, application: HandoverApplication,
               locked_columns: Sequence[str],
               deadline: str = HANDOVER_NOON,
               generated_at: Optional[str] = None) -> HandoverPackage:
        """Build the manifest and seal the package with the few locked columns."""
        manifest = self.build_manifest(application, generated_at or deadline)
        return HandoverPackage(
            package_id=f"PKG-{application.application_id}",
            application=application,
            manifest=manifest,
            locked_columns=tuple(locked_columns),
            deadline=deadline,
        )

    def compose_slice(self, column: ClaimableColumn,
                      slots: Sequence[Slot]) -> Exhibit:
        """Re-compose a claimable slice from the admitted table at delivery time.

        The returned exhibit is deterministic (same exhibit id / fingerprint)
        and costs nothing: this is the "same publication re-fetch" path.
        """
        table = self.desk.existing_table(column.release_key)
        if table is None:
            raise HandoverError(
                f"column {column.column_id!r} release {column.release_key!r} "
                "is no longer admitted"
            )
        return table.compose(list(slots))


# ---------------------------------------------------------------------------
# 接刊馆 — licenses, quotas and the real destination number
# ---------------------------------------------------------------------------


@dataclass
class ReceivingVenue:
    """A partner 接刊馆 with its real line number, its authorised submission
    actor, regional licenses and its 可接栏目名额."""

    code: str
    name: str
    receive_no: str
    authorized_actor: str
    column_quota: int
    licenses: Dict[str, RegionLicense] = field(default_factory=dict)
    claimed_columns: List[str] = field(default_factory=list)
    accounts: Dict[str, str] = field(default_factory=dict)

    def add_license(self, license_: RegionLicense) -> None:
        if license_.venue_code != self.code:
            raise HandoverError(
                f"license {license_.license_id!r} belongs to {license_.venue_code!r}"
            )
        self.licenses[license_.license_id] = license_

    def revoke_license(self, license_id: str) -> RegionLicense:
        lic = self.licenses.get(license_id)
        if lic is None:
            raise KeyError(f"venue {self.code!r} has no license {license_id!r}")
        object.__setattr__(lic, "valid", False)
        return lic

    def license_for(self, region: str) -> Optional[RegionLicense]:
        for lic in self.licenses.values():
            if lic.valid and lic.region == region:
                return lic
        return None

    def claim_column(self, column_id: str) -> None:
        """Consume one 栏目名额 for a distinct column (idempotent)."""
        if column_id in self.claimed_columns:
            return
        if len(self.claimed_columns) >= self.column_quota:
            raise QuotaExceeded(
                subscriber_no="",
                reasons=[
                    f"venue {self.code!r} quota={self.column_quota} columns "
                    f"already claimed {self.claimed_columns}; cannot take "
                    f"{column_id!r}"
                ],
            )
        self.claimed_columns.append(column_id)

    def allocate_account(self, subscriber_no: str) -> str:
        """Allocate the order a real number in this venue's own registry."""
        if subscriber_no not in self.accounts:
            self.accounts[subscriber_no] = f"{self.receive_no}#{subscriber_no}"
        return self.accounts[subscriber_no]


# ---------------------------------------------------------------------------
# 接刊处 — the intake desk that migrates orders only from a HandoverPackage
# ---------------------------------------------------------------------------


class IntakeDesk:
    def __init__(self, office: SupplyOffice, line: RetirementLine):
        self.office = office
        self.line = line
        self.venues: Dict[str, ReceivingVenue] = {}

    def add_venue(self, venue: ReceivingVenue) -> ReceivingVenue:
        self.venues[venue.code] = venue
        return venue

    def venue(self, code: str) -> ReceivingVenue:
        try:
            return self.venues[code]
        except KeyError:
            raise HandoverError(f"unknown receiving venue {code!r}") from None

    # -- audits --------------------------------------------------------------
    def _hard_audit(self, package: HandoverPackage, subscriber: Subscriber,
                    venue: ReceivingVenue, *,
                    confirmation_required: bool = True) -> List[str]:
        """The hard gates: the subscriber's confirmation of this venue and its
        timing (ordinary noon batch), the locked columns, and a valid regional
        license.  For an explicit adjudication assignment the recorded decision
        is itself the confirmation authority, so the subscriber-confirmation
        checks are skipped; lock/license/quota audits still apply.  Slice
        coverage gaps are handled at the issue level (real obligations, not
        grounds to drop the order)."""
        reasons: List[str] = []
        if confirmation_required:
            if subscriber.confirmed_venue != venue.code:
                reasons.append(
                    f"subscriber {subscriber.no} did not confirm venue "
                    f"{venue.code!r}"
                )
            if not subscriber.confirmed_before(package.deadline):
                reasons.append(
                    f"confirmation for {subscriber.no} is missing or after "
                    f"cutoff {package.deadline}"
                )
        for issue in subscriber.issues:
            if not package.locks(issue.column_id):
                reasons.append(
                    f"column {issue.column_id!r} of issue {issue.issue_no} "
                    "is not among the locked handover columns"
                )
        lic = venue.license_for(subscriber.region)
        if lic is None:
            held = [lid for lid, l in venue.licenses.items() if l.valid]
            reasons.append(
                f"venue {venue.code!r} has no valid license for region "
                f"{subscriber.region!r} (valid licenses: {held or 'none'})"
            )
        return reasons

    def _issue_disposition(self, package: HandoverPackage, issue: SoldIssue,
                           state: str) -> IssueDisposition:
        col = package.manifest.column(issue.column_id)
        piece = col.slice_for(issue.slots) if col is not None else None
        if piece is not None:
            return IssueDisposition(
                issue_no=issue.issue_no, period=issue.period,
                column_id=issue.column_id, slots=tuple(issue.slots),
                state=state, release_id=piece.release_id,
                exhibit_id=piece.exhibit.exhibit_id,
                note="slice exists in the admitted publication",
            )
        return IssueDisposition(
            issue_no=issue.issue_no, period=issue.period,
            column_id=issue.column_id, slots=tuple(issue.slots),
            state=ISSUE_CREDIT if state == ISSUE_VENUE_HANDOVER else state,
            note="no published slice for this agreed segment",
        )

    def _open_pending(self, subscriber: Subscriber, at: str) -> MigrationRecord:
        record = MigrationRecord(
            subscriber_no=subscriber.no, old_line_no=self.line.line_no,
            status=STATUS_PENDING, region=subscriber.region, created_at=at,
            issues=[
                IssueDisposition(
                    issue_no=i.issue_no, period=i.period, column_id=i.column_id,
                    slots=tuple(i.slots), state=ISSUE_AWAITING,
                    note="no venue confirmed before the noon freeze",
                )
                for i in subscriber.issues
            ],
        )
        self.line.registry.put(record)
        self.line.registry.log("pending", subscriber_no=subscriber.no, at=at)
        return record

    # -- the ordinary migration ----------------------------------------------
    def migrate(self, package: HandoverPackage, subscriber_no: str,
                venue_code: Optional[str] = None, *,
                at: str = AFTERNOON_RUN, channel: str = "ordinary",
                confirmation_required: bool = True
                ) -> MigrationRecord:
        """Migrate one 刊号's inheritable order to a venue's real number.

        Success is idempotent: a second call for an already-migrated 刊号 returns
        the same record and never creates a second destination or send.  A
        pending/refused record may be retried (e.g. by an adjudication
        assignment); the previous attempt is preserved in ``history`` and the
        append-only event journal.  ``confirmation_required=False`` is used
        only by a recorded adjudication assignment, where the office's
        decision is the later confirmation.
        """
        try:
            subscriber = self.line.subscribers[subscriber_no]
        except KeyError:
            raise UnknownSubscriber(f"unknown 刊号 {subscriber_no!r}") from None

        existing = self.line.registry.get(subscriber_no)
        if existing is not None and existing.status == STATUS_MIGRATED:
            self.line.registry.log(
                "migration-repeat", subscriber_no=subscriber_no,
                venue_code=existing.venue_code, at=at,
            )
            return existing

        code = venue_code or subscriber.confirmed_venue
        if code is None:
            raise HandoverError(
                f"subscriber {subscriber_no} has no confirmed venue; use an "
                "adjudication decision"
            )
        venue = self.venue(code)

        previous_history = list(existing.history) if existing is not None else []
        if existing is not None:
            previous_history.append({
                "at": at, "event": "migration-replaced",
                "previous_status": existing.status,
                "previous_venue": existing.venue_code,
                "reasons": list(existing.reasons),
            })

        reasons = self._hard_audit(
            package, subscriber, venue,
            confirmation_required=confirmation_required,
        )
        if reasons:
            record = MigrationRecord(
                subscriber_no=subscriber_no, old_line_no=self.line.line_no,
                status=STATUS_REFUSED, region=subscriber.region, created_at=at,
                venue_code=venue.code, reasons=reasons, channel=channel,
                issues=[
                    IssueDisposition(
                        issue_no=i.issue_no, period=i.period, column_id=i.column_id,
                        slots=tuple(i.slots), state=ISSUE_BLOCKED,
                        note="intake audit failed",
                    )
                    for i in subscriber.issues
                ],
                history=previous_history,
            )
            self.line.registry.put(record)
            self.line.registry.log(
                "migration-refused", subscriber_no=subscriber_no,
                venue_code=venue.code, reasons=reasons, at=at,
            )
            return record

        # Quota is consumed per distinct locked column the venue takes.  Check
        # the whole set first so a refused order never half-consumes quota.
        needed_columns = sorted(
            {cid for i in subscriber.issues for cid in (i.column_id,)}
            - set(venue.claimed_columns)
        )
        if len(venue.claimed_columns) + len(needed_columns) > venue.column_quota:
            exc = QuotaExceeded(
                subscriber_no=subscriber_no,
                reasons=[
                    f"venue {venue.code!r} quota={venue.column_quota} columns "
                    f"already claimed {venue.claimed_columns}; taking "
                    f"{needed_columns} would exceed it"
                ],
            )
            record = MigrationRecord(
                subscriber_no=subscriber_no, old_line_no=self.line.line_no,
                status=STATUS_REFUSED, region=subscriber.region, created_at=at,
                venue_code=venue.code, reasons=exc.reasons, channel=channel,
                issues=[
                    IssueDisposition(
                        issue_no=i.issue_no, period=i.period, column_id=i.column_id,
                        slots=tuple(i.slots), state=ISSUE_BLOCKED,
                        note="column quota exhausted",
                    )
                    for i in subscriber.issues
                ],
                history=previous_history,
            )
            self.line.registry.put(record)
            self.line.registry.log(
                "migration-refused", subscriber_no=subscriber_no,
                venue_code=venue.code, reasons=exc.reasons, at=at,
            )
            return record
        for column_id in needed_columns:
            venue.claim_column(column_id)

        destination = venue.allocate_account(subscriber_no)
        issues: List[IssueDisposition] = []
        for issue in subscriber.issues:
            disposition = self._issue_disposition(
                package, issue, ISSUE_VENUE_HANDOVER,
            )
            issues.append(disposition)
            if disposition.state == ISSUE_CREDIT:
                # A sold issue whose slice was never published is not cut:
                # open a recorded credit/refund obligation alongside migration.
                self.line.registry.add_credit_note(
                    subscriber_no, issue,
                    reason=f"slice {issue.slots} absent from admitted publication "
                           f"{package.manifest.require_column(issue.column_id).release_key!r}",
                    at=at,
                )
        record = MigrationRecord(
            subscriber_no=subscriber_no, old_line_no=self.line.line_no,
            status=STATUS_MIGRATED, region=subscriber.region, created_at=at,
            venue_code=venue.code, destination_number=destination,
            channel=channel, issues=issues, history=previous_history,
        )
        self.line.registry.put(record)
        self.line.registry.log(
            "migration", subscriber_no=subscriber_no, venue_code=venue.code,
            destination_number=destination, channel=channel, at=at,
        )
        return record

    def run_ordinary_migration(self, package: HandoverPackage, *,
                               at: str = AFTERNOON_RUN) -> List[MigrationRecord]:
        """Plan A batch: migrate every pre-noon-confirmed subscriber to its
        chosen venue; open pending records for everyone else.  Completes in one
        deterministic pass."""
        records: List[MigrationRecord] = []
        for subscriber in self.line.subscribers.values():
            if subscriber.confirmed_before(package.deadline):
                records.append(
                    self.migrate(package, subscriber.no,
                                 subscriber.confirmed_venue, at=at)
                )
            else:
                records.append(self._open_pending(subscriber, at))
        return records

    # -- adjudication of the unconfirmed real obligations --------------------
    def adjudicate_assign(self, package: HandoverPackage, subscriber_no: str,
                          venue_code: str, *, decided_by: str,
                          at: str = AFTERNOON_RUN) -> MigrationRecord:
        """A deliberate later confirmation: run the license/lock/quota audits
        and migrate to the venue's real number (the controlled substitute for
        the missed automatic dual-window).  The adjudication decision itself is
        the confirmation authority, so the ordinary timely-confirmation gate
        is not applied."""
        record = self.migrate(
            package, subscriber_no, venue_code, at=at, channel="adjudication",
            confirmation_required=False,
        )
        self.line.registry.log(
            "adjudication-assign", subscriber_no=subscriber_no,
            venue_code=venue_code, decided_by=decided_by,
            status=record.status, at=at,
        )
        return record

    def adjudicate_reprise_and_credit(self, package: HandoverPackage,
                                      subscriber_no: str, *, decided_by: str,
                                      at: str = AFTERNOON_RUN
                                      ) -> MigrationRecord:
        """Resolve an unconfirmed/refused order without a venue: every slice
        that *is* published is re-delivered from the same publication at the
        old endpoint; every missing slice gets a credit note.  No material is
        duplicated and no sold issue is dropped."""
        subscriber = self.line.subscribers[subscriber_no]
        existing = self.line.registry.get(subscriber_no)
        history = list(existing.history) if existing is not None else []
        if existing is not None:
            history.append({
                "at": at, "event": "adjudicated",
                "previous_status": existing.status,
                "previous_venue": existing.venue_code,
                "reasons": list(existing.reasons),
            })

        dispositions: List[IssueDisposition] = []
        for issue in subscriber.issues:
            col = package.manifest.column(issue.column_id)
            piece = col.slice_for(issue.slots) if col is not None else None
            if piece is not None:
                exhibit = self.office.compose_slice(col, issue.slots)
                dispositions.append(IssueDisposition(
                    issue_no=issue.issue_no, period=issue.period,
                    column_id=issue.column_id, slots=tuple(issue.slots),
                    state=ISSUE_OLD_REPRISE, release_id=exhibit.lineage,
                    exhibit_id=exhibit.exhibit_id,
                    note="re-fetched from the same publication at the old endpoint",
                ))
                self.line.registry.log(
                    "old-line-reprise", subscriber_no=subscriber_no,
                    issue_no=issue.issue_no, release_id=exhibit.lineage, at=at,
                )
            else:
                note = self.line.registry.add_credit_note(
                    subscriber_no, issue,
                    reason=f"no published slice for {issue.slots}; sold issue "
                           "cannot be re-delivered",
                    at=at,
                )
                dispositions.append(IssueDisposition(
                    issue_no=issue.issue_no, period=issue.period,
                    column_id=issue.column_id, slots=tuple(issue.slots),
                    state=ISSUE_CREDIT, note=f"credit {note.note_id}",
                ))

        record = MigrationRecord(
            subscriber_no=subscriber_no, old_line_no=self.line.line_no,
            status=STATUS_ADJUDICATED, region=subscriber.region, created_at=at,
            channel="adjudication", issues=dispositions, history=history,
        )
        self.line.registry.put(record)
        self.line.registry.log(
            "adjudication-reprise-credit", subscriber_no=subscriber_no,
            decided_by=decided_by, at=at,
        )
        return record

    # -- the handover-day first draft ----------------------------------------
    def submit_first_issue(self, package: HandoverPackage, subscriber_no: str,
                           actor: str, *, at: str = AFTERNOON_RUN,
                           issue_no: Optional[str] = None) -> FirstSubmission:
        """Complete the handover day's first draft for a migrated order.

        Authorisation is checked against the *destination* venue's authorised
        actor and its currently-valid license; the material is re-composed from
        the admitted publication (same release/fingerprint).  The first draft
        is recorded once per order.
        """
        record = self.line.registry.transition_for(subscriber_no)
        if record.status != STATUS_MIGRATED or record.venue_code is None:
            raise NotAuthorized(
                f"刊号 {subscriber_no} has no completed venue migration "
                f"(status={record.status}); no side may submit its first draft"
            )
        venue = self.venue(record.venue_code)

        # Idempotent re-call by the authorised side returns the same draft.
        if record.first_submission is not None:
            if actor != venue.authorized_actor:
                raise NotAuthorized(
                    f"first draft already completed by "
                    f"{record.first_submission.actor!r}; actor {actor!r} is not "
                    f"the authorised submitter of {venue.code!r}"
                )
            return record.first_submission

        if actor != venue.authorized_actor:
            raise NotAuthorized(
                f"actor {actor!r} is not the authorised first-draft actor of "
                f"receiving venue {venue.code!r} ({venue.authorized_actor!r})"
            )

        subscriber = self.line.subscribers[subscriber_no]
        if venue.license_for(subscriber.region) is None:
            raise NotAuthorized(
                f"venue {venue.code!r} no longer holds a valid license for "
                f"region {subscriber.region!r}"
            )

        # Pick the requested issue (default: the earliest one with real slice).
        chosen: Optional[SoldIssue] = None
        for issue in subscriber.issues:
            if issue_no is not None and issue.issue_no != issue_no:
                continue
            col = package.manifest.require_column(issue.column_id)
            if col.slice_for(issue.slots) is not None:
                chosen = issue
                break
        if chosen is None:
            raise HandoverError(
                f"刊号 {subscriber_no}: no deliverable slice for the first draft"
            )

        col = package.manifest.require_column(chosen.column_id)
        exhibit = self.office.compose_slice(col, chosen.slots)
        submission = FirstSubmission(
            subscriber_no=subscriber_no, venue_code=venue.code, actor=actor,
            at=at, issue_no=chosen.issue_no, column_id=chosen.column_id,
            release_id=exhibit.lineage, exhibit_id=exhibit.exhibit_id,
            public_value=exhibit.public_value, fingerprint=exhibit.fingerprint,
        )
        record.first_submission = submission
        disposition = record.issue(chosen.issue_no)
        if disposition is not None:
            disposition.release_id = exhibit.lineage
            disposition.exhibit_id = exhibit.exhibit_id
        self.line.registry.log(
            "first-submission", subscriber_no=subscriber_no,
            venue_code=venue.code, actor=actor, issue_no=chosen.issue_no,
            release_id=exhibit.lineage, exhibit_id=exhibit.exhibit_id, at=at,
        )
        return submission
