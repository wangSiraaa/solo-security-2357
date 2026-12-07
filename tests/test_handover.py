"""客流周刊停刊交接 tests.

The brief's acceptance sequence is encoded here, in order:

0. A Git worktree at the base commit was used to verify *only* how the existing
   table rejects out-of-range slices (``TableDoesNotSupport``).  The same
   rejection is re-asserted here through the handover manifest.
1. The handover run starts from the columns that are *actually claimable* as
   re-publications (admitted tables + real slice cells), not from the booking
   list alone.
2. One upstream publication-coverage item is changed and the manifest is
   rebuilt against the real revised table; the extra slice is refused exactly
   as the engine refuses out-of-range cells.
3. One receiving venue's single cross-region license is revoked separately;
   only that cross-region intake is blocked.
4. Every migration record is read back from the retired line *by the
   subscriber 刊号*, and the handover-day first draft is asserted to have been
   actually completed by the authorised side (right actor, real same-publication
   material, no double send, no dropped sold issue).

Strategy under test: freeze the old line at the noon deadline and lock a few
manifest-backed columns (Plan A), then adjudicate the unconfirmed orders.
"""

import unittest
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from privacydesk.catalog import CheckinCatalog
from privacydesk.core import Budget, Mechanism
from privacydesk.handover import (
    AFTERNOON_RUN,
    HANDOVER_DATE,
    HANDOVER_NOON,
    OLD_LINE_NO,
    STATUS_MIGRATED,
    STATUS_PENDING,
    STATUS_REFUSED,
    STATUS_ADJUDICATED,
    ISSUE_VENUE_HANDOVER,
    ISSUE_OLD_REPRISE,
    ISSUE_CREDIT,
    ColumnRequest,
    HandoverApplication,
    HandoverPackage,
    IntakeDesk,
    NotAuthorized,
    ReceivingVenue,
    RegionLicense,
    RetirementLine,
    SoldIssue,
    Subscriber,
    SupplyOffice,
    UnknownSubscriber,
)
from privacydesk.query_desk import QueryDesk, TableDoesNotSupport

Slot = Tuple[int, str]

LOCKED_COLUMNS = ("COL-MAIN", "COL-REGION")

MAIN_KEY = "tbl-flow-main"
REGION_KEY = "tbl-flow-region"

MAIN_SLICE_REQUESTS: Tuple[Tuple[Slot, ...], ...] = (
    ((48, "weekly"),),
    ((49, "weekly"),),
    ((50, "weekly"),),
)
REGION_SLICE_REQUESTS: Tuple[Tuple[Slot, ...], ...] = tuple(
    ((p, region),)
    for p in (48, 49, 50)
    for region in ("north", "east", "south")
)

JIA_ACTOR = "actor:jia-intake-desk"
YI_ACTOR = "actor:yi-intake-desk"
OLD_LINE_ACTOR = "actor:old-line-editor"


def issue(issue_no: str, period: int, column_id: str,
          slots: Tuple[Slot, ...]) -> SoldIssue:
    return SoldIssue(issue_no=issue_no, period=period, column_id=column_id,
                     slots=tuple(slots))


def main_issues(nos=("W48", "W49", "W50")) -> Tuple[SoldIssue, ...]:
    periods = {"W48": 48, "W49": 49, "W50": 50}
    return tuple(
        issue(n, periods[n], "COL-MAIN", ((periods[n], "weekly"),)) for n in nos
    )


def region_issues(region: str, nos=("W48", "W49", "W50")) -> Tuple[SoldIssue, ...]:
    periods = {"W48": 48, "W49": 49, "W50": 50}
    return tuple(
        issue(n, periods[n], "COL-REGION", ((periods[n], region),)) for n in nos
    )


