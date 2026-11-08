"""A mini Odoo project for the roles and access tests.

``mini_core`` (base layer) declares groups, access rows, menus and the roles
``worker`` / ``boss``; ``mini_hr`` depends on it and supplements ``boss``;
``mini_test`` lives in the ``test`` layer (skipped). Everything is written as
the real data files look, so the builder reads what it reads in a project.
"""

from __future__ import annotations

import tempfile
from pathlib import Path

SNAPSHOTS = "addons/solution/mini_sol/tests/access"

TOML = f'''[roles]
snapshots = "{SNAPSHOTS}"
zone_model = "mini.zone"
skip_layers = ["test"]
'''

CORE_SECURITY = """<?xml version="1.0" encoding="utf-8"?>
<odoo>
    <data noupdate="1">
        <record id="group_worker" model="res.groups">
            <field name="name">Worker</field>
            <field name="implied_ids" eval="[(4, ref('base.group_user'))]"/>
        </record>
        <record id="group_boss" model="res.groups">
            <field name="name">Boss</field>
            <field name="implied_ids" eval="[(4, ref('group_worker'))]"/>
        </record>
        <record id="group_audit" model="res.groups">
            <field name="name">Audit</field>
            <field name="implied_ids" eval="[Command.link(ref('base.group_user'))]"/>
        </record>
    </data>
</odoo>
"""

CORE_ACCESS = """id,name,model_id,group_id/id,operation,domain
a_item_worker,item worker,core.item,group_worker,r,
a_item_boss,item boss,core.item,group_boss,crud,
a_note_worker,note worker,core.note,group_worker,r,"[('owner', '=', user.id)]"
a_note_boss,note boss,core.note,mini_core.group_boss,cru,
a_audit_item,item audit,core.item,group_audit,r,"[('active', '=', True)]"
r_item_company,item company,core.item,,crud,"[('company_id', 'in', company_ids)]"
"""

CORE_MENUS = """<?xml version="1.0" encoding="utf-8"?>
<odoo>
    <record id="action_item" model="ir.actions.act_window">
        <field name="name">Items</field>
        <field name="res_model">core.item</field>
    </record>
    <record id="action_note" model="ir.actions.act_window">
        <field name="name">Notes</field>
        <field name="res_model">core.note</field>
    </record>
    <record id="action_secret" model="ir.actions.act_window">
        <field name="name">Secret</field>
        <field name="res_model">core.secret</field>
    </record>
    <menuitem id="menu_root" name="Mini"/>
    <menuitem id="menu_items" name="Items" parent="menu_root" action="action_item"/>
    <menuitem id="menu_notes" name="Notes" parent="menu_root" action="action_note" groups="group_boss"/>
    <menuitem id="menu_secret" name="Secret" parent="menu_root" action="action_secret"/>
    <menuitem id="menu_tech" name="Tech" parent="menu_root" action="action_item" groups="base.group_no_one"/>
    <menuitem id="menu_settings" name="Settings" parent="menu_root"/>
    <menuitem id="menu_nested" name="Nested" parent="menu_settings" action="action_item" groups="group_audit"/>
</odoo>
"""

CORE_MODELS = '''from odoo import models


class Item(models.Model):
    _name = "core.item"


class Note(models.Model):
    _name = "core.note"


class Secret(models.Model):
    _name = "core.secret"


class Wizard(models.TransientModel):
    _name = "core.wizard"


class Mixin(models.AbstractModel):
    _name = "core.mixin"
'''

CORE_ROLES = '''from pydacc.spec import role, technical, zone

ROLES = (
    role("worker", title="Worker", who="Works with items", groups=("mini_core.group_worker",)),
    role("boss", title="Boss", who="Leads the workers", groups=("mini_core.group_boss",),
         includes=("worker",), zones=(zone("head", level="company"),), companies="many"),
)
TECHNICAL = (
    technical("mini_core.group_audit", "granted by the audit module only"),
)
'''

HR_SECURITY = """<?xml version="1.0" encoding="utf-8"?>
<odoo>
    <record id="group_hr" model="res.groups">
        <field name="name">HR</field>
        <field name="implied_ids" eval="[(6, 0, [ref('mini_core.group_worker')])]"/>
    </record>
    <record id="mini_core.group_boss" model="res.groups">
        <field name="implied_ids" eval="[(4, ref('group_hr'))]"/>
    </record>
</odoo>
"""

HR_ACCESS = """id,name,model_id,group_id/id,operation,domain
a_person_hr,person hr,hr.person,group_hr,cru,
"""

HR_MODELS = '''from odoo import models


class Person(models.Model):
    _name = "hr.person"
'''

HR_ROLES = '''from pydacc.spec import role

ROLES = (
    role("boss", extends=True, groups=("mini_hr.group_hr",)),
)
'''

ZONE_DATA = """<odoo>
    <record id="zone_head" model="mini.zone">
        <field name="code">head</field>
    </record>
</odoo>
"""

TEST_SECURITY = """<odoo>
    <record id="group_t" model="res.groups">
        <field name="name">T</field>
        <field name="implied_ids" eval="[(4, ref('base.group_user'))]"/>
    </record>
</odoo>
"""


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def manifest(name: str, depends: list[str], data: list[str]) -> str:
    return f"{{'name': '{name}', 'version': '1.0', 'depends': {depends!r}, 'data': {data!r}}}\n"


def module(root: Path, layer: str, name: str, depends: list[str], data: list[str]) -> Path:
    mod = root / "addons" / layer / name
    write(mod / "__manifest__.py", manifest(name, depends, data))
    return mod


def mini_project(config: bool = True) -> Path:
    """core + hr (supplements boss) + a skipped test module + a solution for snapshots."""
    root = Path(tempfile.mkdtemp())
    core = module(root, "base", "mini_core", ["base"],
                  ["security/security.xml", "security/ir.access.csv", "views/menus.xml", "data/zone.xml"])
    write(core / "security" / "security.xml", CORE_SECURITY)
    write(core / "security" / "ir.access.csv", CORE_ACCESS)
    write(core / "views" / "menus.xml", CORE_MENUS)
    write(core / "data" / "zone.xml", ZONE_DATA)
    write(core / "models" / "item.py", CORE_MODELS)
    write(core / "security" / "roles.py", CORE_ROLES)
    hr = module(root, "base", "mini_hr", ["mini_core"], ["security/security.xml", "security/ir.access.csv"])
    write(hr / "security" / "security.xml", HR_SECURITY)
    write(hr / "security" / "ir.access.csv", HR_ACCESS)
    write(hr / "models" / "person.py", HR_MODELS)
    write(hr / "security" / "roles.py", HR_ROLES)
    test = module(root, "test", "mini_test", ["mini_core"], ["security/security.xml"])
    write(test / "security" / "security.xml", TEST_SECURITY)
    module(root, "solution", "mini_sol", ["mini_hr"], [])
    if config:
        write(root / "pydacc.toml", TOML)
    return root
