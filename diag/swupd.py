"""Diagnostic only, never merged: does the stock Firefox of the bench update itself between two launches?

`swupd.py <stock firefox>`: one new profile, one page, the tree ended. Prints Version and BuildID of the installation before
and after, and the User-Agent the server received."""
import configparser
import json
import os
import sys
import time

import swsess
from swsess import RECORD


def build(firefox):
    ini = configparser.ConfigParser(interpolation=None)
    ini.read(os.path.join(os.path.dirname(firefox), "application.ini"))
    return [ini["App"]["Version"], ini["App"]["BuildID"]]


def main():
    firefox, rep = sys.argv[1], os.environ.get("SWC_ARM")
    before, alive_before = build(firefox), len(swsess.alive(firefox))
    p, profile = swsess.stock_start(firefox, swsess.site())
    finished = RECORD.done.wait(150)
    time.sleep(10)
    rounds = RECORD.rounds[:swsess.RELOADS + 1]
    agents = sorted({v for r in rounds for h in r["headers"] for k, v in h if k.lower() == "user-agent"})
    reloads = [r["worker"].count("style.css") for r in rounds[1:]]
    left = swsess.end(firefox, p)
    print("SWUPD " + json.dumps({
        "os": os.name, "arm": os.environ["SWC_UPD"], "rep": rep, "done": bool(finished), "reloads": reloads,
        "before": before, "after": build(firefox), "agent": agents, "alive_before": alive_before, "left": len(left),
        "enrolled": os.path.exists(os.path.join(profile, "ExperimentStoreData.json"))}), flush=True)
    assert finished, "the page did not finish its reloads"


if __name__ == "__main__":
    main()
