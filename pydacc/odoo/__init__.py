"""Odoo-specific knowledge: log parsing and digests.

The runner (clean database, snapshot export, ports) stays in the project —
pydacc has no database of its own. What lives here is the platform knowledge:
the shape of Odoo's test log, its failure lines, demo-data failures and the
digest that replaces the raw log for an agent.
"""
