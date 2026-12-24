"""Startet Zweitalbum, leitet die Google-Adressen aber auf den Nachbau in google_mock.py um."""
import os
import sys

import requests

APP = os.environ["APP"]
original = requests.Session.request


def request(self, method, url, *a, **k):
    for host in ("https://oauth2.googleapis.com", "https://www.googleapis.com"):
        url = url.replace(host, "http://127.0.0.1:9999")
    return original(self, method, url, *a, **k)


requests.Session.request = request
code = open(APP, encoding="utf-8").read()
if "SETUP_SECONDS" in os.environ:
    assert "SETUP_SECONDS = 3600" in code
    code = code.replace("SETUP_SECONDS = 3600", "SETUP_SECONDS = " + os.environ["SETUP_SECONDS"])
sys.argv = [APP]
exec(compile(code, APP, "exec"), {"__name__": "__main__", "__file__": APP})
