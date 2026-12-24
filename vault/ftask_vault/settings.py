"""The add-on's settings. Nothing about one person, company, account or region is built in: each value comes from `vault.json` in ftask's
config folder, and a feature whose values are missing is off.

    {"aws": {"profile": "my-secrets-writer",      the aws CLI profile `secret to-aws` uses (it should only be able to write)
             "region": "eu-west-1",               the region of your Parameter Store
             "prefix": "/my-company/"}}           every copied parameter's name starts with this
"""
from __future__ import annotations

import json
import re

from ftask import paths

from . import logins as lg

PREFIX_RE = re.compile(r"/(?:[a-z0-9][a-z0-9._-]{0,60}/){1,3}")
PROFILE_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.@+-]{0,80}")
REGION_RE = re.compile(r"[a-z]{2}(?:-[a-z]+){1,2}-\d")


def path():
    return paths.config_dir() / "vault.json"


def _read() -> dict:
    try:
        data = json.loads(path().read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        raise lg.Invalid(f"{path()} is not readable JSON") from None
    return data if isinstance(data, dict) else {}


def aws() -> dict:
    """{"profile", "region", "prefix"}, or Invalid with what to write where."""
    a = _read().get("aws")
    a = a if isinstance(a, dict) else {}
    for key, rx in (("profile", PROFILE_RE), ("region", REGION_RE), ("prefix", PREFIX_RE)):
        if not isinstance(a.get(key), str) or not rx.fullmatch(a[key]):
            raise lg.Invalid(f'copying to AWS is off until {path()} has a usable aws.{key}, for example '
                             '{"aws": {"profile": "my-secrets-writer", "region": "eu-west-1", "prefix": "/my-company/"}}')
    return {k: a[k] for k in ("profile", "region", "prefix")}