@dataclass
class World:
    cat: CheckinCatalog
    desk: QueryDesk
    line: RetirementLine
    office: SupplyOffice
    intake: IntakeDesk
    app: HandoverApplication
    region_coverage: List[Slot] = field(default_factory=list)

    @property
    def venues(self) -> Dict[str, ReceivingVenue]:
        return self.intake.venues

    def package(self, application: Optional[HandoverApplication] = None,
                locked: Tuple[str, ...] = LOCKED_COLUMNS) -> HandoverPackage:
        return self.office.package(application or self.app, locked,
                                   deadline=HANDOVER_NOON)

    def revise_region_coverage(self, remove: Tuple[Slot, ...],
                               key: str = "tbl-flow-region-v2"
                               ) -> str:
        """Publish a revised upstream region table with one coverage item
        changed (removed).  The old publication stays untouched."""
        remaining = [s for s in self.region_coverage if s not in remove]
        self.desk.ask_table(key, self.cat.slots(remaining))
        return key

    def revised_application(self, region_key: str,
                            app_id: str = "HA-2026-12-R1") -> HandoverApplication:
        columns = []
        for req in self.app.columns:
            if req.column_id == "COL-REGION":
                columns.append(ColumnRequest(
                    "COL-REGION", req.title, region_key,
                    REGION_SLICE_REQUESTS,
                ))
            else:
                columns.append(req)
        return HandoverApplication(app_id, OLD_LINE_NO,
                                   f"{HANDOVER_DATE}T11:30", tuple(columns))


def build_world(*, jia_east_cross: bool = True,
                yi_north_cross: bool = True) -> World:
    """The canonical handover world.

    Two partner venues (JIA 滨江馆 / YI 新城馆) take the retired weekly line
    KLZ-WEEKLY-01's booked columns.  The region table has one inherent coverage
    gap: the W50-east slice was never published.  Seven? nine subscribers:
    six confirmed before noon, three still unconfirmed.
    """
    cat = CheckinCatalog()

    # COL-MAIN: one weekly total cell per edition W48..W50.
    cat.register_slot(48, "weekly", ["m1", "m2"])
    cat.register_slot(49, "weekly", ["m1", "m3"])
    cat.register_slot(50, "weekly", ["m2", "m4"])

    # COL-REGION: per-edition, per-region cells; (50, east) never published.
    region_coverage: List[Slot] = []
    for p in (48, 49, 50):
        for region in ("north", "east", "south"):
            if (p, region) == (50, "east"):
                continue
            cat.register_slot(p, region,
                               [f"r-{region}-{p}-a", f"r-{region}-{p}-b"])
            region_coverage.append((p, region))

    # Generous per-household cap: the privacy accounting is exercised by the
    # existing suites; here the handover only composes free slices.
    desk = QueryDesk(Budget(default=50.0), Mechanism(), cost=1.0)
    desk.ask_table(MAIN_KEY, cat.slots([(48, "weekly"), (49, "weekly"),
                                        (50, "weekly")]))
    desk.ask_table(REGION_KEY, cat.slots(region_coverage))

    line = RetirementLine(OLD_LINE_NO)
    line.add_subscriber(Subscriber(
        "KH-1001", "林一", "north", main_issues(),
        confirmed_venue="JIA", confirmed_at=f"{HANDOVER_DATE}T10:05"))
    line.add_subscriber(Subscriber(
        "KH-1002", "林二", "north", main_issues(("W49", "W50")),
        confirmed_venue="JIA", confirmed_at=f"{HANDOVER_DATE}T10:20"))
    line.add_subscriber(Subscriber(
        "KH-1003", "陈东", "east", region_issues("east"),
        confirmed_venue="JIA", confirmed_at=f"{HANDOVER_DATE}T10:40"))
    line.add_subscriber(Subscriber(
        "KH-1004", "李南", "south", region_issues("south"),
        confirmed_venue="YI", confirmed_at=f"{HANDOVER_DATE}T10:10"))
    line.add_subscriber(Subscriber(
        "KH-1005", "李南二", "south", region_issues("south", ("W49", "W50")),
        confirmed_venue="YI", confirmed_at=f"{HANDOVER_DATE}T11:00"))
    line.add_subscriber(Subscriber(
        "KH-1006", "赵北", "north", region_issues("north", ("W48", "W49")),
        confirmed_venue="YI", confirmed_at=f"{HANDOVER_DATE}T11:25"))
    # The three who have not chosen a receiving venue by the noon deadline.
    line.add_subscriber(Subscriber(
        "KH-1007", "孙东", "east", region_issues("east")))
    line.add_subscriber(Subscriber(
        "KH-1008", "周北", "north", region_issues("north")))
    line.add_subscriber(Subscriber(
        "KH-1009", "吴南", "south", main_issues(("W48", "W49"))))
    line.freeze(HANDOVER_NOON)

    jia = ReceivingVenue(
        "JIA", "滨江合作馆", "JIA-LINE-8801", JIA_ACTOR, column_quota=2)
    jia.add_license(RegionLicense("LIC-JIA-N", "JIA", "north", "home"))
    if jia_east_cross:
        jia.add_license(RegionLicense("XREG-JIA-E", "JIA", "east", "cross"))

    yi = ReceivingVenue(
        "YI", "新城合作馆", "YI-LINE-8802", YI_ACTOR, column_quota=2)
    yi.add_license(RegionLicense("LIC-YI-S", "YI", "south", "home"))
    if yi_north_cross:
        yi.add_license(RegionLicense("XREG-YI-N", "YI", "north", "cross"))

    office = SupplyOffice(desk)
    intake = IntakeDesk(office, line)
    intake.add_venue(jia)
    intake.add_venue(yi)

    app = HandoverApplication(
        "HA-2026-12", OLD_LINE_NO, f"{HANDOVER_DATE}T10:00",
        (
            ColumnRequest("COL-MAIN", "客流总量周报", MAIN_KEY,
                          MAIN_SLICE_REQUESTS),
            ColumnRequest("COL-REGION", "分区客流栏目", REGION_KEY,
                          REGION_SLICE_REQUESTS),
        ),
    )
    return World(cat=cat, desk=desk, line=line, office=office, intake=intake,
                 app=app, region_coverage=region_coverage)


