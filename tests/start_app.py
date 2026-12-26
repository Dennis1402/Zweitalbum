"""Startet Zweitalbum, leitet die Google-Adressen aber auf den Nachbau in google_mock.py um."""
import os
import runpy
import sys

import requests

APP = os.environ["APP"]
original = requests.Session.request


def request(self, method, url, *a, **k):
    for host in ("https://oauth2.googleapis.com", "https://www.googleapis.com"):
        url = url.replace(host, "http://127.0.0.1:9999")
    return original(self, method, url, *a, **k)


requests.Session.request = request
if "SETUP_SECONDS" in os.environ:
    sys.path.insert(0, os.path.dirname(os.path.abspath(APP)))
    import config
    assert config.SETUP_SECONDS == 3600
    config.SETUP_SECONDS = int(os.environ["SETUP_SECONDS"])
sys.argv = [APP]
runpy.run_path(APP, run_name="__main__")
