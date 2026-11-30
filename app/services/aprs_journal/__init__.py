"""Dziennik APRS: the daily (21:00-21:00, until 25.11 19:00-19:00) and monthly report about the APRS network in Silesia (2026-11-25).

collector  every frame into per-period numbers (the frames themselves are kept 6 h only)
stats      the numbers of one period or month: traffic, people, records, ears, km, talk, power, weather, anomalies
phrases    the phrase bank (with a few Silesian regionalisms)
writer     Polish number forms, phrase picking without repeats, the privacy check, text and HTML
service    the background thread, the 21:00 schedule, storage in the database and in data/dziennik
"""