class ExistingTableRejectionTest(unittest.TestCase):
    """Step 0 (also verified in a dedicated Git worktree at 3609d54)."""

    def test_existing_table_refuses_out_of_range_slice(self):
        cat = CheckinCatalog()
        cat.register_slot(1, "d1-morning", ["h1", "h2"])
        cat.register_slot(1, "d2-morning", ["h1", "h4"])
        cat.register_slot(1, "d3-morning", ["h2", "h6"])
        desk = QueryDesk(Budget(default=5.0), Mechanism(), cost=1.0)
        table = desk.ask_table("q-table",
                               cat.slots([(1, "d1-morning"), (1, "d2-morning")]))
        with self.assertRaises(TableDoesNotSupport) as ctx:
            table.compose([(1, "d1-morning"), (1, "d3-morning")])
        self.assertIn("d3-morning", str(ctx.exception))
        # and the supported slice is real public material
        piece = table.compose([(1, "d1-morning")])
        self.assertEqual(piece.lineage, table.record.release_id)


class ClaimableManifestTests(unittest.TestCase):
    """Step 1: the handover starts from actually claimable re-publications."""

    def test_manifest_lists_only_slices_the_admitted_table_publishes(self):
        w = build_world()
        pkg = w.package()
        self.assertIsInstance(pkg, HandoverPackage)
        self.assertEqual(pkg.locked_columns, LOCKED_COLUMNS)

        main = pkg.manifest.column("COL-MAIN")
        self.assertIsNotNone(main.release_id)
        self.assertEqual({s.slots for s in main.slices},
                         {((48, "weekly"),), ((49, "weekly"),),
                          ((50, "weekly"),)})
        self.assertEqual(main.rejected, [])

        region = pkg.manifest.column("COL-REGION")
        self.assertIsNotNone(region.release_id)
        published = {s.slots for s in region.slices}
        # Eight region cells were published; the W50-east booking has no slice.
        self.assertIn(((48, "east"),), published)
        self.assertIn(((49, "east"),), published)
        self.assertIn(((50, "north"),), published)
        self.assertNotIn(((50, "east"),), published)
        self.assertEqual(region.rejected_slots, [((50, "east"),)])
        self.assertIn("no cell", region.rejected[0][1])

        # Every claimable slice carries public material traceable to the one
        # admitted release — the manifest never invents a second copy.
        for col in (main, region):
            for piece in col.slices:
                self.assertEqual(piece.release_id, col.release_id)
                self.assertEqual(piece.exhibit.fingerprint,
                                 w.desk.existing_table(col.release_key)
                                 .record.fingerprint)

    def test_unadmitted_release_yields_no_claimable_column(self):
        w = build_world()
        app = HandoverApplication(
            "HA-GHOST", OLD_LINE_NO, HANDOVER_NOON,
            (ColumnRequest("COL-GHOST", "从未出版的栏目", "tbl-never",
                           (((48, "weekly"),),)),),
        )
        manifest = w.office.build_manifest(app)
        ghost = manifest.column("COL-GHOST")
        self.assertIsNone(ghost.release_id)
        self.assertEqual(ghost.slices, [])
        self.assertEqual(ghost.rejected_slots, [((48, "weekly"),)])


