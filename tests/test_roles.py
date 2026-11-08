import tempfile
import unittest
from pathlib import Path

from pydacc.config import load_roles_config
from pydacc.roles import (
    RolesFile, compose_roles, discover_roles, load_role_model, load_role_set, load_roles_file, roles_check,
)
from pydacc.spec import Role, Technical, role, technical, zone
from pydacc.stories import modules

from tests.roles_fixture import SNAPSHOTS, mini_project, module, write


class SpecTest(unittest.TestCase):
    def test_a_base_role_gets_the_defaults(self):
        r = role("boss", title="Boss", who="w", groups=("m.g",))
        self.assertEqual((r.kind, r.companies, r.extends), ("profile", "one", False))

    def test_a_supplement_leaves_title_kind_and_companies_unset(self):
        r = role("boss", extends=True, groups=["m.g"])
        self.assertEqual((r.title, r.who, r.kind, r.companies, r.extends), ("", "", "", "", True))
        self.assertEqual(r.groups, ("m.g",))

    def test_wrong_shapes_are_refused_when_written(self):
        with self.assertRaises(TypeError):
            role("a", groups="m.g")                  # a bare string
        with self.assertRaises(TypeError):
            role("a", zones=("head",))
        with self.assertRaises(TypeError):
            role("a", extends="yes")
        with self.assertRaises(ValueError):
            role("a", kind="job")
        with self.assertRaises(ValueError):
            role("a", companies="few")
        with self.assertRaises(TypeError):
            zone("head")                              # level is required
        with self.assertRaises(TypeError):
            technical("m.g", None)

    def test_kinds_and_zones(self):
        r = role("a", kind="duty", companies="many", zones=[zone("head", level="company")])
        self.assertEqual((r.kind, r.companies, r.zones[0].level), ("duty", "many", "company"))


class ConfigTest(unittest.TestCase):
    def _cfg(self, text):
        root = Path(tempfile.mkdtemp())
        write(root / "pydacc.toml", text)
        return load_roles_config(root)

    def test_defaults_without_a_file_or_section(self):
        cfg = load_roles_config(Path(tempfile.mkdtemp()))
        self.assertEqual((cfg.snapshots, cfg.zone_model, cfg.zone_field, cfg.skip_layers, cfg.story_role),
                         (None, None, "code", (), "off"))
        self.assertEqual(self._cfg("[[checks]]\nname='x'\ncommand=['y']\n"), cfg)

    def test_values(self):
        cfg = self._cfg('[roles]\nsnapshots = "a/b"\nzone_model = "z.m"\nzone_field = "c"\nskip_layers = ["test"]\n'
                        'story_role = "warn"\n[roles.external_groups]\n"mail.g" = ["base.group_user"]\n')
        self.assertEqual((cfg.snapshots, cfg.zone_model, cfg.zone_field, cfg.skip_layers, cfg.story_role),
                         ("a/b", "z.m", "c", ("test",), "warn"))
        self.assertEqual(cfg.external_groups, {"mail.g": ("base.group_user",)})

    def test_bad_values_are_refused(self):
        for text in ('[roles]\nsnapshots = "/abs"\n', '[roles]\nsnapshots = "../out"\n', '[roles]\nsnapshots = 3\n',
                     '[roles]\nskip_layers = "test"\n', '[roles]\nstory_role = "loud"\n',
                     '[roles.external_groups]\n"a.b" = "base.group_user"\n'):
            with self.assertRaises(ValueError, msg=text):
                self._cfg(text)


def _compose(*files: tuple[str, str, str], depends=None):
    """files: (module, roles.py source, layer) written under a fresh tree; returns the RoleSet."""
    root = Path(tempfile.mkdtemp())
    depends = depends or {}
    for name, source, layer in files:
        mod = module(root, layer, name, depends.get(name, ["base"]), [])
        write(mod / "security" / "roles.py", source)
    mods, _ = modules(root)
    loaded = []
    for f in discover_roles(root):
        roles, tech = load_roles_file(f)
        loaded.append((f, roles, tech))
    return compose_roles(loaded, mods), root


