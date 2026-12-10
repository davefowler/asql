"""Rewrites that exist because of one target dialect: BigQuery's date typing,
MySQL's timezone conversion, dialects without ARG_MAX. Registered, with the
targets they apply to, in `asql/stdlib/passes.py`.
"""