class OrdinaryMigrationTests(unittest.TestCase):
    """Step 1 + the core invariants: 刊号-keyed records, real numbers,
    no double send, and the authorised first draft."""

    def test_batch_migrates_confirmed_orders_and_records_are_queryable_by_khanhao(self):
        w = build_world()
        pkg = w.package()
        records = w.intake.run_ordinary_migration(pkg)

        self.assertEqual(len(records), 9)
        by_no = {r.subscriber_no: r for r in records}

        # Six pre-noon confirmations migrate to the venue they chose.
        expected = {
            "KH-1001": ("JIA", "JIA-LINE-8801", STATUS_MIGRATED),
            "KH-1002": ("JIA", "JIA-LINE-8801", STATUS_MIGRATED),
            "KH-1003": ("JIA", "JIA-LINE-8801", STATUS_MIGRATED),
            "KH-1004": ("YI", "YI-LINE-8802", STATUS_MIGRATED),
            "KH-1005": ("YI", "YI-LINE-8802", STATUS_MIGRATED),
            "KH-1006": ("YI", "YI-LINE-8802", STATUS_MIGRATED),
        }
        for no, (venue, line_no, status) in expected.items():
            rec = w.line.transition_for(no)  # query strictly by 订户刊号
            self.assertEqual(rec.status, status, msg=no)
            self.assertEqual(rec.venue_code, venue, msg=no)
            self.assertTrue(rec.destination_number.startswith(line_no + "#"),
                            msg=no)
            # The destination is a REAL number in the venue's own registry.
            self.assertIn(rec.destination_number,
                          w.intake.venue(venue).accounts.values())
            self.assertTrue(rec.all_issues_accounted(), msg=no)

        # The three unconfirmed stay pending at the old number.
        for no in ("KH-1007", "KH-1008", "KH-1009"):
            rec = w.line.transition_for(no)
            self.assertEqual(rec.status, STATUS_PENDING, msg=no)
            self.assertIsNone(rec.destination_number)

        # The inherent W50-east gap is an explicit credit note, not a cut issue.
        kh1003 = w.line.transition_for("KH-1003")
        states = {d.issue_no: d.state for d in kh1003.issues}
        self.assertEqual(states["W48"], ISSUE_VENUE_HANDOVER)
        self.assertEqual(states["W49"], ISSUE_VENUE_HANDOVER)
        self.assertEqual(states["W50"], ISSUE_CREDIT)
        credits = [n for n in w.line.registry.credit_notes
                   if n.subscriber_no == "KH-1003"]
        self.assertEqual([n.issue_no for n in credits], ["W50"])

        # The subscriber can read the actual arrangement at the old number.
        text = w.line.lookup("KH-1003")
        self.assertIn(OLD_LINE_NO, text)
        self.assertIn("KH-1003", text)
        self.assertIn("JIA", text)
        self.assertIn("JIA-LINE-8801#KH-1003", text)
        self.assertIn("credit_note", text)

        # Unknown 刊号 is a hard lookup error, never a fabricated record.
        with self.assertRaises(UnknownSubscriber):
            w.line.transition_for("KH-9999")

        # Re-running migration for an already-migrated 刊号 is idempotent:
        # same record, same destination, no second send.
        again = w.intake.migrate(pkg, "KH-1001", "JIA")
        self.assertIs(again, by_no["KH-1001"])
        self.assertEqual(len(w.line.registry.all_records()), 9)
        self.assertEqual(
            [e["event"] for e in w.line.registry.events
             if e["event"] == "migration" and e["subscriber_no"] == "KH-1001"],
            ["migration"],
        )

        # Quota consumed per distinct column: JIA took both locked columns;
        # YI took only COL-REGION so far.
        self.assertEqual(w.venues["JIA"].claimed_columns,
                         ["COL-MAIN", "COL-REGION"])
        self.assertEqual(w.venues["YI"].claimed_columns, ["COL-REGION"])

    def test_first_handover_draft_is_actually_done_by_the_authorized_venue(self):
        w = build_world()
        pkg = w.package()
        w.intake.run_ordinary_migration(pkg)
        spend_before = w.desk.charge_total()

        # JIA completes KH-1001's handover-day first draft (earliest issue W48).
        sub = w.intake.submit_first_issue(
            pkg, "KH-1001", actor=JIA_ACTOR, at=AFTERNOON_RUN)
        self.assertEqual(sub.venue_code, "JIA")
        self.assertEqual(sub.actor, JIA_ACTOR)
        self.assertEqual(sub.at, AFTERNOON_RUN)
        self.assertEqual(sub.issue_no, "W48")
        self.assertEqual(sub.column_id, "COL-MAIN")

        # The material is the SAME publication re-composed, not a new copy.
        main_table = w.desk.existing_table(MAIN_KEY)
        expected = main_table.compose([(48, "weekly")])
        self.assertEqual(sub.exhibit_id, expected.exhibit_id)
        self.assertEqual(sub.release_id, main_table.record.release_id)
        self.assertEqual(sub.fingerprint, main_table.record.fingerprint)
        reprise = w.desk.deliver_exhibit(MAIN_KEY)
        self.assertEqual(sub.release_id, reprise.exhibit_id)
        # Composing/submitting adds no privacy spend.
        self.assertEqual(w.desk.charge_total(), spend_before)

        rec = w.line.transition_for("KH-1001")
        self.assertIs(rec.first_submission, sub)
        events = [e for e in w.line.registry.events
                  if e["event"] == "first-submission" and e["subscriber_no"] == "KH-1001"]
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["actor"], JIA_ACTOR)

        # The retired line's own editor is NOT the authorised side for a
        # migrated order; the attempt leaves no draft behind.
        with self.assertRaises(NotAuthorized):
            w.intake.submit_first_issue(pkg, "KH-1002",
                                        actor=OLD_LINE_ACTOR, at=AFTERNOON_RUN)
        self.assertIsNone(w.line.transition_for("KH-1002").first_submission)

        # The other venue's actor cannot submit for a JIA-migrated order either.
        with self.assertRaises(NotAuthorized):
            w.intake.submit_first_issue(pkg, "KH-1002",
                                        actor=YI_ACTOR, at=AFTERNOON_RUN)
        self.assertIsNone(w.line.transition_for("KH-1002").first_submission)

        # The authorised JIA actor now completes KH-1002 (its first issue W49).
        sub2 = w.intake.submit_first_issue(
            pkg, "KH-1002", actor=JIA_ACTOR, at=AFTERNOON_RUN)
        self.assertEqual(sub2.issue_no, "W49")
        self.assertEqual(sub2.venue_code, "JIA")

        # YI completes its own south-region order's first draft.
        sub_yi = w.intake.submit_first_issue(
            pkg, "KH-1004", actor=YI_ACTOR, at=AFTERNOON_RUN)
        self.assertEqual(sub_yi.venue_code, "YI")
        self.assertEqual(sub_yi.actor, YI_ACTOR)
        self.assertEqual(sub_yi.issue_no, "W48")

        # The first draft is recorded once: a repeat by the authorised actor
        # returns the same evidence and logs no second submission; a wrong
        # actor after completion is still refused.
        again = w.intake.submit_first_issue(
            pkg, "KH-1001", actor=JIA_ACTOR, at=AFTERNOON_RUN)
        self.assertIs(again, sub)
        with self.assertRaises(NotAuthorized):
            w.intake.submit_first_issue(
                pkg, "KH-1001", actor=YI_ACTOR, at=AFTERNOON_RUN)
        first_events = [e for e in w.line.registry.events
                        if e["event"] == "first-submission"]
        self.assertEqual(len(first_events), 3)  # KH-1001, KH-1002, KH-1004

        # Asking for a first issue whose slice was never published is rejected
        # rather than fabricated.
        with self.assertRaises(Exception):
            w.intake.submit_first_issue(
                pkg, "KH-1003", actor=JIA_ACTOR,
                at=AFTERNOON_RUN, issue_no="W50")

    def test_column_quota_is_audited_before_migration(self):
        desk = QueryDesk(Budget(default=10.0), Mechanism(), cost=1.0)
        cat = CheckinCatalog()
        cat.register_slot(1, "a", ["h1"])
        cat.register_slot(1, "b", ["h2"])
        desk.ask_table("t-quota", cat.slots([(1, "a"), (1, "b")]))
        app = HandoverApplication(
            "HA-QUOTA", OLD_LINE_NO, HANDOVER_NOON,
            (
                ColumnRequest("C1", "栏目一", "t-quota", (((1, "a"),),)),
                ColumnRequest("C2", "栏目二", "t-quota", (((1, "b"),),)),
            ),
        )
        line = RetirementLine(OLD_LINE_NO)
        line.add_subscriber(Subscriber(
            "KH-Q1", "配额订户", "north",
            (SoldIssue("I1", 1, "C1", ((1, "a"),)),
             SoldIssue("I2", 1, "C2", ((1, "b"),))),
            confirmed_venue="VQ", confirmed_at=f"{HANDOVER_DATE}T11:00"))
        line.freeze(HANDOVER_NOON)
        intake = IntakeDesk(SupplyOffice(desk), line)
        vq = ReceivingVenue("VQ", "配额馆", "VQ-LINE-1", "actor:vq",
                            column_quota=1)
        vq.add_license(RegionLicense("L-VQ-N", "VQ", "north", "home"))
        intake.add_venue(vq)
        pkg = intake.office.package(app, ("C1", "C2"))

        rec = intake.migrate(pkg, "KH-Q1", "VQ", at=AFTERNOON_RUN)
        self.assertEqual(rec.status, STATUS_REFUSED)
        self.assertTrue(any("quota=1" in r for r in rec.reasons))
        self.assertIsNone(rec.destination_number)
        # The failed migration did not half-consume the single quota slot.
        self.assertEqual(vq.claimed_columns, [])
        self.assertEqual(line.transition_for("KH-Q1").status, STATUS_REFUSED)

        # Direct claim API enforces the same cap.
        vq.claim_column("C1")
        with self.assertRaises(Exception):
            vq.claim_column("C2")