HEAD = "from pydacc.spec import role, technical, zone\n"


def _base(key="boss", extra="", groups='("a.group_x",)'):
    return f'{key!r}, title="T", who="W", groups={groups}{extra}'


class ComposeTest(unittest.TestCase):
    def test_supplements_merge_groups_includes_and_zones(self):
        rs, _ = _compose(
            ("a", HEAD + f'ROLES = (role("worker", title="W", who="w", groups=("a.g",)), role({_base(extra=", zones=(zone(\'z\', level=\'company\'),)")}),)', "base"),
            ("b", HEAD + 'ROLES = (role("boss", extends=True, groups=("b.h",), includes=("worker",), zones=(zone("y", level="department"),)),)', "base"),
            depends={"b": ["a"]},
        )
        self.assertEqual(rs.problems, [])
        boss = rs.roles["boss"]
        self.assertEqual(boss.groups, ("a.group_x", "b.h"))
        self.assertEqual(boss.includes, ("worker",))
        self.assertEqual([z.code for z in boss.zones], ["z", "y"])
        self.assertEqual(boss.modules, ("a", "b"))
        self.assertEqual(rs.effective_groups("boss"), ("a.g", "a.group_x", "b.h"))

    def test_supplements_apply_in_dependency_order_not_alphabetical(self):
        rs, _ = _compose(
            ("m0", HEAD + 'ROLES = (role("boss", title="t", who="w", groups=("m0.g",)),)', "base"),
            ("zz", HEAD + 'ROLES = (role("boss", extends=True, groups=("zz.g",)),)', "base"),
            ("aa", HEAD + 'ROLES = (role("boss", extends=True, groups=("aa.g",)),)', "base"),
            depends={"zz": ["m0"], "aa": ["zz"]},
        )
        self.assertEqual(rs.problems, [])
        self.assertEqual(rs.roles["boss"].modules, ("m0", "zz", "aa"))
        self.assertEqual(rs.roles["boss"].groups, ("m0.g", "zz.g", "aa.g"))

    def test_includes_are_transitive_and_effective_groups_sorted(self):
        rs, _ = _compose(("a", HEAD + (
            'ROLES = (role("x", title="x", who="x", groups=("a.gx",)),'
            ' role("y", title="y", who="y", groups=("a.gy",), includes=("x",)),'
            ' role("z", title="z", who="z", groups=("a.gz",), includes=("y",)))'), "base"))
        self.assertEqual(rs.included("z"), ["x", "y"])
        self.assertEqual(rs.effective_groups("z"), ("a.gx", "a.gy", "a.gz"))

    def test_structural_problems(self):
        rs, _ = _compose(
            ("a", HEAD + (
                'ROLES = (role("boss", title="", who="", groups=("a.g",)),'      # empty title/who
                ' role("Bad-Key", title="t", who="w", groups=("a.g",)),'          # key
                ' role("empty", title="t", who="w"),'                             # grants nothing
                ' role("far", title="t", who="w", groups=("c.g",)),'              # module c is not a dependency
                ' role("inc", title="t", who="w", includes=("ghost", "inc", "late")),'
                ' role("two", title="t", who="w", groups=("a.g",)),'
                ' role("two", title="t", who="w", groups=("a.g",)))'), "base"),
            ("b", HEAD + (
                'ROLES = (role("late", title="t", who="w", groups=("b.g",)),'
                ' role("orphan", extends=True, groups=("b.g",)),'
                ' role("boss", extends=True, title="again", kind="duty", groups=("b.g",)))'), "base"),
            ("c", HEAD + 'ROLES = (role("far2", title="t", who="w", groups=("c.g",)),)', "base"),
            depends={"b": ["a"]},
        )
        text = "\n".join(rs.problems)
        self.assertIn("role 'boss': empty 'title'", text)
        self.assertIn("role 'boss': empty 'who'", text)
        self.assertIn("role key 'Bad-Key' must be snake_case", text)
        self.assertIn("role 'empty': grants nothing", text)
        self.assertIn("role 'far': group c.g: module 'c' is not 'a' or one of its dependencies", text)
        self.assertIn("role 'inc': includes unknown role 'ghost'", text)
        self.assertIn("role 'inc': includes itself", text)
        self.assertIn("role 'inc': includes 'late', declared in 'b', which 'a' does not depend on", text)
        self.assertIn("role 'two' is declared more than once", text)
        self.assertIn("role 'orphan': extends=True but no module declares the role", text)
        self.assertIn("role 'boss' (extends): must not set 'title'", text)
        self.assertIn("role 'boss' (extends): must not set 'kind'", text)

    def test_a_supplement_needs_a_dependent_module(self):
        rs, _ = _compose(
            ("a", HEAD + 'ROLES = (role("boss", title="t", who="w", groups=("a.g",), ),'
                         ' role("self", title="t", who="w", groups=("a.g",)), role("self", extends=True, groups=("a.h",)))', "base"),
            ("b", HEAD + 'ROLES = (role("boss", extends=True, groups=("b.g",)),)', "base"),   # b does not depend on a
        )
        text = "\n".join(rs.problems)
        self.assertIn("role 'boss' (extends): module 'a' (declares the role) is not in the depends closure of 'b'", text)
        self.assertIn("role 'self' (extends): must supplement a role of another module", text)
        self.assertEqual(rs.roles["boss"].groups, ("a.g",))   # the broken supplement is not applied

    def test_includes_cycle(self):
        rs, _ = _compose(("a", HEAD + (
            'ROLES = (role("p", title="t", who="w", includes=("q",)), role("q", title="t", who="w", includes=("r",)),'
            ' role("r", title="t", who="w", includes=("p",), groups=("a.g",)))'), "base"))
        cycles = [p for p in rs.problems if "includes cycle" in p]
        self.assertEqual(len(cycles), 1)
        self.assertIn("p -> q -> r -> p", cycles[0])
        self.assertEqual(rs.included("p"), ["q", "r"])   # terminates

    def test_a_cycle_that_does_not_contain_the_start_terminates_and_is_reported_once(self):
        rs, _ = _compose(("a", HEAD + (
            'ROLES = (role("a1", title="t", who="w", includes=("b1",)), role("b1", title="t", who="w", includes=("c1",)),'
            ' role("c1", title="t", who="w", includes=("b1",), groups=("a.g",)))'), "base"))
        cycles = [p for p in rs.problems if "includes cycle" in p]
        self.assertEqual(len(cycles), 1)
        self.assertIn("b1 -> c1 -> b1", cycles[0])

    def test_base_is_always_a_dependency(self):
        rs, _ = _compose(("a", HEAD + 'ROLES = (role("p", title="t", who="w", groups=("base.group_user",)),)\n'
                                      'TECHNICAL = (technical("base.group_system", "platform"),)', "base"),
                         depends={"a": ["mail"]})
        self.assertEqual(rs.problems, [])

    def test_a_zone_with_two_levels_is_a_conflict(self):
        rs, _ = _compose(("a", HEAD + (
            'ROLES = (role("p", title="t", who="w", zones=(zone("z", level="company"), zone("z", level="department"))),)'), "base"))
        self.assertTrue(any("zone 'z' has two levels" in p for p in rs.problems))

    def test_technical_groups(self):
        rs, _ = _compose(
            ("a", HEAD + 'TECHNICAL = (technical("a.g", "implied only"), technical("a.h", " "), technical("bad", "r"),'
                         ' technical("c.g", "r"))', "base"),
            ("b", HEAD + 'TECHNICAL = (technical("a.g", "again"),)', "base"),
            depends={"b": ["a"]},
        )
        text = "\n".join(rs.problems)
        self.assertIn("technical 'a.h': empty reason", text)
        self.assertIn("technical 'bad': expected a full group id", text)
        self.assertIn("technical 'c.g': module 'c' is not 'a' or one of its dependencies", text)
        self.assertIn("technical 'a.g': declared twice (also in addons/base/a/security/roles.py)", text)
        self.assertEqual(rs.technical["a.g"].reason, "implied only")


