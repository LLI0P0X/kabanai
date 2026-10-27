"""Business modules: each owns its tables, rules, REST router and events (docs/09).

Split rule honoured from M0: writes go through a module's `service.py` only;
`repo.py` holds that module's SQL; cross-module reads are allowed while one DB.
"""