class UnconfirmedAdjudicationTests(unittest.TestCase):
    """The brief's residual judgment: late/unconfirmed subscribers' real sold
    obligations are resolved explicitly, never silently cut."""

    def test_unconfirmed_orders_are_adjudicated_and_every_issue_accounted(self):
        w = build_world()
        pkg = w.package()
        w.intake.run_ordinary_migration(pkg)

        # KH-1007 (east): W48/W49 slices exist (same publication reprise at
        # the old endpoint); W50-east was never published -> credit note.
        rec1007 = w.intake.adjudicate_reprise_and_credit(
            pkg, "KH-1007", decided_by="supply-office",
            at=f"{HANDOVER_DATE}T15:10")
        self.assertEqual(rec1007.status, STATUS_ADJUDICATED)
        states = {d.issue_no: d.state for d in rec1007.issues}
        self.assertEqual(states["W48"], ISSUE_OLD_REPRISE)
        self.assertEqual(states["W49"], ISSUE_OLD_REPRISE)
        self.assertEqual(states["W50"], ISSUE_CREDIT)
        self.assertTrue(rec1007.all_issues_accounted())
        # The reprise evidence really points at the v1 region publication.
        w48 = rec1007.issue("W48")
        self.assertEqual(w48.release_id,
                         w.desk.existing_table(REGION_KEY).record.release_id)
        self.assertEqual(w48.exhibit_id,
                         f"{w.desk.existing_table(REGION_KEY).record.release_id}:48:east")
        self.assertEqual(
            [n.issue_no for n in w.line.registry.credit_notes
             if n.subscriber_no == "KH-1007"], ["W50"])

        # KH-1008 (north) sends a later confirmation to YI after noon; the
        # controlled adjudication runs the full audit and migrates for real.
        rec1008 = w.intake.adjudicate_assign(
            pkg, "KH-1008", "YI", decided_by="supply-office",
            at=f"{HANDOVER_DATE}T16:00")
        self.assertEqual(rec1008.status, STATUS_MIGRATED)
        self.assertEqual(rec1008.channel, "adjudication")
        self.assertEqual(rec1008.venue_code, "YI")
        self.assertIn("YI-LINE-8802#KH-1008",
                      w.intake.venue("YI").accounts.values())
        sub1008 = w.intake.submit_first_issue(
            pkg, "KH-1008", actor=YI_ACTOR, at=f"{HANDOVER_DATE}T16:30")
        self.assertEqual(sub1008.venue_code, "YI")
        self.assertEqual(sub1008.issue_no, "W48")

        # KH-1009 (south, COL-MAIN) is assigned to YI too; YI's quota is 2 and
        # this is its second distinct column, so the assignment fits exactly.
        rec1009 = w.intake.adjudicate_assign(
            pkg, "KH-1009", "YI", decided_by="supply-office",
            at=f"{HANDOVER_DATE}T16:10")
        self.assertEqual(rec1009.status, STATUS_MIGRATED)
        self.assertEqual(set(w.venues["YI"].claimed_columns),
                         {"COL-REGION", "COL-MAIN"})

        # Global invariant: all nine 刊号 records exist and every sold issue is
        # in a terminal disposition — nothing was double-sent or cut.
        for no in (f"KH-100{i}" for i in range(1, 10)):
            rec = w.line.transition_for(no)
            self.assertTrue(rec.all_issues_accounted(), msg=no)
        self.assertEqual(len(w.line.registry.all_records()), 9)
        migrated = [r for r in w.line.registry.all_records()
                    if r.status == STATUS_MIGRATED]
        # 6 ordinary + KH-1008 + KH-1009 adjudicated = 8 migrated orders.
        self.assertEqual(len(migrated), 8)