class LoadTest(unittest.TestCase):
    def test_discovery_loading_and_stamping(self):
        root = mini_project()
        files = discover_roles(root, skip_layers=("test",))
        self.assertEqual([f.module for f in files], ["mini_core", "mini_hr"])
        rs = load_role_set(root, load_roles_config(root))
        self.assertEqual(rs.problems, [])
        self.assertEqual(sorted(rs.roles), ["boss", "worker"])
        self.assertEqual(rs.roles["boss"].module, "mini_core")
        self.assertEqual(rs.roles["boss"].modules, ("mini_core", "mini_hr"))
        self.assertEqual(rs.technical["mini_core.group_audit"].module, "mini_core")

    def test_no_roles_means_no_registry(self):
        root = Path(tempfile.mkdtemp())
        module(root, "base", "m", ["base"], [])
        self.assertIsNone(load_role_set(root, load_roles_config(root)))
        self.assertIsNone(load_role_model(root))
        self.assertEqual(roles_check(root), ([], []))

    def test_a_broken_file_is_reported_not_raised(self):
        root = mini_project()
        write(root / "addons" / "base" / "mini_hr" / "security" / "roles.py", "ROLES = (role('x'),)\n")
        rs = load_role_set(root, load_roles_config(root))
        self.assertTrue(any("mini_hr/security/roles.py: name 'role' is not defined" in p for p in rs.problems))
        write(root / "addons" / "base" / "mini_hr" / "security" / "roles.py", "X = 1\n")
        rs = load_role_set(root, load_roles_config(root))
        self.assertTrue(any("defines neither ROLES nor TECHNICAL" in p for p in rs.problems))
        write(root / "addons" / "base" / "mini_hr" / "security" / "roles.py", "ROLES = ('boss',)\n")
        rs = load_role_set(root, load_roles_config(root))
        self.assertTrue(any("ROLES must contain role(" in p for p in rs.problems))


