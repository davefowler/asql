"""Parse errors, and the calls and definitions the parser refuses."""

from __future__ import annotations

_STEP_CYCLE = (
    "def first_one() = limit 1 second_one()\n"
    "def second_one() = limit 1 first_one()\n"
    "from t first_one()"
)

CASES: dict[str, dict[str, object]] = {
    "ERR-UNKNOWN-STEP": {"sql": "from users wher age > 30"},
    "ERR-FOREIGN-STEP": {"sql": "from users filter status = 'active'"},
    # sqlglot's own grammar: no site of ours saw it.
    "ERR-SYNTAX": {"sql": "from users select ("},
    "ERR-MISSING-EXPRESSION": {"sql": "from orders where"},
    "ERR-MISSING-NAME": {"sql": "from orders select total as"},
    "ERR-MISSING-KEYWORD": {"sql": "from orders explode tags tag"},
    "ERR-MISSING-NUMBER": {"sql": "from orders offset x"},
    "ERR-MISSING-OPEN-PAREN": {"sql": "from employees recurse manager_id"},
    "ERR-ORDER-DIRECTION-TWICE": {
        "sql": "from orders per customer_id first by -created_at desc"
    },
    "ERR-ORDER-NOT-KEPT": {
        "sql": "from orders order by created_at select id where id > 5"
    },
    "ERR-SELECT-MIXES-AGGREGATE": {
        "sql": "from orders select region, sum(amount) as total group by region"
    },
    "ERR-STEP-WORD-OR-COLUMN": {"sql": "from orders select max stash as top"},
    "ERR-WHEN-BARE-VALUE": {
        "sql": "from orders select when status is 'paid' then 1, 'sent' or 'held' then 2"
    },
    "ERR-UNCLOSED-QUOTE": {"sql": "from orders where status = 'paid"},
    "ERR-UNCLOSED": {"sql": "from orders select first(a order by b"},
    "ERR-UNEXPECTED-TOKEN": {"sql": "from orders where x = 1 foo bar"},
    "ERR-TRAILING-COMMA": {"sql": "from orders select a, b, where x"},
    "ERR-EMPTY-AGGREGATE-BLOCK": {"sql": "from orders group by region ()"},
    "ERR-STEP-AFTER-LIMIT": {
        "sql": "select a from t union all select a from u limit 2 where a > 1"
    },
    "ERR-HIVE-ORDERING": {"sql": "select * from orders sort by amount"},
    "ERR-AGGREGATE-IN-GROUP-BY": {
        "sql": "select * from orders group by region ( sum(amount) as rev )"
    },
    "ERR-PER-OPERATION": {"sql": "from orders per user_id by created_at"},
    "ERR-ORDERED-PICK-KEYS": {
        "sql": "from orders group by region ( first(status order by a, b) as s )"
    },
    "ERR-INVALID-DATE-LITERAL": {"sql": "from orders where d > @2025-02-30"},
    "ERR-EMPTY-QUERY": {"sql": "-- nothing yet"},
    "ERR-UNKNOWN-SETTING": {"sql": "SET search_path = public; from orders"},
    "ERR-SETTING-VALUE": {"sql": "SET week_start = 'tuesday'; from orders"},
    "ERR-SCHEMA-SET-INLINE": {"sql": "SET schema = public; from orders"},
    "ERR-DEF-KEYWORD-PARAMETER": {"sql": "def top(limit) = limit + 1; from orders"},
    "ERR-DEF-RESERVED-NAME": {"sql": "def trim(a) = a; from orders"},
    "ERR-DEF-NAME-TAKEN": {"sql": "def month(a) = a; from orders"},
    "ERR-DEF-PARAMETERS": {"sql": "def ratio(a, a) = a / a; from orders"},
    "ERR-DEF-RECURSION": {"sql": "def twice(a) = twice(a) * 2; from orders"},
    "ERR-DEF-EXPANSION-LIMIT": {
        "sql": (
            "def one(a) = a + 1; def two(a) = one(a) + one(a); "
            "from orders select two(two(amount)) as y"
        ),
        "max_def_expansion": 10,
    },
    "ERR-DEF-TOO-DEEP": {
        "sql": "def f0(a) = a + 1; "
        + "".join(f"def f{i}(a) = f{i - 1}(a) + 1; " for i in range(1, 52))
        + "from orders select f51(amount) as y"
    },
    "ERR-NESTED-TOO-DEEPLY": {
        "sql": "from orders select " + "(" * 400 + "amount" + ")" * 400 + " as y"
    },
    "ERR-SETTING-NOT-INLINE": {"sql": "SET max_def_expansion = 0; from orders"},
    "ERR-DEF-STEP-CYCLE": {"sql": _STEP_CYCLE},
    "ERR-HAVING-WITHOUT-GROUP": {
        "sql": "from orders having amount > 5 group by region (sum(amount) as amount)"
    },
    "ERR-STEP-AFTER-BARE-GROUP": {
        "sql": "from orders group by region where amount > 5"
    },
    "ERR-CLOSED-STAGE-REFERENCE": {
        "sql": "from t & u on t.a = u.a limit 5 where u.a > 1"
    },
    "ERR-ARGUMENT-COUNT": {
        "sql": "def ratio(a, b) = a / b; from orders select ratio(1)"
    },
    "ERR-ARGUMENT-EMPTY": {
        "sql": "def recent(col, n) = order by -col limit n; from orders recent(, 5)"
    },
    "ERR-ARGUMENTS-REFUSED": {"sql": "from orders select running_sum() as r"},
}