class CoverageChangeTests(unittest.TestCase):
    """Step 2: change one upstream publication coverage item, then re-check
    the claimable list against the real revised table."""

    def test_changed_upstream_coverage_is_rejected_by_the_table_and_handling_adjusts(self):
        w = build_world()
        pkg0 = w.package()
        region0 = pkg0.manifest.column("COL-REGION")
        self.assertIn(((49, "east"),),
                      [s.slots for s in region0.slices])

        # One upstream coverage item changes: W49-east is withdrawn and the
        # stats end republishes the region table as v2 (old release intact).
        v2_key = w.revise_region_coverage(remove=((49, "east"),))
        app_r1 = w.revised_application(v2_key)
        pkg1 = w.package(app_r1)
        region1 = pkg1.manifest.column("COL-REGION")

        rejected = region1.rejected_slots
        self.assertIn(((49, "east"),), rejected)   # the changed item
        self.assertIn(((50, "east"),), rejected)    # the pre-existing gap
        self.assertNotIn(((49, "east"),),
                         [s.slots for s in region1.slices])
        # Unchanged coverage items remain claimable.
        self.assertIn(((48, "east"),),
                      [s.slots for s in region1.slices])
        self.assertEqual(region1.release_id,
                         w.desk.existing_table(v2_key).record.release_id)
        self.assertNotEqual(region1.release_id, region0.release_id)

        # The existing table mechanism itself refuses the changed-away slice.
        v2_table = w.desk.existing_table(v2_key)
        with self.assertRaises(TableDoesNotSupport):
            v2_table.compose([(49, "east")])
        with self.assertRaises(TableDoesNotSupport):
            v2_table.compose([(50, "east")])

        # The east order still migrates to the licensed JIA venue, but each
        # now-unpublished sold issue is explicitly credited — never cut.
        rec = w.intake.migrate(pkg1, "KH-1003", "JIA", at=AFTERNOON_RUN)
        self.assertEqual(rec.status, STATUS_MIGRATED)
        self.assertEqual(rec.venue_code, "JIA")
        states = {d.issue_no: d.state for d in rec.issues}
        self.assertEqual(states["W48"], ISSUE_VENUE_HANDOVER)
        self.assertEqual(states["W49"], ISSUE_CREDIT)
        self.assertEqual(states["W50"], ISSUE_CREDIT)
        self.assertEqual(
            sorted(n.issue_no for n in w.line.registry.credit_notes
                   if n.subscriber_no == "KH-1003"),
            ["W49", "W50"],
        )

        # The handover-day first draft uses the earliest covered issue W48 and
        # is actually completed by the authorised JIA side on the v2 release.
        sub = w.intake.submit_first_issue(
            pkg1, "KH-1003", actor=JIA_ACTOR, at=AFTERNOON_RUN)
        self.assertEqual(sub.venue_code, "JIA")
        self.assertEqual(sub.actor, JIA_ACTOR)
        self.assertEqual(sub.issue_no, "W48")
        self.assertEqual(sub.release_id, v2_table.record.release_id)
        self.assertEqual(sub.exhibit_id,
                         v2_table.compose([(48, "east")]).exhibit_id)

        # The record is still found from the subscriber 刊号 at the old number.
        self.assertEqual(w.line.transition_for("KH-1003").first_submission.actor,
                         JIA_ACTOR)


