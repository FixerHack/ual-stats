"""Пошук згадок за ключовими словами й хештегами на різних платформах.

Кожен модуль має is_configured() і collect(settings) -> DataFrame у форматі MENTION_COLUMNS
(або dict назва датасету -> DataFrame). Усі згадки зберігаються в data/mentions.csv
з дедуплікацією за (platform, url).
"""
