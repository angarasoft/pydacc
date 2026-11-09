import unittest

from pydacc.odoo.access import AccessModel, AccessRow
from pydacc.odoo.domains import (
    ALL, DEFAULT_DOMAIN_PATTERNS, NONE, classify, is_unknown, region_and, region_not, region_or, region_text,
    scope_le, uncovered, widening,
)

PARTICIPANT = {**DEFAULT_DOMAIN_PATTERNS, "participant": ("current_approver_ids", "log_ids.user_id")}


def text(domain: str, patterns=None) -> str:
    return region_text(classify(domain, patterns).region)


class LeafTest(unittest.TestCase):
    def test_no_domain_is_every_record(self):
        for d in ("", "  ", "[]", "[ ]"):
            self.assertEqual(classify(d).region, ALL)
            self.assertEqual(text(d), "all")

    def test_the_user_is_own(self):
        for d in (
            "[('user_id', '=', user.id)]",
            "[('employee_id.partner_id', '=', user.partner_id.id)]",
            "[('partner_id', '=', user.partner_id.id)]",
            "[('build_id.user_id', '=', user.id)]",
            "[('user_id', 'in', user.ids)]",
        ):
            self.assertEqual(text(d), "own", d)

    def test_the_users_companies_are_company(self):
        for d in (
            "[('company_id', 'in', company_ids)]",
            "[('company_id', 'in', company_ids + [False])]",
            "[('leave_id.company_id', 'in', company_ids)]",
            "[('company_id', '=', user.company_id.id)]",
            "[('company_id', 'in', user.company_ids.ids)]",
            "[('company_id', '=', False)]",                 # shared records belong to the company scope
            "['|', ('company_id', '=', False), ('company_id', 'in', company_ids)]",
        ):
            self.assertEqual(text(d), "company", d)

    def test_a_field_pattern_names_the_class(self):
        self.assertEqual(text("[('is_subordinate_today', '=', True)]"), "subordinates_today")   # the default
        d = "['|', '|', ('author_id', '=', user.id), ('current_approver_ids', 'in', user.ids), ('log_ids.user_id', '=', user.id)]"
        self.assertEqual(text(d), "own", "without the project's patterns an approver is just the user")
        self.assertEqual(text(d, PARTICIPANT), "own | participant")
        self.assertEqual(text("[('x', 'any', [])]", {"own": ("x",)}), "own")        # a pattern wins over the operator
        self.assertEqual(text("[('team.*', '=', 1)]", {"participant": ("team.*",)}), "participant")

    def test_comparing_with_constants_says_nothing_of_whose_records(self):
        for d in ("[('state', '=', 'draft')]", "[('operation', '=', 'staff_change')]", "[('is_company', '=', False)]",
                  "[('application_id.name', '=', 'x'), ('year', '>=', 2020)]", "[('id', 'in', [1, 2])]"):
            self.assertEqual(text(d), "all", d)

    def test_unknown_leaves(self):
        for d in (
            "[('record_id', 'weird', 'read')]",                           # an operator the builder does not know
            "[('group_id', 'in', user.all_group_ids.ids)]",               # a group of the user is no ownership
            "[('user_id', '!=', user.id)]",                               # the others
            "[('date_to', '>', time.strftime('%Y'))]",                    # an expression
            "[('x', '=', f())]",
            "[('a', 'in', user.ids + company_ids)]",                      # mixed
            "[('company_id', '!=', company_ids)]",
        ):
            c = classify(d)
            self.assertTrue(is_unknown(c.region), d)
            self.assertEqual(text(d), "?")
            self.assertTrue(c.unknown, d)

    def test_the_access_operator_is_the_region_of_the_parent_record(self):
        c = classify("[('record_id', 'access', 'read')]")
        self.assertEqual(c.region, frozenset({frozenset({"parent:record_id"})}))
        self.assertEqual(c.unknown, ())
        self.assertEqual(text("[('record_id.log_id', 'access', 'read'), ('state', '=', 'a')]"), "parent:record_id.log_id")

    def test_unreadable_texts_are_unknown_and_say_why(self):
        for d, why in (("[('a', '=', 1)", "not a domain"), ("('a', '=', 1)", ""), ("['|']", "operator without"), ("[('a', 'b')]", "")):
            c = classify(d)
            self.assertTrue(is_unknown(c.region), d)
            self.assertIn(why, c.unknown[0])

    def test_shapes_the_builder_does_not_read_are_unknown(self):
        for d in ("'x'", "1", "[('a', '=', user.sudo().id)]", "[(1, '<', 2)]", "[(x, '=', 1)]", "[('a', 5, 1)]",
                  "[('a', '=', 1, 2)]", "[1]", "[('a', '=', user.id) if 1 else 2]"):
            c = classify(d)
            self.assertTrue(is_unknown(c.region), d)
            self.assertTrue(c.unknown, d)

    def test_a_negative_number_is_a_constant(self):
        self.assertEqual(text("[('amount', '>', -1)]"), "all")

    def test_true_and_false_leaves(self):
        self.assertEqual(classify("[(1, '=', 1)]").region, ALL)
        self.assertEqual(classify("[(0, '=', 1)]").region, NONE)
        self.assertEqual(text("[(0, '=', 1)]"), "none")


