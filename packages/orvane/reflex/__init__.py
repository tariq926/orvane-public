"""Reflex: deterministic recognition of common commands with no model (blueprint U2).

The reflex layer only recognises; it never acts. `orvane.reflex.matcher.Reflex` turns an
utterance into a typed intent or declines, and every intent then takes the same path as a model's
plan: policy, capability token, action, verification and the Ledger.
"""
