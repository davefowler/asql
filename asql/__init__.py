"""ASQL: Analytic SQL - A modern, pipeline-based query language.

ASQL is a human-readable query language that transpiles to SQL via SQLGlot.

Usage:
    >>> import asql
    >>>
    >>> # ASQL → SQL (recommended way)
    >>> asql.transpile("from users where active", write="postgres")[0]
    'SELECT * FROM users WHERE active'
    >>>
    >>> # With spine for gap-filling
    >>> asql.transpile("from orders spine by month(date) (sum(amount))", write="snowflake")[0]
    'WITH date_spine AS (...) SELECT ...'
    >>>
    >>> # With settings
    >>> asql.transpile(query, write="postgres", week_start="sunday")[0]
    >>>
    >>> # SQL → ASQL
    >>> import sqlglot
    >>> sqlglot.transpile("SELECT * FROM users", read="postgres", write="asql")[0]
    'from users'

For simple passthrough without ASQL transforms, you can use sqlglot.transpile() directly:
    >>> sqlglot.transpile("from users", read="asql", write="postgres")[0]
"""

from asql import (
    plugins,
    # The language. `asql.dialect` is the skeleton and imports none of it:
    # importing this installs it in `ASQL` (asql/stdlib/__init__.py).
    stdlib as stdlib,
)
from asql.config import ASQLConfig, CompileSettings, StyleConfig
from asql.core import Context, Diagnostic, DiagnosticDef, Foreign, Operands, Plugin
from asql.dialect import ASQL
from asql.expressions import Spine
from asql.transpile import CompileResult, compile, transpile, transpile_one
from asql.visual_dialect import VisualASQL, register_visual_asql_dialect

__version__ = "0.3.0"

__all__ = [
    # Main entry point
    "compile",
    "CompileResult",
    "transpile",
    "transpile_one",
    # Dialects
    "ASQL",
    "VisualASQL",
    "register_visual_asql_dialect",
    # Configuration
    "ASQLConfig",
    "StyleConfig",
    "CompileSettings",
    # Plugins
    "Plugin",
    "Operands",
    "Foreign",
    "Context",
    "Diagnostic",
    "DiagnosticDef",
    "plugins",
    # Custom AST nodes
    "Spine",
]