class CrossRegionLicenseRevocationTests(unittest.TestCase):
    """Step 3: separately revoke one venue's single cross-region license."""

    def test_revoking_jia_east_cross_permit_blocks_only_the_east_intake(self):
        w = build_world()
        pkg = w.package()

        permit = w.venues["JIA"].licenses["XREG-JIA-E"]
        self.assertTrue(permit.valid)
        w.venues["JIA"].revoke_license("XREG-JIA-E")  # the single revocation
        self.assertFalse(permit.valid)
        self.assertIsNone(w.venues["JIA"].license_for("east"))
        # Home north license and YI's licenses are untouched.
        self.assertIsNotNone(w.venues["JIA"].license_for("north"))
        self.assertIsNotNone(w.venues["YI"].license_for("south"))
        self.assertIsNotNone(w.venues["YI"].license_for("north"))

        w.intake.run_ordinary_migration(pkg)

        # KH-1003 (east -> JIA cross permit) is refused at the audit.
        refused = w.line.transition_for("KH-1003")
        self.assertEqual(refused.status, STATUS_REFUSED)
        self.assertEqual(refused.venue_code, "JIA")
        self.assertTrue(any("XREG-JIA-E" in r or "east" in r
                            for r in refused.reasons),
                        msg=refused.reasons)
        self.assertIsNone(refused.destination_number)
        self.assertIsNone(refused.first_submission)

        # The authorised actor cannot complete the first draft for a refused
        # order; nothing was sent to any real number.
        with self.assertRaises(NotAuthorized):
            w.intake.submit_first_issue(
                pkg, "KH-1003", actor=JIA_ACTOR, at=AFTERNOON_RUN)
        self.assertFalse(
            any(e["event"] == "first-submission" and e["subscriber_no"] == "KH-1003"
                for e in w.line.registry.events))

        # Isolation: JIA's home-region north order still migrates and its
        # handover-day first draft is completed by JIA itself.
        kh1001 = w.line.transition_for("KH-1001")
        self.assertEqual(kh1001.status, STATUS_MIGRATED)
        sub_jia = w.intake.submit_first_issue(
            pkg, "KH-1001", actor=JIA_ACTOR, at=AFTERNOON_RUN)
        self.assertEqual(sub_jia.venue_code, "JIA")
        self.assertEqual(sub_jia.actor, JIA_ACTOR)

        # YI's south order is entirely unaffected and completes its draft.
        kh1004 = w.line.transition_for("KH-1004")
        self.assertEqual(kh1004.status, STATUS_MIGRATED)
        sub_yi = w.intake.submit_first_issue(
            pkg, "KH-1004", actor=YI_ACTOR, at=AFTERNOON_RUN)
        self.assertEqual(sub_yi.venue_code, "YI")
        self.assertEqual(sub_yi.actor, YI_ACTOR)

        # The refused east order's real sold obligations are judged now:
        # published east slices are reprised at the old number; the never
        # published W50-east becomes a credit note.
        resolved = w.intake.adjudicate_reprise_and_credit(
            pkg, "KH-1003", decided_by="supply-office",
            at=f"{HANDOVER_DATE}T15:00")
        self.assertEqual(resolved.status, STATUS_ADJUDICATED)
        states = {d.issue_no: d.state for d in resolved.issues}
        self.assertEqual(states["W48"], ISSUE_OLD_REPRISE)
        self.assertEqual(states["W49"], ISSUE_OLD_REPRISE)
        self.assertEqual(states["W50"], ISSUE_CREDIT)
        self.assertTrue(resolved.all_issues_accounted())

        # Final read-back strictly by 刊号 at the old number shows the real
        # arrangement and the audit trail.
        final = w.line.transition_for("KH-1003")
        self.assertEqual(final.status, STATUS_ADJUDICATED)
        self.assertIsNone(final.venue_code)
        events = [e["event"] for e in w.line.registry.events
                  if e.get("subscriber_no") == "KH-1003"]
        self.assertIn("migration-refused", events)
        self.assertIn("old-line-reprise", events)
        self.assertIn("credit-note", events)
        text = w.line.lookup("KH-1003")
        self.assertIn("状态=adjudicated", text)
        self.assertIn("old_line_reprise", text)
        self.assertIn("credit_note", text)


if __name__ == "__main__":
    unittest.main()
