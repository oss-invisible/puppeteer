"""Two things a launch decides without a browser.

The persona file of a profile is written again by every launch, so what a
person changed in it while the browser was closed has to be the pin of the
next start, or it is lost in silence. And an exit the launch measured as
rotating (`Exit.stable` is False) was never one exit, so another exit at a
later check is not a drift: the session behind a rotating proxy goes on.
"""
from __future__ import annotations

import json

import pytest

import invisible_core
from invisible_core import SessionLocale, generate_profile, translate_profile_to_prefs
from invisible_core._exit import Exit, Forms
from invisible_core._invariants import _family_threads
from invisible_core.persona_file import PERSONA_FILE, values_of_launch, write_persona
from invisible_puppeteer import _session, launcher

SEED = 42


def _a_launch(profile_dir, pin=None):
    return launcher._Session(
        seed=None if profile_dir else SEED, pin=pin, headless=True,
        proxy=None, extra_args=None, humanize=False, locale="auto",
        timezone="", extra_prefs=None, binary_path="firefox",
        profile_dir=profile_dir, prep_recaptcha=False, show_cursor=None,
        env_overrides=None, context_overrides=None)


def test_the_next_start_makes_the_machine_the_persona_file_describes(tmp_path):
    machine = generate_profile(SEED)
    prefs = translate_profile_to_prefs(
        machine, locale=SessionLocale.of("en-US"), timezone="America/New_York")
    write_persona(tmp_path, values_of_launch(prefs, seed=SEED))
    other = next(n for n in sorted(_family_threads(machine.hardware.cpu_family))
                 if n != machine.hardware.concurrency)
    path = tmp_path / PERSONA_FILE
    path.write_bytes(json.dumps(
        dict(json.loads(path.read_bytes()), processors=other)).encode())
    from invisible_core import record_session_seed
    record_session_seed(tmp_path, SEED)

    assert _a_launch(tmp_path)._profile.hardware.concurrency == other
    assert _a_launch(None)._profile.hardware.concurrency == machine.hardware.concurrency


def _an_exit(v4, stable):
    return Exit(seen=v4, v4=v4, v6=None, udp=None,
                forms=Forms(name="tunnels", address="tunnels", port_80="tunnels"),
                stable=stable, seen_error=None)


@pytest.mark.parametrize("stable, outcome", [
    (False, _session.USCITA_REGGE),
    (True, _session.USCITA_DERIVATA),
    (None, _session.USCITA_DERIVATA),
])
def test_another_exit_is_a_drift_only_when_the_exit_was_one(monkeypatch, stable, outcome):
    monkeypatch.setattr(invisible_core, "measure_exit",
                        lambda *a, **k: _an_exit("198.51.100.7", stable))
    result, _changes = _session.egress_ancora_valido(
        {"server": "socks5://127.0.0.1:1"}, _an_exit("192.0.2.1", stable))
    assert result == outcome