class CombineTest(unittest.TestCase):
    def test_and_narrows_and_keeps_the_known_class(self):
        self.assertEqual(text("[('state', '=', 'draft'), ('user_id', '=', user.id)]"), "own")
        self.assertEqual(text("['&', ('user_id', '=', user.id), ('company_id', 'in', company_ids)]"), "own+company")
        # an unknown leaf only narrows: beside a known class it is dropped
        self.assertEqual(text("[('x', '=', f()), ('user_id', '=', user.id)]"), "own")
        # but alone it stays unknown, even beside a filter
        self.assertEqual(text("[('x', '=', f()), ('state', '=', 'draft')]"), "?")

    def test_or_widens_and_one_unknown_makes_it_unknown(self):
        self.assertEqual(text("['|', ('user_id', '=', user.id), ('is_subordinate_today', '=', True)]"), "own | subordinates_today")
        self.assertEqual(text("['|', ('x', '=', f()), ('user_id', '=', user.id)]"), "? | own")
        self.assertTrue(is_unknown(classify("['|', ('x', '=', f()), ('user_id', '=', user.id)]").region))
        self.assertEqual(text("['|', ('state', '=', 'a'), ('user_id', '=', user.id)]"), "all")   # a filter alone frees the OR

    def test_all_records_swallows_an_unknown_branch(self):
        d = ("['|', ('access_ids', '=', False), '&', ('access_ids.active', '=', True), '|', '|', "
             "('access_ids.user_id', '=', user.id), ('access_ids.group_id', 'in', user.all_group_ids.ids), "
             "('access_ids.company_id', 'in', company_ids)]")
        self.assertEqual(text(d), "all")

    def test_a_conjunction_another_contains_is_dropped(self):
        d = "['|', ('user_id', '=', user.id), '&', ('user_id', '=', user.id), ('company_id', 'in', company_ids)]"
        self.assertEqual(text(d), "own")

    def test_negation_is_known_only_for_a_filter(self):
        self.assertEqual(text("['!', ('state', '=', 'draft')]"), "all")
        self.assertEqual(text("['!', (0, '=', 1)]"), "all")
        c = classify("['!', ('user_id', '=', user.id)]")
        self.assertTrue(is_unknown(c.region))
        self.assertIn("'!'", c.unknown[0])

    def test_region_algebra(self):
        own = frozenset({frozenset({"own"})})
        company = frozenset({frozenset({"company"})})
        self.assertEqual(region_and(own, company), frozenset({frozenset({"own", "company"})}))
        self.assertEqual(region_or(own, company), own | company)
        self.assertEqual(region_and(own, NONE), NONE)
        self.assertEqual(region_or(own, NONE), own)
        self.assertEqual(region_and(own, ALL), own)
        self.assertEqual(region_or(own, ALL), ALL)
        self.assertEqual(region_not(NONE), ALL)


