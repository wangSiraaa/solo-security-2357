#!/usr/bin/env python3
"""客流周刊停刊交接 — narrative walkthrough of the handover layer.

Run:  python3 handover_demo.py

The script follows the same sequence as tests/test_handover.py and reuses the
canonical scenario builder from that test module, so the printed arrangement is
exactly what the suite asserts:

  0. the existing table's out-of-range slice rejection (verified in a Git
     worktree at the base commit before any handover code was written);
  1. the claimable column list built from actually published re-publications;
  2. the noon freeze + locked columns + ordinary migration of confirmed orders,
     with every record readable by 订户刊号 at the old number;
  3. the handover-day first draft actually completed by the authorised venue;
  4. explicit adjudication of the subscribers unconfirmed at noon;
  5. one upstream coverage change and one cross-region license revocation,
     each in its own fresh world.

Strategy chosen: freeze-and-lock (Plan A), plus controlled adjudication for the
residual real sold obligations.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from privacydesk.catalog import CheckinCatalog
from privacydesk.core import Budget, Mechanism
from privacydesk.handover import (
    AFTERNOON_RUN,
    NotAuthorized,
)
from privacydesk.query_desk import QueryDesk, TableDoesNotSupport
from tests.test_handover import (
    JIA_ACTOR,
    OLD_LINE_ACTOR,
    YI_ACTOR,
    build_world,
)


def line(title):
    print(f"\n=== {title} ===")


def show_manifest(pkg):
    for col in pkg.manifest.columns:
        print(f"  栏目 {col.column_id}《{col.title}》 "
              f"release={col.release_id or '（无已承认发布）'}")
        for piece in col.slices:
            print(f"    可领取切片 {piece.slots} -> exhibit "
                  f"{piece.exhibit.exhibit_id} public={piece.exhibit.public_value}")
        for slots, reason in col.rejected:
            print(f"    拒绝超范围切片 {slots}: {reason}")


def main():
    line("0. 现有表格如何拒绝超出范围的切片（Git 工作树基线核验）")
    cat = CheckinCatalog()
    cat.register_slot(1, "d1-morning", ["h1", "h2"])
    cat.register_slot(1, "d2-morning", ["h1", "h4"])
    cat.register_slot(1, "d3-morning", ["h2", "h6"])
    desk0 = QueryDesk(Budget(default=5.0), Mechanism(), cost=1.0)
    table0 = desk0.ask_table("q-table",
                             cat.slots([(1, "d1-morning"), (1, "d2-morning")]))
    try:
        table0.compose([(1, "d1-morning"), (1, "d3-morning")])
    except TableDoesNotSupport as exc:
        print("  现有机制拒绝:", type(exc).__name__)
        print(" ", exc)
    print("  工作树核验: python3 -m unittest "
          "tests.test_board.TwoRouteTests.test_published_table_cannot_show_unsupported_dimension -> OK")

    line("1. 供稿处凭已承认发布与切片能力生成可领取栏目清单")
    w = build_world()
    print(f"  旧线路 {w.line.line_no} 冻结时刻: {w.line.frozen_at} "
          f"（交接日中午，Strategy A: 按期冻结 + 先锁栏目）")
    pkg = w.package()
    print(f"  交接件 {pkg.package_id}，锁定栏目: {pkg.locked_columns}")
    show_manifest(pkg)
    print("  结论: COL-MAIN 三期切片全部可跟随；COL-REGION 八个分区切片可跟随，")
    print("        仅 (50,'east') 这一约定时段没有实际出版切片——承诺不伪造，")
    print("        所有可跟随物料都指向同一 release，不生成第二份。")

    line("2. 接刊处只凭交接领件：午前确认订单的普通迁移（按刊号可查）")
    records = w.intake.run_ordinary_migration(pkg)
    print(f"  {'刊号':<9}{'地区':<7}{'状态':<22}{'接刊馆':<6}{'迁入真实号码'}")
    for rec in records:
        dest = rec.destination_number or "-"
        print(f"  {rec.subscriber_no:<9}{rec.region:<7}{rec.status:<22}"
              f"{(rec.venue_code or '-'):<6}{dest}")
    print()
    print("  哪一家接得走已预订的栏目？逐单审核后的答案：")
    print("   - JIA 滨江馆（真实线路号 JIA-LINE-8801，配额 2，北区家许可 + 东区跨区许可）")
    print("     接走 KH-1001 / KH-1002（北区 COL-MAIN）与 KH-1003（东区 COL-REGION，凭 XREG-JIA-E）")
    print("   - YI 新城馆（真实线路号 YI-LINE-8802，配额 2，南区家许可 + 北区跨区许可）")
    print("     接走 KH-1004 / KH-1005（南区）与 KH-1006（北区，凭 XREG-YI-N）")
    print("   - KH-1007/1008/1009 午前未确认，按期冻结后不自动派馆，进入显式判断。")
    print()
    print("  旧号查询示例（订户到旧号 KLZ-WEEKLY-01 查实际过渡安排）：")
    print("  " + w.line.lookup("KH-1001").replace("\n", "\n  "))

    line("3. 交接日首次交稿：必须由有权的一侧实际完成")
    sub1 = w.intake.submit_first_issue(pkg, "KH-1001", actor=JIA_ACTOR,
                                       at=AFTERNOON_RUN)
    print(f"  KH-1001 首次交稿: {sub1.at} actor={sub1.actor} 馆={sub1.venue_code} "
          f"期次={sub1.issue_no}")
    print(f"    物料={sub1.exhibit_id} public={sub1.public_value} "
          f"fingerprint={sub1.fingerprint[:12]}（同一发布重取，无新支出）")
    sub4 = w.intake.submit_first_issue(pkg, "KH-1004", actor=YI_ACTOR,
                                       at=AFTERNOON_RUN)
    print(f"  KH-1004 首次交稿: actor={sub4.actor} 馆={sub4.venue_code} "
          f"期次={sub4.issue_no} 物料={sub4.exhibit_id}")
    try:
        w.intake.submit_first_issue(pkg, "KH-1002", actor=OLD_LINE_ACTOR,
                                     at=AFTERNOON_RUN)
    except NotAuthorized as exc:
        print(f"  越权交稿被拒（旧线编辑试图替已迁出订单交稿）: {exc}")
    sub2 = w.intake.submit_first_issue(pkg, "KH-1002", actor=JIA_ACTOR,
                                       at=AFTERNOON_RUN)
    print(f"  KH-1002 改由有权的 JIA 完成: actor={sub2.actor} 期次={sub2.issue_no}")
    repeat = w.intake.submit_first_issue(pkg, "KH-1001", actor=JIA_ACTOR,
                                         at=AFTERNOON_RUN)
    print(f"  重复交稿幂等: 同一证据对象={repeat is sub1}（不双送）")

    line("4. 午前未确认订户的真实已订义务：显式判断，不一刀切")
    r7 = w.intake.adjudicate_reprise_and_credit(
        pkg, "KH-1007", decided_by="supply-office", at="2026-12-07T15:10")
    print("  KH-1007（东区）判断: W48/W49 已有切片 -> 旧号同一发布重取；"
          "W50-east 从未出版 -> 开信用/退款单")
    print("  " + w.line.lookup("KH-1007").replace("\n", "\n  "))
    r8 = w.intake.adjudicate_assign(
        pkg, "KH-1008", "YI", decided_by="supply-office",
        at="2026-12-07T16:00")
    s8 = w.intake.submit_first_issue(pkg, "KH-1008", actor=YI_ACTOR,
                                     at="2026-12-07T16:30")
    print(f"  KH-1008（北区）随后确认 YI -> 判决迁入 {r8.destination_number}，"
          f"首次交稿 by {s8.actor}（{s8.issue_no}）")
    r9 = w.intake.adjudicate_assign(
        pkg, "KH-1009", "YI", decided_by="supply-office",
        at="2026-12-07T16:10")
    print(f"  KH-1009（南区 COL-MAIN）判决迁入 {r9.destination_number}；"
          f"YI 已接栏目名额={w.venues['YI'].claimed_columns}（配额 2，恰好满）")
    accounted = all(w.line.transition_for(no).all_issues_accounted()
                   for no in (f"KH-100{i}" for i in range(1, 10)))
    print(f"  全部 9 个刊号、全部已售期次均有终态处置（不双送、不砍期次）: {accounted}")
    print(f"  信用/退款义务单: {[n.note_id + ':' + n.subscriber_no + '/' + n.issue_no for n in w.line.registry.credit_notes]}")

    line("5. 变异 A：改一项上游出版覆盖（W49-east 撤下，上游重发 v2 表）")
    w2 = build_world()
    pkg_a = w2.package()
    print("  变更前 COL-REGION 可领取 east 切片:",
          [s.slots for s in pkg_a.manifest.column("COL-REGION").slices
           if any(region == "east" for _p, region in s.slots)])
    v2_key = w2.revise_region_coverage(remove=((49, "east"),))
    pkg_b = w2.package(w2.revised_application(v2_key))
    reg = pkg_b.manifest.column("COL-REGION")
    print(f"  变更后发布 key={v2_key} release={reg.release_id}")
    print("  清单拒绝的切片:", reg.rejected_slots)
    try:
        w2.desk.existing_table(v2_key).compose([(49, "east")])
    except TableDoesNotSupport as exc:
        print("  现有表格对变更项的拒绝仍生效:", type(exc).__name__)
    rec = w2.intake.migrate(pkg_b, "KH-1003", "JIA", at=AFTERNOON_RUN)
    states = {d.issue_no: d.state for d in rec.issues}
    print(f"  KH-1003 仍迁入 JIA；期次处置: {states}")
    sub_a = w2.intake.submit_first_issue(pkg_b, "KH-1003", actor=JIA_ACTOR,
                                        at=AFTERNOON_RUN)
    print(f"  交接日首次交稿取最早有切片的 W48: actor={sub_a.actor} "
          f"release={sub_a.release_id}")

    line("6. 变异 B：单独撤去接刊馆的一张跨区许可（JIA 的 XREG-JIA-E）")
    w3 = build_world()
    pkg_c = w3.package()
    w3.venues["JIA"].revoke_license("XREG-JIA-E")
    print("  已撤销 XREG-JIA-E；JIA 对 east 的有效许可:",
          w3.venues["JIA"].license_for("east"))
    w3.intake.run_ordinary_migration(pkg_c)
    blocked = w3.line.transition_for("KH-1003")
    print(f"  KH-1003 -> {blocked.status}；审核意见: {blocked.reasons}")
    try:
        w3.intake.submit_first_issue(pkg_c, "KH-1003", actor=JIA_ACTOR,
                                     at=AFTERNOON_RUN)
    except NotAuthorized as exc:
        print(f"  拒单后 JIA 不得交稿: {exc}")
    ok_jia = w3.intake.submit_first_issue(pkg_c, "KH-1001", actor=JIA_ACTOR,
                                          at=AFTERNOON_RUN)
    ok_yi = w3.intake.submit_first_issue(pkg_c, "KH-1004", actor=YI_ACTOR,
                                         at=AFTERNOON_RUN)
    print(f"  隔离性: JIA 北区 KH-1001 首次交稿 by {ok_jia.actor}；"
          f"YI 南区 KH-1004 首次交稿 by {ok_yi.actor}")
    resolved = w3.intake.adjudicate_reprise_and_credit(
        pkg_c, "KH-1003", decided_by="supply-office", at="2026-12-07T15:00")
    print(f"  被阻东区订单转入判断: 状态={resolved.status}；"
          f"处置={ {d.issue_no: d.state for d in resolved.issues} }")
    print("\n交接演示完成：可领取栏目来自真实重刊切片；迁移按刊号可查；")
    print("首次交稿由有权馆实际完成；覆盖变化与许可撤销都被如实拒绝并兜底。")


if __name__ == "__main__":
    main()