class CheckTest(unittest.TestCase):
    def _ready(self):
        """The fixture with its snapshots written, so only the change under test shows."""
        from pydacc.roles_snapshot import compute

        root = mini_project()
        model = load_role_model(root)
        for name, text in compute(model).items():
            write(root / SNAPSHOTS / name, text)
        return root

    def test_a_consistent_project_has_no_hard_problems(self):
        root = self._ready()
        hard, soft = roles_check(root)
        self.assertEqual(hard, [])
        self.assertEqual(len(soft), 1)
        self.assertIn("model core.secret has no access rows", soft[0])

    def test_a_group_in_no_role_is_an_error_but_a_skipped_layer_is_not(self):
        root = self._ready()
        sec = root / "addons" / "base" / "mini_hr" / "security" / "security.xml"
        write(sec, sec.read_text().replace("</odoo>", '<record id="group_stray" model="res.groups"><field name="name">s</field></record></odoo>'))
        hard, _ = roles_check(root)
        self.assertEqual(len([p for p in hard if "is in no role and not declared technical" in p]), 1)
        self.assertIn("group mini_hr.group_stray", "\n".join(hard))
        self.assertNotIn("mini_test.group_t", "\n".join(hard))   # layer `test` is skipped

    def test_unknown_group_and_zone_in_a_role(self):
        root = self._ready()
        roles = root / "addons" / "base" / "mini_core" / "security" / "roles.py"
        write(roles, roles.read_text().replace('"mini_core.group_worker",)', '"mini_core.group_nope",)')
              .replace('zone("head"', 'zone("tail"'))
        hard, _ = roles_check(root)
        text = "\n".join(hard)
        self.assertIn("role 'worker': unknown group mini_core.group_nope", text)
        self.assertIn("role 'boss': unknown zone 'tail' (no record of mini.zone with code='tail')", text)
        # worker lost its group, so the old one is now in no role
        self.assertIn("group mini_core.group_worker is in no role", text)

    def test_zones_are_not_checked_without_a_zone_model(self):
        root = self._ready()
        write(root / "pydacc.toml", f'[roles]\nsnapshots = "{SNAPSHOTS}"\nskip_layers = ["test"]\n')
        roles = root / "addons" / "base" / "mini_core" / "security" / "roles.py"
        write(roles, roles.read_text().replace('zone("head"', 'zone("tail"'))
        self.assertEqual(roles_check(root)[0], [])

    def test_a_technical_group_that_a_role_names_is_a_warning(self):
        root = self._ready()
        roles = root / "addons" / "base" / "mini_core" / "security" / "roles.py"
        write(roles, roles.read_text().replace('groups=("mini_core.group_worker",)', 'groups=("mini_core.group_worker", "mini_core.group_audit")'))
        hard, soft = roles_check(root)
        self.assertTrue(any("group mini_core.group_audit is declared technical but a role names it" in w for w in soft))

    def test_dead_groups_and_models_without_rows_are_warnings(self):
        root = self._ready()
        sec = root / "addons" / "base" / "mini_hr" / "security" / "security.xml"
        write(sec, sec.read_text().replace("</odoo>", '<record id="group_dead" model="res.groups"><field name="name">d</field></record></odoo>'))
        roles = root / "addons" / "base" / "mini_hr" / "security" / "roles.py"
        write(roles, roles.read_text().replace('groups=("mini_hr.group_hr",)', 'groups=("mini_hr.group_hr", "mini_hr.group_dead")'))
        _, soft = roles_check(root)
        text = "\n".join(soft)
        self.assertIn("group mini_hr.group_dead has no access rows and no use in code, views or data", text)
        self.assertNotIn("group mini_hr.group_hr has no access rows", text)
        self.assertNotIn("core.wizard", text)    # transient and abstract models need no rows
        self.assertNotIn("core.mixin", text)

    def _with_group(self, root, gid_name="group_calls"):
        sec = root / "addons" / "base" / "mini_hr" / "security" / "security.xml"
        write(sec, sec.read_text().replace(
            "</odoo>", f'<record id="{gid_name}" model="res.groups"><field name="name">d</field>'
                       f'<field name="implied_ids" eval="[(4, ref(\'group_hr\'))]"/></record></odoo>'))
        roles = root / "addons" / "base" / "mini_hr" / "security" / "roles.py"
        write(roles, roles.read_text().replace(
            'groups=("mini_hr.group_hr",)', f'groups=("mini_hr.group_hr", "mini_hr.{gid_name}")'))

    def test_a_group_used_by_code_is_not_dead(self):
        root = self._ready()
        self._with_group(root)
        person = root / "addons" / "base" / "mini_hr" / "models" / "person.py"
        self.assertTrue(any("group_calls" in w for w in roles_check(root)[1]))   # nobody uses it yet
        write(person, person.read_text() + "\nOK = \"self.env.user.has_group('mini_hr.group_calls')\"\n")
        self.assertFalse(any("group_calls" in w for w in roles_check(root)[1]))

    def test_a_group_used_by_a_view_or_data_of_its_own_module_by_its_short_name(self):
        root = self._ready()
        self._with_group(root)
        write(root / "addons" / "base" / "mini_hr" / "views" / "v.xml", '<odoo><field name="x" groups="group_calls"/></odoo>')
        self.assertFalse(any("group_calls" in w for w in roles_check(root)[1]))

    def test_the_short_name_in_another_module_is_not_a_use(self):
        root = self._ready()
        self._with_group(root)
        write(root / "addons" / "base" / "mini_core" / "views" / "v.xml", '<odoo><field name="x" groups="group_calls"/></odoo>')
        self.assertTrue(any("group_calls" in w for w in roles_check(root)[1]))
        write(root / "addons" / "base" / "mini_core" / "views" / "v.xml", '<odoo><field name="x" groups="mini_hr.group_calls"/></odoo>')
        self.assertFalse(any("group_calls" in w for w in roles_check(root)[1]))

    def test_implied_lines_tests_and_the_roles_file_are_not_uses(self):
        root = self._ready()
        self._with_group(root)
        write(root / "addons" / "base" / "mini_hr" / "tests" / "test_x.py", "G = 'mini_hr.group_calls'\n")
        self.assertTrue(any("group_calls" in w for w in roles_check(root)[1]))   # tests do not count, roles.py neither
        # another group that implies it does not make it used
        sec = root / "addons" / "base" / "mini_hr" / "security" / "security.xml"
        write(sec, sec.read_text().replace("</odoo>", '<record id="group_top" model="res.groups"><field name="name">t</field>'
                                                      '<field name="implied_ids" eval="[(4, ref(\'group_calls\'))]"/></record></odoo>'))
        roles = root / "addons" / "base" / "mini_hr" / "security" / "roles.py"
        write(roles, roles.read_text().replace('"mini_hr.group_calls")', '"mini_hr.group_calls", "mini_hr.group_top")'))
        self.assertTrue(any("group_calls" in w for w in roles_check(root)[1]))

    def test_story_role_modes(self):
        root = self._ready()
        write(root / "addons" / "base" / "mini_core" / "stories" / "0001.py",
              "from pydacc.spec import story, scenario\n"
              'STORY = story(module="mini_core", title="T", role="кадровик", goal="g", benefit="b",'
              ' scenarios=(scenario("S1", "g", "w", "t"),))\n')
        self.assertFalse(any("story role" in p for p in roles_check(root)[0] + roles_check(root)[1]))   # off by default
        toml = f'[roles]\nsnapshots = "{SNAPSHOTS}"\nzone_model = "mini.zone"\nskip_layers = ["test"]\n'
        write(root / "pydacc.toml", toml + 'story_role = "warn"\n')
        hard, soft = roles_check(root)
        self.assertTrue(any("story role 'кадровик' is not a role key" in w for w in soft))
        self.assertEqual(hard, [])
        write(root / "pydacc.toml", toml + 'story_role = "error"\n')
        hard, _ = roles_check(root)
        self.assertTrue(any("0001.py: story role 'кадровик' is not a role key" in p for p in hard))
        write(root / "addons" / "base" / "mini_core" / "stories" / "0001.py",
              (root / "addons" / "base" / "mini_core" / "stories" / "0001.py").read_text().replace("кадровик", "worker"))
        self.assertFalse(any("story role" in p for p in roles_check(root)[0]))

    def test_bad_configuration_is_a_problem(self):
        root = mini_project()
        write(root / "pydacc.toml", '[roles]\nsnapshots = "/abs"\n')
        hard, soft = roles_check(root)
        self.assertEqual(len(hard), 1)
        self.assertIn("pydacc.toml: [roles] snapshots must be a path inside the project", hard[0])

    def test_access_data_problems_are_errors_and_stop_the_snapshot_comparison(self):
        root = self._ready()
        (root / SNAPSHOTS / "boss.txt").unlink()      # would be reported if the comparison ran
        csv = root / "addons" / "base" / "mini_core" / "security" / "ir.access.csv"
        write(csv, csv.read_text() + "bad,bad,core.item,group_nope,r,\n")
        hard, _ = roles_check(root)
        self.assertTrue(any("ir.access 'bad': unknown group mini_core.group_nope" in p for p in hard))
        self.assertFalse(any("snapshot" in p for p in hard))
        # the same for a broken registry
        write(root / "addons" / "base" / "mini_hr" / "security" / "roles.py", "ROLES = (role('x'),)\n")
        self.assertFalse(any("snapshot" in p for p in roles_check(root)[0]))


if __name__ == "__main__":
    unittest.main()