class OrderTest(unittest.TestCase):
    def test_order_of_scopes(self):
        for a in ("own", "subordinates_today", "participant", "company", "all"):
            self.assertTrue(scope_le(a, a))
            self.assertTrue(scope_le(a, "all"))
        for a in ("own", "subordinates_today", "participant"):
            self.assertTrue(scope_le(a, "company"))
            self.assertFalse(scope_le("company", a))
            self.assertFalse(scope_le("all", a))
        self.assertFalse(scope_le("own", "participant"))
        self.assertFalse(scope_le("participant", "subordinates_today"))
        self.assertFalse(scope_le("all", "company"))

    def test_widening_is_what_the_contract_does_not_contain(self):
        own = frozenset({frozenset({"own"})})
        both = frozenset({frozenset({"own"}), frozenset({"participant"})})
        self.assertEqual(widening(own, {"own"}), [])
        self.assertEqual(widening(own, {"company"}), [])
        self.assertEqual(widening(own, {"participant"}), [frozenset({"own"})])
        self.assertEqual(widening(both, {"own"}), [frozenset({"participant"})])
        self.assertEqual(widening(both, {"own", "participant"}), [])
        self.assertEqual(widening(ALL, {"company"}), [frozenset()])
        self.assertEqual(widening(ALL, {"company", "all"}), [])
        # an intersection is within each of its classes
        both_at_once = frozenset({frozenset({"own", "participant"})})
        self.assertEqual(widening(both_at_once, {"participant"}), [])
        self.assertEqual(widening(NONE, set()), [])

    def test_uncovered_is_what_the_code_does_not_reach(self):
        own = frozenset({frozenset({"own"})})
        self.assertFalse(uncovered(own, "own"))
        self.assertTrue(uncovered(own, "company"))
        self.assertTrue(uncovered(own, "all"))
        self.assertFalse(uncovered(ALL, "all"))
        self.assertFalse(uncovered(ALL, "own"))
        self.assertFalse(uncovered(frozenset({frozenset({"company"})}), "own"))      # own is within company
        self.assertTrue(uncovered(NONE, "own"))
        # an intersection reaches only what is in both
        self.assertTrue(uncovered(frozenset({frozenset({"own", "participant"})}), "own"))


class ScopeRegionTest(unittest.TestCase):
    """AccessModel.scope_region: the rows OR, the restrictions that bind everyone AND."""

    def _model(self):
        m = AccessModel()
        m.rows = [
            AccessRow("a", "x.item", "g.worker", "r", "[('user_id', '=', user.id)]", ""),
            AccessRow("b", "x.item", "g.worker", "r", "[('is_subordinate_today', '=', True)]", ""),
            AccessRow("c", "x.item", "g.boss", "cru", "", ""),
            AccessRow("d", "x.note", "g.worker", "r", "[('record_id', 'weird', 'read')]", ""),
            AccessRow("e", "x.item", None, "crud", "[('company_id', 'in', company_ids)]", ""),
        ]
        return m

    def test_rows_or_and_restrictions_and(self):
        m = self._model()
        worker = m.matrix({"g.worker"})
        boss = m.matrix({"g.worker", "g.boss"})
        self.assertEqual(region_text(m.scope_region(worker, "x.item", "r").region), "own+company | subordinates_today+company")
        self.assertEqual(region_text(m.scope_region(boss, "x.item", "r").region), "company")      # a row without a domain frees r
        self.assertEqual(region_text(m.scope_region(boss, "x.item", "u").region), "company")

    def test_a_restriction_binds_only_the_operations_it_names(self):
        m = self._model()
        m.rows += [
            AccessRow("g", "x.thing", "g.boss", "cru", "", ""),
            AccessRow("h", "x.thing", None, "r", "[('company_id', 'in', company_ids)]", ""),
        ]
        boss = m.matrix({"g.boss"})
        self.assertEqual(region_text(m.scope_region(boss, "x.thing", "r").region), "company")
        self.assertEqual(region_text(m.scope_region(boss, "x.thing", "u").region), "all")

    def test_no_permission_no_records_and_unknown_is_reported(self):
        m = self._model()
        worker = m.matrix({"g.worker"})
        self.assertEqual(m.scope_region(worker, "x.item", "d").region, NONE)
        self.assertEqual(m.scope_region(worker, "x.nothing", "r").region, NONE)
        got = m.scope_region(worker, "x.note", "r")
        self.assertTrue(is_unknown(got.region))
        self.assertEqual(got.unknown, ("('record_id', 'weird', 'read')",))

    def _logs(self, parent_of=None):
        """x.log rows inherit from the parent x.item (record_id); x.item is own for the worker, all for the boss."""
        m = AccessModel()
        m.rows = [
            AccessRow("a", "x.item", "g.worker", "r", "[('user_id', '=', user.id)]", ""),
            AccessRow("b", "x.item", "g.boss", "ru", "", ""),
            AccessRow("c", "x.log", "g.worker", "ru", "[('record_id', 'access', 'read')]", ""),
            AccessRow("d", "x.log", "g.other", "r", "[('record_id', 'access', 'read')]", ""),
            AccessRow("e", "x.item", None, "r", "[('company_id', 'in', company_ids)]", ""),
        ]
        return m, (parent_of or (lambda model, path: {("x.log", "record_id"): "x.item"}.get((model, path))))

    def test_a_row_that_inherits_from_the_parent_reaches_what_the_role_reaches_there(self):
        m, parent_of = self._logs()
        worker, boss = m.matrix({"g.worker"}), m.matrix({"g.worker", "g.boss"})
        self.assertEqual(region_text(m.scope_region(worker, "x.log", "r", parent_of=parent_of).region), "own+company")
        self.assertEqual(region_text(m.scope_region(boss, "x.log", "r", parent_of=parent_of).region), "company")
        # the same operation: the worker cannot update parents, so the row gives nothing for u
        self.assertEqual(m.scope_region(worker, "x.log", "u", parent_of=parent_of).region, NONE)
        self.assertEqual(region_text(m.scope_region(boss, "x.log", "u", parent_of=parent_of).region), "all")   # the company rule binds r only

    def test_a_parent_the_role_cannot_reach_gives_nothing(self):
        m, parent_of = self._logs()
        other = m.matrix({"g.other"})
        self.assertEqual(other["x.log"]["r"], frozenset({"[('record_id', 'access', 'read')]"}))     # the matrix lists it …
        got = m.scope_region(other, "x.log", "r", parent_of=parent_of)
        self.assertEqual((got.region, got.unknown), (NONE, ()))                                       # … the region is empty

    def test_a_parent_row_adds_to_the_other_rows(self):
        m, parent_of = self._logs()
        m.rows.append(AccessRow("f", "x.log", "g.worker", "r", "[('user_id', '=', user.id)]", ""))
        worker = m.matrix({"g.worker"})
        self.assertEqual(region_text(m.scope_region(worker, "x.log", "r", parent_of=parent_of).region), "own")

    def test_an_unknown_comodel_is_unknown_and_says_which(self):
        m, _ = self._logs()
        got = m.scope_region(m.matrix({"g.worker"}), "x.log", "r")
        self.assertTrue(is_unknown(got.region))
        self.assertIn("the comodel of x.log.record_id is not found", got.unknown[0])
        got = m.scope_region(m.matrix({"g.worker"}), "x.log", "r", parent_of=lambda model, path: None)
        self.assertTrue(is_unknown(got.region))

    def test_a_parent_that_cannot_be_read_makes_the_child_unknown_and_names_its_leaf(self):
        m, parent_of = self._logs()
        m.rows += [
            AccessRow("x", "x.item", "g.third", "u", "[('record_id', 'weird', 'read')]", ""),
            AccessRow("y", "x.log", "g.third", "u", "[('record_id', 'access', 'read')]", ""),
        ]
        got = m.scope_region(m.matrix({"g.third"}), "x.log", "u", parent_of=parent_of)
        self.assertTrue(is_unknown(got.region))
        self.assertIn("('record_id', 'weird', 'read')", got.unknown)

    def test_parents_are_followed_up_the_chain_and_a_cycle_adds_nothing(self):
        m = AccessModel()
        m.rows = [
            AccessRow("a", "x.top", "g.w", "r", "[('user_id', '=', user.id)]", ""),
            AccessRow("b", "x.mid", "g.w", "r", "[('top_id', 'access', 'read')]", ""),
            AccessRow("c", "x.low", "g.w", "r", "[('mid_id', 'access', 'read')]", ""),
            # a cycle: x.a and x.b are each as readable as the other, and x.a is also readable by company
            AccessRow("d", "x.a", "g.w", "r", "['|', ('b_id', 'access', 'read'), ('company_id', 'in', company_ids)]", ""),
            AccessRow("e", "x.b", "g.w", "r", "[('a_id', 'access', 'read')]", ""),
        ]
        comodels = {("x.mid", "top_id"): "x.top", ("x.low", "mid_id"): "x.mid", ("x.a", "b_id"): "x.b", ("x.b", "a_id"): "x.a"}
        parent_of = lambda model, path: comodels.get((model, path))
        matrix = m.matrix({"g.w"})
        self.assertEqual(region_text(m.scope_region(matrix, "x.low", "r", parent_of=parent_of).region), "own")
        self.assertEqual(region_text(m.scope_region(matrix, "x.a", "r", parent_of=parent_of).region), "company")
        self.assertEqual(region_text(m.scope_region(matrix, "x.b", "r", parent_of=parent_of).region), "company")

    def test_a_known_restriction_narrows_an_unreadable_row(self):
        m = self._model()
        m.rows.append(AccessRow("f", "x.note", None, "r", "[('company_id', 'in', company_ids)]", ""))
        got = m.scope_region(m.matrix({"g.worker"}), "x.note", "r")
        self.assertEqual(region_text(got.region), "company")      # unknown AND company is within company
        self.assertEqual(got.unknown, ())


if __name__ == "__main__":
    unittest.main()
